import json
import secrets
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from app.config import Config
from app.db import Database
from app.kb.index import Library

STATUS = {
    "indexed": "已索引",
    "pending": "处理中",
    "failed": "失败",
    "answered": "已回答",
    "error": "异常",
    "unanswered": "未答上",
    "clarify": "待澄清",
    "running": "处理中",
}
basic = HTTPBasic(auto_error=False)


def admin_guard(cfg: Config):
    def verify(request: Request, auth: HTTPBasicCredentials | None = Depends(basic)):
        if cfg.password:
            if (
                not auth
                or auth.username != "admin"
                or not secrets.compare_digest(auth.password.encode(), cfg.password.encode())
            ):
                raise HTTPException(
                    401, "请登录管理员账号", headers={"WWW-Authenticate": 'Basic realm="Xiaosu"'}
                )
        elif request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise HTTPException(403, "外部访问需要管理员口令")
        if request.method == "POST" and (origin := request.headers.get("origin")):
            if urlsplit(origin).netloc != request.url.netloc:
                raise HTTPException(403, "来源校验失败")

    return verify


def admin_routes(
    cfg: Config, db: Database, library: Library, templates: Jinja2Templates, im_state
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(admin_guard(cfg))])

    def page(request, name, **ctx):
        return templates.TemplateResponse(
            request=request, name=name + ".html", context={"tab": name, "status": STATUS, **ctx}
        )

    @router.get("/")
    def library_page(request: Request, q: str = "", notice: str = ""):
        all_docs = db.rows("""SELECT d.*,(SELECT count(*) FROM chunks c WHERE c.document=d.id) AS n,
            (SELECT id FROM chunks c WHERE c.document=d.id ORDER BY ordinal LIMIT 1) AS first
            FROM documents d ORDER BY updated DESC,d.id DESC""")
        return page(
            request,
            "library",
            docs=[d for d in all_docs if q.casefold() in d["name"].casefold()],
            total=len(all_docs),
            indexed=sum(bool(d["revision"]) for d in all_docs),
            chunks=sum(d["n"] for d in all_docs),
            q=q,
            notice=notice,
        )

    @router.post("/docs/upload")
    async def upload(file: UploadFile = File(...)):
        try:
            raw = await file.read(8 * 1024 * 1024 + 1)
            note = await run_in_threadpool(library.put, file.filename or "", raw)
        except ValueError as exc:
            note = str(exc)
        finally:
            await file.close()
        return RedirectResponse("/?notice=" + quote(note), status_code=303)

    @router.post("/docs/{doc}/delete")
    def remove(doc: int):
        library.delete(doc)
        return RedirectResponse("/?notice=" + quote("文档已删除"), status_code=303)

    @router.get("/logs")
    def logs(request: Request, outcome: str = "", selected: str = "", p: int = 1):
        where = " WHERE outcome=?" if outcome in STATUS else ""
        args = (outcome,) if where else ()
        p = max(p, 1)
        rows = db.rows(
            "SELECT * FROM turns" + where + " ORDER BY rowid DESC LIMIT 31 OFFSET ?",
            (*args, (p - 1) * 30),
        )
        detail = db.rows("SELECT * FROM turns WHERE id=?", (selected,)) if selected else []
        item = detail[0] if detail else None
        return page(
            request,
            "logs",
            rows=rows[:30],
            selected=item,
            trace=json.loads(item["trace"]) if item else [],
            outcome=outcome,
            p=p,
            more=len(rows) > 30,
        )

    @router.get("/settings")
    def settings(request: Request, notice: str = ""):
        return page(
            request,
            "settings",
            models=cfg.models,
            current=db.setting("model", cfg.models[0]),
            im=im_state(),
            has_key=bool(cfg.key),
            has_template=bool(cfg.template),
            public=cfg.public,
            notice=notice,
        )

    @router.post("/settings/model")
    def model(model: str = Form(...)):
        if model not in cfg.models:
            raise HTTPException(400, "模型不在配置列表中")
        db.set("model", model)
        return RedirectResponse("/settings?notice=" + quote("模型设置已保存"), status_code=303)

    return router
