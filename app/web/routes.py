import json
import re
import secrets
from ipaddress import IPv4Address, ip_network
from collections.abc import Callable
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from app.agent.model import Model, ModelError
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
    cfg: Config,
    db: Database,
    library: Library,
    templates: Jinja2Templates,
    im_state,
    configure_model: Callable[[str, str], None],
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

    def model_page(
        request: Request,
        notice: str = "",
        verification: str = "",
        verification_ok: bool = False,
        base_url: str = "",
        model_id: str = "",
    ):
        return page(
            request,
            "settings",
            current_base=base_url or db.setting("llm_base_url", cfg.base),
            current_model=model_id or db.setting("model", cfg.models[0]),
            im=im_state(),
            has_key=bool(db.setting("llm_api_key", cfg.key)),
            has_template=bool(cfg.template),
            public=db.setting("public_base_url", cfg.public),
            notice=notice,
            verification=verification,
            verification_ok=verification_ok,
        )

    def validate_url(base_url: str, *, lan_reader: bool = False) -> str:
        base_url = base_url.strip().rstrip("/")
        try:
            parsed = urlsplit(base_url)
            allow_http = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            if lan_reader and parsed.scheme == "http" and not allow_http:
                addr = IPv4Address(parsed.hostname or "")
                allow_http = any(addr in ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
            valid_url = (
                parsed.scheme in {"https", "http"}
                and bool(parsed.hostname)
                and parsed.port != 0
                and not any(c.isspace() or c == "\\" for c in base_url)
                and parsed.username is None
                and parsed.password is None
                and not parsed.query
                and not parsed.fragment
                and (parsed.scheme == "https" or allow_http)
            )
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError("请输入有效的 HTTPS 地址，本机服务也支持 HTTP。")
        return base_url

    def provider_values(base_url: str, model_id: str, api_key: str) -> tuple[str, str]:
        base_url = validate_url(base_url)
        model_id = model_id.strip()
        if not model_id or len(model_id) > 180 or not re.fullmatch(r"[A-Za-z0-9._:/-]+", model_id):
            raise ValueError("请输入有效的模型 ID。")
        if base_url.endswith("/chat/completions"):
            raise ValueError("请填写 API 基础地址，移除末尾的 /chat/completions。")
        if not api_key.strip() and base_url != db.setting("llm_base_url", cfg.base).rstrip("/"):
            raise ValueError("更换 API 地址时，请填写该地址对应的 API Key。")
        key = api_key.strip() or db.setting("llm_api_key", cfg.key)
        if not key or not key.isascii() or not key.isprintable():
            raise ValueError("请填写有效的 API Key。")
        return base_url, key

    @router.post("/settings/public-url")
    def public_url(request: Request, public_url: str = Form(...)):
        try:
            url = validate_url(public_url, lan_reader=True)
        except ValueError as exc:
            return model_page(request, verification=str(exc))
        db.set("public_base_url", url)
        return RedirectResponse("/settings?notice=" + quote("原文链接地址已保存"), status_code=303)

    @router.get("/settings")
    def settings(request: Request, notice: str = ""):
        return model_page(request, notice=notice)

    @router.post("/settings/model")
    async def model(
        request: Request,
        base_url: str = Form(""),
        model_id: str = Form(""),
        api_key: str = Form(""),
        model: str = Form(""),
    ):
        if model and not model_id and not base_url:
            if model not in cfg.models:
                raise HTTPException(400, "模型不在配置列表中")
            db.set("model", model)
            return RedirectResponse("/settings?notice=" + quote("模型设置已保存"), status_code=303)
        try:
            base_url, key = provider_values(base_url, model_id, api_key)
        except ValueError as exc:
            result = model_page(request, verification=str(exc), base_url=base_url, model_id=model_id)
            result.status_code = 400
            return result
        values = {"llm_base_url": base_url, "model": model_id.strip()}
        if api_key.strip():
            values["llm_api_key"] = key
        with db.connect() as conn:
            conn.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", values.items())
        configure_model(base_url, key)
        return RedirectResponse("/settings?notice=" + quote("模型配置已保存并立即生效"), status_code=303)

    @router.post("/settings/model/verify")
    async def verify_model(
        request: Request,
        base_url: str = Form(...),
        model_id: str = Form(...),
        api_key: str = Form(""),
    ):
        try:
            base_url, key = provider_values(base_url, model_id, api_key)
        except ValueError as exc:
            return model_page(
                request,
                verification=str(exc),
                base_url=base_url,
                model_id=model_id,
            )
        try:
            async with httpx.AsyncClient(timeout=25) as client:
                result = await Model(client, key, base_url).verify(model_id.strip())
        except ModelError as exc:
            result = str(exc)
            success = False
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            result = "验证失败，请检查 API 地址、模型 ID 和服务商兼容性。"
            success = False
        else:
            success = True
        return model_page(
            request,
            verification=result,
            verification_ok=success,
            base_url=base_url,
            model_id=model_id,
        )

    return router
