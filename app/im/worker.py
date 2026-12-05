"""Run the blocking SDK connection manager separately from the admin HTTP server."""

import asyncio
import hashlib
import json
import logging
import os
import time
from collections import OrderedDict
from uuid import uuid4

import dingtalk_stream as sdk
import httpx
from dingtalk_stream.card_replier import AICardReplier

from app.config import Config


BLOCK_LIST_TEMPLATE = "675cde2f-f526-40cb-b828-f5b2b57b8b77.schema"


class Handler(sdk.ChatbotHandler):
    def __init__(self, api: httpx.AsyncClient, cfg: Config):
        super().__init__()
        self.api, self.cfg = api, cfg
        self.active = set()
        self.sent = OrderedDict()
        self.tasks = set()

    async def process(self, callback):
        msg = sdk.ChatbotMessage.from_dict(callback.data)
        identity = msg.message_id or callback.headers.message_id
        req = hashlib.sha256(identity.encode()).hexdigest()[:28]
        if req not in self.active and req not in self.sent:
            self.active.add(req)
            task = asyncio.create_task(self.deliver(msg, req))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        return sdk.AckMessage.STATUS_OK, "OK"

    async def deliver(self, msg, req: str):
        card = AICardReplier(self.dingtalk_client, msg)
        key = self.cfg.card_key
        instance = ""
        text = "服务暂时无法连接，请稍后再试。"
        async with httpx.AsyncClient(timeout=8) as remote:
            await self._deliver(msg, req, card, key, instance, text, remote)

    async def _deliver(self, msg, req: str, card, key: str, instance: str, text: str, remote):
        updates = 0
        try:
            if self.cfg.template:
                try:
                    instance = await asyncio.wait_for(
                        card.async_start(self.cfg.template, {key: "正在查询…"}), 6
                    )
                except Exception:
                    instance = ""
            question = (msg.text.content or "").strip() if msg.text else ""
            if question:
                payload = {
                    "id": req,
                    "user": msg.sender_staff_id or msg.sender_id,
                    "room": msg.conversation_id,
                    "question": question,
                }
                last = 0.0
                async with self.api.stream("POST", "/internal/turn", json=payload) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        event = json.loads(line)
                        if event["done"]:
                            text = event["text"]
                        elif instance and time.monotonic() - last >= 0.25:
                            try:
                                await self.update(instance, event["text"], False, remote)
                                updates += 1
                                last = time.monotonic()
                            except httpx.HTTPError:
                                instance = ""
            else:
                text = "请发送文字问题，小苏可以查询公司制度、员工、考勤和订单。"
        except httpx.HTTPStatusError as exc:
            logging.getLogger("xiaosu").warning(
                "backend unavailable request=%s http_status=%s",
                req,
                exc.response.status_code,
            )
        except httpx.HTTPError as exc:
            logging.getLogger("xiaosu").warning(
                "backend unavailable request=%s error_type=%s", req, type(exc).__name__
            )
        except Exception as exc:
            logging.getLogger("xiaosu").warning(
                "backend unavailable request=%s error_type=%s", req, type(exc).__name__
            )
        try:
            if instance:
                try:
                    await self.update(instance, text, True, remote)
                except Exception:
                    instance = ""
            if not instance:
                payload = {"msgtype": "markdown", "markdown": {"title": "小苏", "text": text}}
                reply = await remote.post(msg.session_webhook, json=payload)
                reply.raise_for_status()
                if reply.json().get("errcode", 0) != 0:
                    raise RuntimeError("markdown delivery failed")
            self.sent[req] = True
            logging.getLogger("xiaosu").info(
                "delivered request=%s via=%s partial_updates=%s",
                req, "card" if instance else "markdown", updates
            )
            if len(self.sent) > 2048:
                self.sent.popitem(last=False)
        except Exception:
            logging.getLogger("xiaosu").error("reply delivery failed request=%s", req)
        finally:
            self.active.discard(req)

    async def update(self, instance: str, text: str, finished: bool, remote=None):
        # SDK streaming() swallows HTTP errors; inspect the response so Markdown fallback can run.
        token = await asyncio.to_thread(self.dingtalk_client.get_access_token)
        if not token:
            raise httpx.RequestError("钉钉认证失败")
        headers = {"x-acs-dingtalk-access-token": token}
        if remote is None:
            remote = httpx.AsyncClient(timeout=5, headers=headers)
            close_remote = True
        else:
            close_remote = False
        try:
            resp = await remote.put(
                "https://api.dingtalk.com/v1.0/card/streaming",
                headers=headers,
                json={
                    "outTrackId": instance,
                    "guid": uuid4().hex,
                    "key": self.cfg.card_key,
                    "content": text,
                    "isFull": True,
                    "isFinalize": finished,
                    "isError": False,
                },
            )
            resp.raise_for_status()
            if finished:
                fields = {self.cfg.card_key: text, "flowStatus": "3"}
                if self.cfg.template == BLOCK_LIST_TEMPLATE:
                    # The completed view renders blockList instead of the live content field.
                    fields["blockList"] = json.dumps([{"type": 0, "markdown": text}], ensure_ascii=False)
                    fields["copy_content"] = text
                resp = await remote.put(
                    "https://api.dingtalk.com/v1.0/card/instances",
                    headers=headers,
                    json={"outTrackId": instance, "cardData": {"cardParamMap": fields}},
                )
                resp.raise_for_status()
        finally:
            if close_remote:
                await remote.aclose()


async def run():
    cfg = Config.load()
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=cfg.log_dir / "im.log", level=logging.WARNING, encoding="utf-8")
    logging.getLogger("xiaosu").setLevel(logging.INFO)
    logging.getLogger("httpx").disabled = True
    # The SDK's connection info log may include a temporary gateway ticket.
    quiet = logging.getLogger("xiaosu.sdk")
    quiet.disabled = True
    client = sdk.DingTalkStreamClient(sdk.Credential(cfg.client_id, cfg.secret), logger=quiet)
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{cfg.port}",
        trust_env=False,
        headers={"X-Internal-Key": os.environ["XIAOSU_INTERNAL_KEY"]},
        timeout=70,
    ) as api:
        handler = Handler(api, cfg)
        client.register_callback_handler(sdk.ChatbotMessage.TOPIC, handler)

        async def heartbeat():
            while True:
                try:
                    ws = client.websocket
                    connected = bool(ws and getattr(getattr(ws, "state", None), "name", "") == "OPEN")
                    response = await api.post("/internal/status", json={"connected": connected})
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in {401, 403}:
                        logging.getLogger("xiaosu").warning("stale worker rejected by backend; exiting")
                        logging.shutdown()
                        os._exit(0)
                    logging.getLogger("xiaosu").warning(
                        "backend heartbeat failed http_status=%s", exc.response.status_code
                    )
                except httpx.HTTPError as exc:
                    logging.getLogger("xiaosu").warning(
                        "backend heartbeat failed error_type=%s", type(exc).__name__
                    )
                await asyncio.sleep(4)

        await asyncio.gather(client.start(), heartbeat())


if __name__ == "__main__":
    asyncio.run(run())
