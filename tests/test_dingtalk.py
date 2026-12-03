import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
from dingtalk_stream import AckMessage

from app.config import Config
from app.im import worker


def test_sdk_callback_card_fallback_and_idempotency(monkeypatch):
    async def run():
        seen, cards, webhooks = [], [], []

        class Card:
            def __init__(self, *args):
                pass

            async def async_start(self, template, content):
                cards.append((template, content))
                return "instance-1"

        def server(req):
            if req.url.path == "/internal/turn":
                seen.append(json.loads(req.content))
                return httpx.Response(
                    200,
                    text='{"text":"年假","done":false}\n{"text":"年假依据 [员工手册](https://demo.example/source/abc)","done":true}\n',
                )
            if req.url.path == "/v1.0/card/streaming":
                return httpx.Response(403)
            webhooks.append(json.loads(req.content))
            return httpx.Response(200, json={"errcode": 0})

        original = httpx.AsyncClient

        def client(**kwargs):
            return original(transport=httpx.MockTransport(server), **kwargs)

        monkeypatch.setattr(worker, "AICardReplier", Card)
        monkeypatch.setattr(httpx, "AsyncClient", client)
        async with client(base_url="http://internal") as api:
            handler = worker.Handler(api, replace(Config.load(), template="published-template"))
            handler.dingtalk_client = SimpleNamespace(get_access_token=lambda: "test-value")
            event = SimpleNamespace(
                data={
                    "msgId": "event-one",
                    "msgtype": "text",
                    "text": {"content": "年假？"},
                    "conversationId": "group-1",
                    "senderStaffId": "employee-A",
                    "sessionWebhook": "https://ding.example/hook",
                }
            )
            assert (await handler.process(event))[0] == AckMessage.STATUS_OK
            await handler.process(event)
            await asyncio.gather(*handler.tasks)
            await handler.process(event)
            assert len(seen) == len(webhooks) == len(cards) == 1
            assert (seen[0]["user"], seen[0]["room"]) == ("employee-A", "group-1")
            assert "员工手册" in webhooks[0]["markdown"]["text"]

    asyncio.run(run())


def test_completed_card_keeps_the_answer_and_source(monkeypatch):
    calls = []

    def server(request):
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"success": True})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(server), **kw))
    answer = "10 天。[员工手册](https://demo.example/source/abc)"
    handler = worker.Handler(None, replace(Config.load(), template=worker.BLOCK_LIST_TEMPLATE, card_key="content"))
    handler.dingtalk_client = SimpleNamespace(get_access_token=lambda: "test-value")
    asyncio.run(handler.update("instance", answer, True))
    assert [path for path, _ in calls] == ["/v1.0/card/streaming", "/v1.0/card/instances"]
    fields = calls[-1][1]["cardData"]["cardParamMap"]
    assert json.loads(fields["blockList"]) == [{"type": 0, "markdown": answer}]
    assert fields["flowStatus"] == "3" and fields["content"] == answer
