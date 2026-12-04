import asyncio
from dataclasses import replace

import httpx

from app.agent.model import Model
from app.config import Config
from app.main import create_app


def test_protected_admin_and_versioned_public_source(tmp_path, monkeypatch):
    async def run():
        cfg = replace(
            Config.load(),
            root=tmp_path,
            data_dir=tmp_path / "data",
            log_dir=tmp_path / "logs",
            password="local-demo-only",
            client_id="",
            secret="",
        )
        app = create_app(cfg)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://demo.example"
            ) as client:
                assert (await client.get("/logs")).status_code == 401
                assert (await client.post("/internal/turn", json={})).status_code == 403
                assert (await client.get("/healthz")).json() == {"status": "ok"}
                assert app.state.db.path == tmp_path / "data" / "xiaosu.sqlite"
                assert (tmp_path / "logs" / "app.log").exists()
                client.auth = ("admin", cfg.password)
                assert (
                    await client.post(
                        "/settings/model",
                        data={"model_id": "test-model", "base_url": "http://127.0.0.1:8000"},
                    )
                ).status_code == 400
                assert (
                    await client.post(
                        "/settings/model",
                        data={"model": cfg.models[0]},
                        headers={"Origin": "https://other.example"},
                    )
                ).status_code == 403

                async def verify(self, model):
                    assert self.key == "new-test-key"
                    assert self.url == "https://provider.example/v1/chat/completions"
                    assert model == "test-model"
                    return "模型连接、工具调用和流式输出均正常。"

                monkeypatch.setattr(Model, "verify", verify)
                verification = await client.post(
                    "/settings/model/verify",
                    data={
                        "base_url": "https://provider.example/v1",
                        "model_id": "test-model",
                        "api_key": "new-test-key",
                    },
                )
                assert verification.status_code == 200
                assert "模型连接、工具调用和流式输出均正常" in verification.text
                assert "new-test-key" not in verification.text
                saved = await client.post(
                    "/settings/model",
                    data={
                        "base_url": "https://provider.example/v1",
                        "model_id": "test-model",
                        "api_key": "new-test-key",
                    },
                )
                assert saved.status_code == 303
                assert app.state.db.setting("llm_base_url", "") == "https://provider.example/v1"
                assert app.state.db.setting("llm_api_key", "") == "new-test-key"
                assert app.state.db.setting("model", "") == "test-model"
                assert app.state.agent.llm.url == "https://provider.example/v1/chat/completions"
                assert app.state.agent.llm.key == "new-test-key"
                settings_page = await client.get("/settings")
                assert "new-test-key" not in settings_page.text
                assert 'value="test-model"' in settings_page.text
                other = await client.post(
                    "/settings/model/verify",
                    data={"base_url": "https://other.example/v1", "model_id": "test-model"},
                )
                assert "更换 API 地址时" in other.text
                assert (
                    await client.post(
                        "/settings/public-url", data={"public_url": "https://docs.example/"}
                    )
                ).status_code == 303
                assert app.state.db.setting("public_base_url", "") == "https://docs.example"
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
