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
        self.url = base.rstrip("/") + "/chat/completions"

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

    async def verify(self, model: str) -> str:
        time_tool = next(tool for tool in definitions() if tool["function"]["name"] == "time_now")
        response = await self.request(
            {
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": "调用提供的 time_now 工具，并根据结果简短回答。",
                    },
                    {"role": "user", "content": "现在几点？"},
                ],
                "tools": [time_tool],
                "tool_choice": "required",
                "stream": False,
            }
        )
        result = response.json()
        message = result["choices"][0]["message"]
        calls = message.get("tool_calls", [])
        if (
            len(calls) != 1
            or not calls[0].get("id")
            or calls[0].get("function", {}).get("name") != "time_now"
            or json.loads(calls[0]["function"]["arguments"]) != {}
        ):
            raise ModelError("模型已连接，但未能完成工具调用验证。")

        messages = [
            {
                "role": "system",
                "content": "根据工具结果用中文简短回答，仅作连通性验证。",
            },
            {"role": "user", "content": "现在几点？"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": calls,
            },
            {
                "role": "tool",
                "tool_call_id": calls[0]["id"],
                "content": "测试用时间：12:00。",
            },
        ]
        answer = ""
        async for piece, _ in self.stream(model, messages):
            answer += piece
        if not answer.strip():
            raise ModelError("工具调用成功，但模型未返回流式内容。")
        return "模型连接、工具调用和流式输出均正常。"

    async def stream(self, model: str, messages: list[dict]) -> AsyncIterator[tuple[str, int | None]]:
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if "doubao-seed" in model.casefold():
            payload["thinking"] = {"type": "disabled"}
        response = await self.request(
            payload,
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
