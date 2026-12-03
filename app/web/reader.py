"""Serve versioned citations on a second listener without exposing admin routes."""

import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates


def source_route(path: Path, templates: Jinja2Templates) -> APIRouter:
    router = APIRouter()

    @router.get("/source/{segment}")
    def source(request: Request, segment: str):
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT c.*,d.name FROM chunks c JOIN documents d ON c.document=d.id
                WHERE c.document=(SELECT document FROM chunks WHERE id=?) ORDER BY c.ordinal""",
                (segment,),
            ).fetchall()
        return templates.TemplateResponse(
            request=request,
            name="source.html",
            context={"rows": rows, "selected": segment},
            status_code=200 if rows else 410,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    return router


def create_reader() -> FastAPI:
    web = Path(__file__).resolve().parent
    reader = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    reader.mount("/static", StaticFiles(directory=web / "static"), name="static")
    reader.include_router(source_route(web.parents[1] / "data/xiaosu.sqlite", Jinja2Templates(directory=web / "templates")))
    return reader
