import asyncio
import json
import logging
import os
import secrets
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.agent.model import Model
from app.agent.service import Agent, Incoming
from app.agent.tools import Toolbox
from app.business.api import mock_routes
from app.config import Config
from app.db import Database
from app.kb.index import Library
from app.web.routes import admin_guard, admin_routes
from app.web.reader import source_route

WEB = Path(__file__).parent / "web"


class ConnectionState(BaseModel):
    connected: bool


class WebQuestion(BaseModel):
    room: UUID
    question: str = Field(min_length=1, max_length=4000, pattern=r"\S")


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config.load()
    db = Database(cfg.data_dir / "xiaosu.sqlite")
    library = Library(db)
    token = secrets.token_urlsafe(32)
    heartbeat = {"at": 0.0, "connected": False}
    worker = None

    def state():
        if not (cfg.client_id and cfg.secret):
            return "待配置"
        if worker and worker.poll() is not None:
            return "进程已退出"
        return (
            "已连接" if heartbeat["connected"] and time.monotonic() - heartbeat["at"] < 15 else "连接中"
        )

    backend = FastAPI()
    business = mock_routes()
    backend.include_router(business)
    templates = Jinja2Templates(directory=WEB / "templates")
    templates.env.filters["beijing"] = lambda value: (
        datetime.fromisoformat(value) + timedelta(hours=8)
    ).strftime("%m-%d %H:%M")
    templates.env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "sort_keys": False}

    @asynccontextmanager
    async def lifespan(app):
        nonlocal worker
        cfg.log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            cfg.log_dir / "app.log", maxBytes=1024 * 1024, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log = logging.getLogger("xiaosu")
        log.setLevel(logging.INFO)
        log.addHandler(handler)
        if not db.setting("seeded", ""):
            for path in sorted((Path(__file__).resolve().parents[1] / "samples").iterdir()):
                library.put(path.name, path.read_bytes())
            db.set("seeded", "yes")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=backend), base_url="http://mock"
        ) as api:
            async with httpx.AsyncClient(timeout=18) as provider:
                app.state.agent = Agent(
                    cfg,
                    db,
                    Toolbox(library, api),
                    Model(
                        provider,
                        db.setting("llm_api_key", cfg.key),
                        db.setting("llm_base_url", cfg.base),
                    ),
                )
                if cfg.client_id and cfg.secret:
                    worker = subprocess.Popen(
                        [sys.executable, "-m", "app.im.worker"],
                        cwd=cfg.root,
                        env={**os.environ, "XIAOSU_INTERNAL_KEY": token},
                    )
                try:
                    yield
                finally:
                    if worker and worker.poll() is None:
                        worker.terminate()
                        worker.wait(timeout=8)
                    log.removeHandler(handler)
                    handler.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.library = db, library

    def configure_model(base_url: str, key: str):
        agent = getattr(app.state, "agent", None)
        if agent:
            agent.llm = Model(agent.llm.client, key, base_url)

    app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")
    app.include_router(admin_routes(cfg, db, library, templates, state, configure_model))
    app.include_router(business, dependencies=[Depends(admin_guard(cfg))])

    def internal(x_internal_key: str = Header(default="")):
        if not secrets.compare_digest(token, x_internal_key):
            raise HTTPException(403, "内部接口")

    @app.post("/internal/status", dependencies=[Depends(internal)])
    def status(data: ConnectionState):
        heartbeat.update(at=time.monotonic(), connected=data.connected)
        return {"ok": True}

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    def stream_turn(msg: Incoming):
        async def events():
            queue = asyncio.Queue()

            async def emit(text):
                await queue.put({"text": text, "done": False})

            task = asyncio.create_task(app.state.agent.answer(msg, emit))

            async def finish():
                try:
                    result = await task
                except Exception:
                    result = "服务暂时无法完成查询，请稍后重试。"
                await queue.put({"text": result, "done": True})

            writer = asyncio.create_task(finish())
            try:
                while True:
                    event = await queue.get()
                    yield json.dumps(event, ensure_ascii=False) + "\n"
                    if event["done"]:
                        break
            finally:
                await writer

        return StreamingResponse(
            events(), media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post("/internal/turn", dependencies=[Depends(internal)])
    async def turn(msg: Incoming):
        return stream_turn(msg)

    admin_only = [Depends(admin_guard(cfg))]

    @app.get("/chat", dependencies=admin_only)
    def chat(request: Request):
        return templates.TemplateResponse(
            request=request, name="chat.html", context={"tab": "chat", "room": str(uuid4())},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/chat/turn", dependencies=admin_only)
    async def web_turn(data: WebQuestion):
        msg = Incoming(
            id="web-" + uuid4().hex, user="网页管理员", room="web:" + data.room.hex,
            question=data.question.strip(),
        )
        response = stream_turn(msg)
        response.headers["X-Request-Id"] = msg.id
        return response

    app.include_router(source_route(db.path, templates))

    return app


if __name__ == "__main__":
    settings = Config.load()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, access_log=False)
