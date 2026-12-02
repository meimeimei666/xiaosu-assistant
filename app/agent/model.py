import asyncio
import json
from collections.abc import AsyncIterator

import httpx

from app.agent.tools import definitions


class ModelError(Exception):
    """Safe, user-facing error with no provider payload or credentials."""


def check(response: httpx.Response):
    code = response.status_code
    if code in {401, 403}:
        raise ModelError("模型认证失败，请联系管理员检查 API Key 和模型权限。")
    if code >= 400:
        raise ModelError(f"模型服务暂时不可用（HTTP {code}），请稍后重试。")


class Model:
    def __init__(self, client: httpx.AsyncClient, key: str, base: str):
        self.client, self.key = client, key
        self.url = base + "/chat/completions"

    async def request(self, payload: dict, stream: bool = False) -> httpx.Response:
        if not self.key:
            raise ModelError("模型尚未配置，请联系管理员填写 API Key。")
        for attempt in range(2):
            request = self.client.build_request(
                "POST", self.url, json=payload, headers={"Authorization": "Bearer " + self.key}
            )
            try:
                response = await self.client.send(request, stream=stream)
                if attempt == 0 and (response.status_code == 429 or response.status_code >= 500):
                    await response.aclose()
                else:
                    try:
                        check(response)
                    except ModelError:
                        await response.aclose()
                        raise
                    return response
            except httpx.TransportError:
                if attempt:
                    raise ModelError("模型连接超时或中断，请稍后重试。") from None
            await asyncio.sleep(0.35)
        raise ModelError("模型服务不可用。")

    async def route(self, model: str, messages: list[dict]) -> tuple[dict, int | None]:
        response = await self.request(
            {
                "model": model,
                "messages": messages,
                "tools": definitions(),
                "tool_choice": "required",
                "stream": False,
            }
        )
        data = response.json()
        return data["choices"][0]["message"], (data.get("usage") or {}).get("total_tokens")

    async def stream(self, model: str, messages: list[dict]) -> AsyncIterator[tuple[str, int | None]]:
        response = await self.request(
            {
                "model": model,
                "messages": messages,
                "stream": True,
                "stream_options": {"include_usage": True},
            },
            stream=True,
        )
        try:
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = line[5:].strip()
                if event == "[DONE]":
                    return
                data = json.loads(event)
                if data.get("error"):
                    raise ModelError("模型生成中断，请重试。")
                choices = data.get("choices") or []
                delta = choices[0]["delta"].get("content", "") if choices else ""
                yield delta or "", (data.get("usage") or {}).get("total_tokens")
            raise ModelError("模型流式连接提前结束，请重试。")
        finally:
            await response.aclose()
