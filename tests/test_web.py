import asyncio
from dataclasses import replace

import httpx

from app.config import Config
from app.main import create_app


def test_protected_admin_and_versioned_public_source(tmp_path):
    async def run():
        cfg = replace(Config.load(), root=tmp_path, password="local-demo-only", client_id="", secret="")
        app = create_app(cfg)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://demo.example"
            ) as client:
                assert (await client.get("/logs")).status_code == 401
                assert (await client.post("/internal/turn", json={})).status_code == 403
                client.auth = ("admin", cfg.password)
                assert (
                    await client.post(
                        "/settings/model",
                        data={"model": cfg.models[0]},
                        headers={"Origin": "https://other.example"},
                    )
                ).status_code == 403
                for text in ("礼品预算为 10 元。", "礼品预算为 20 元。"):
                    reply = await client.post(
                        "/docs/upload", files={"file": ("礼品.txt", text.encode())}
                    )
                    assert reply.status_code == 303
                    hit = app.state.library.search("礼品")[0]
                    assert hit["body"] == text
                    page = await client.get("/source/" + hit["id"], auth=None)
                    assert page.status_code == 200 and text in page.text and "highlight" in page.text
                    if "10" in text:
                        old = hit["id"]
                assert (await client.get("/source/" + old, auth=None)).status_code == 410
                doc = app.state.db.rows("SELECT id FROM documents WHERE name='礼品.txt'")[0]["id"]
                assert (await client.post(f"/docs/{doc}/delete")).status_code == 303
                assert (await client.get("/source/" + hit["id"], auth=None)).status_code == 410

    asyncio.run(run())
