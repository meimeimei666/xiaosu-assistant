import asyncio
import json
import re
from dataclasses import replace
from uuid import uuid4

import httpx

from app.agent.model import Model
from app.agent.service import MISSING, Incoming
from app.config import Config
from app.main import create_app


class ScriptedLLM:
    """Only selects native calls. The real application executes each tool."""

    def __init__(self, steps):
        self.steps = iter(steps)
        self.history = []
        self.evidence = []
        self.route_calls = 0

    async def route(self, model, messages):
        self.route_calls += 1
        self.history.append(json.loads(messages[1]["content"])["历史"])
        name, args = next(self.steps)
        if name == "finish" and args.pop("select_hits", False):
            self.evidence = json.loads(messages[-1]["content"])["sources"]
            args["sources"] = [s["id"] for s in self.evidence]
        call = {
            "id": uuid4().hex,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        return {"tool_calls": [call]}, 7

    async def stream(self, model, messages):
        if not self.evidence:
            evidence = json.loads(messages[-1]["content"])["本轮原文"]
            self.evidence = [{"body": source["原文"]} for source in evidence]
        assert self.evidence[0]["body"] in messages[-1]["content"]
        yield "依据手册，", None
        yield self.evidence[0]["body"], 3


class FallbackLLM(ScriptedLLM):
    def __init__(self, action, response):
        super().__init__(
            [
                ("knowledge", {"query": "不会命中的查询"}),
                ("finish", {"action": action}),
            ]
        )
        self.response = response

    async def stream(self, model, messages):
        user_content = messages[-1]["content"]
        assert "一般常识" in messages[0]["content"]
        assert "本轮原文" not in user_content
        midpoint = len(self.response) // 2
        yield self.response[:midpoint], None
        yield self.response[midpoint:], 9


def app_at(tmp_path):
    return create_app(
        replace(
            Config.load(),
            root=tmp_path,
            data_dir=tmp_path / "data",
            log_dir=tmp_path / "logs",
            client_id="",
            secret="",
            password="",
            public="https://demo.example",
            models=("demo-model",),
        )
    )


async def echo(text):
    pass


def msg(q, user="A", room="G"):
    return Incoming(id=uuid4().hex, user=user, room=room, question=q)


def test_retrieval_followup_delete_refusal(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            agent = app.state.agent
            db, lib = app.state.db, app.state.library
            terms = {"query": "年假"}
            steps = [("knowledge", terms.copy()), ("finish", {"action": "answer", "select_hits": True})]
            agent.llm = ScriptedLLM(steps)
            pieces = []

            async def collect(text):
                pieces.append(text)

            question = msg("员工每年有几天年假？")
            first = await agent.answer(question, collect)
            assert agent.llm.route_calls == 1
            assert pieces and "5 天" in first and "#p-" in first
            assert all(after.startswith(before) for before, after in zip(pieces, pieces[1:]))
            assert await agent.answer(question, echo) == first
            lib.put("员工手册.md", "# 年假\n所有员工年假为 18 天。".encode())
            agent.llm = ScriptedLLM(
                [("knowledge", terms), ("finish", {"action": "answer", "select_hits": True})]
            )
            revised = await agent.answer(msg("再详细讲讲"), echo)
            assert "18 天" in revised and "5 天" not in revised
            rephrase = "按工龄区间可享受不同的年假天数。"

            class RephraseLLM(ScriptedLLM):
                async def stream(self, model, messages):
                    user = json.loads(messages[-1]["content"])
                    assert "换种方式说" in user["问题"]
                    assert user["历史话题"][-1]["上轮问题"] == "再详细讲讲"
                    yield rephrase, 4

            agent.llm = RephraseLLM(
                [("knowledge", terms), ("finish", {"action": "answer", "select_hits": True})]
            )
            answer = await agent.answer(msg("换种方式说"), echo)
            assert rephrase in answer and "18 天" in answer and "员工手册.md" in answer
            lib.delete(db.rows("SELECT id FROM documents WHERE name='员工手册.md'")[0]["id"])
            agent.llm = ScriptedLLM(
                [("knowledge", terms), ("finish", {"action": "answer", "sources": ["invented"]})]
            )
            assert await agent.answer(msg("再说一次"), echo) == MISSING
            assert all("18 天" not in json.dumps(h, ensure_ascii=False) for h in agent.llm.history)
            assert db.rows("SELECT tokens FROM turns WHERE id=?", (question.id,))[0]["tokens"] == 10

    asyncio.run(run())


def test_business_and_session_isolation(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            agent = app.state.agent
            for name, args, question, want in [
                ("employee", {"identifier": "001"}, "001是哪个部门的？", "研发部"),
                ("attendance", {"identifier": "001", "period": "last_week"}, "他上周来了几天？", "4 天"),
                ("orders", {"period": "last_week"}, "上周一共多少订单？", "笔订单"),
                ("time_now", {}, "现在几点？", "北京时间"),
            ]:
                llm = ScriptedLLM([(name, args), ("finish", {"action": "answer"})])
                agent.llm = llm
                assert want in await agent.answer(msg(question), echo)
                if name == "attendance":
                    assert "001" in llm.history[0][-1]["已定位员工"]
            for user, room in [("B", "G"), ("A", "other")]:
                llm = ScriptedLLM([("finish", {"action": "ask_employee"})])
                agent.llm = llm
                assert "编号" in await agent.answer(msg("他是谁？", user, room), echo)
                assert llm.history[0] == []

    asyncio.run(run())


def test_admin_chat_stream_context_logs_and_new_conversation(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            async def new_room():
                page = await client.get("/chat")
                return re.search(r'data-room="([^"]+)"', page.text)[1]

            room = await new_room()
            llm = ScriptedLLM([
                ("knowledge", {"query": "年假"}),
                ("finish", {"action": "ask_detail"}),
                ("finish", {"action": "ask_employee"}),
            ])
            app.state.agent.llm = llm
            payload = {"room": room, "question": "年假有几天？"}
            denied = await client.post("/chat/turn", json=payload, headers={"Origin": "https://other.example"})
            assert denied.status_code == 403
            first = await client.post("/chat/turn", json=payload)
            events = [json.loads(line) for line in first.text.splitlines()]
            assert any(not event["done"] for event in events)
            assert events[-1]["done"] and "/source/" in events[-1]["text"]
            detail = await client.get("/logs", params={"selected": first.headers["X-Request-Id"]})
            assert "网页管理员" in detail.text and "knowledge" in detail.text
            payload["question"] = "再详细点"
            await client.post("/chat/turn", json=payload)
            assert llm.history[-1][-1]["上轮问题"] == "年假有几天？"
            payload["room"] = await new_room()
            await client.post("/chat/turn", json=payload)
            assert llm.history[-1] == []
            assert (await client.post("/chat/turn", json={**payload, "question": "  "})).status_code == 422

    asyncio.run(run())


def test_seeded_acceptance_retrieval(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            lib = app.state.library
            for q, section in [
                ("员工每年有几天年假", "带薪年假"),
                ("报销发票需要什么材料", "费用报销与发票"),
                ("新人入职第一天要做哪些事", "入职第一天"),
            ]:
                assert lib.search(q)[0]["section"] == section
            for q in ["我们公司 CEO 的家庭住址是", "2030 年的销售目标是多少"]:
                assert lib.search(q) == []

    asyncio.run(run())


def test_missing_retrieval_answers_greetings_and_general_questions(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            agent = app.state.agent
            llm = FallbackLLM("general", "你好！我可以帮您查制度、员工、考勤和订单。")
            agent.llm = llm
            answer = await agent.answer(msg("你好"), echo)
            assert answer.startswith("你好")
            assert "文档里没找到" not in answer
            assert agent.db.rows("SELECT outcome,tokens FROM turns ORDER BY rowid DESC LIMIT 1")[0] == {
                "outcome": "answered",
                "tokens": 23,
            }
            assert llm.history[0] == []

    asyncio.run(run())


def test_missing_internal_information_is_labeled_and_not_guessed(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            app.state.agent.llm = FallbackLLM(
                "not_found", "一般参考，不代表公司规定：销售目标应以公司正式预算或经营计划为准。"
            )
            answer = await app.state.agent.answer(msg("2030 年的销售目标是多少？"), echo)
            assert answer.startswith("文档里没找到相关公司信息")
            assert "一般参考，不代表公司规定" in answer
            assert "2030 年的销售目标是" not in answer
            assert "http" not in answer
            assert app.state.db.rows("SELECT outcome FROM turns")[0]["outcome"] == "unanswered"

    asyncio.run(run())


def test_sensitive_requests_are_refused_without_model_generation(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            llm = ScriptedLLM([("finish", {"action": "refuse"})])

            async def should_not_stream(model, messages):
                raise AssertionError("privacy refusals should not generate model text")

            llm.stream = should_not_stream
            app.state.agent.llm = llm
            answer = await app.state.agent.answer(msg("CEO 的家庭住址是什么？"), echo)
            assert "不能提供个人住址" in answer
            assert app.state.db.rows("SELECT outcome FROM turns")[0]["outcome"] == "unanswered"

    asyncio.run(run())


def test_bad_key_is_not_retried_and_is_logged(tmp_path):
    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            calls = []

            def reject(req):
                calls.append(req)
                return httpx.Response(401, json={"error": "sensitive upstream payload"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
                app.state.agent.llm = Model(client, "test-value", "https://fake.example")
                q = msg("年假呢")
                answer = await app.state.agent.answer(q, echo)
                assert "认证失败" in answer and len(calls) == 1
                row = app.state.db.rows("SELECT * FROM turns WHERE id=?", (q.id,))[0]
                assert row["outcome"] == "error" and "sensitive" not in str(row)

    asyncio.run(run())


def test_model_retries_rate_limit_then_streams():
    async def run():
        tries = []

        def fake(req):
            tries.append(req)
            if len(tries) == 1:
                return httpx.Response(429)
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"片段"}}]}\n\ndata: {"choices":[],"usage":{"total_tokens":6}}\n\ndata: [DONE]\n',
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
            model = Model(client, "test-value", "https://fake.example")
            assert [v async for v in model.stream("test", [])] == [("片段", None), ("", 6)]
            assert len(tries) == 2

    asyncio.run(run())


def test_doubao_seed_stream_disables_thinking():
    async def run():
        requests = []

        def fake(request):
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"回答"}}]}\n\ndata: [DONE]\n',
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
            model = Model(client, "test-value", "https://fake.example")
            assert [piece async for piece, _ in model.stream("Doubao-Seed-2.1-lite", [])] == ["回答"]
            assert requests[0]["thinking"] == {"type": "disabled"}

    asyncio.run(run())


def test_model_verification_checks_tool_call_and_streaming():
    calls = []

    def fake(request):
        payload = json.loads(request.content)
        calls.append(payload)
        if len(calls) == 1:
            assert payload["tools"][0]["function"]["name"] == "time_now"
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "id": "call-test",
                                        "type": "function",
                                        "function": {"name": "time_now", "arguments": "{}"},
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        assert payload["stream"] is True
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"验证成功"}}]}\n\ndata: [DONE]\n',
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
            model = Model(client, "test-key", "https://provider.example/v1/")
            assert await model.verify("unit-test-model") == "模型连接、工具调用和流式输出均正常。"
            assert len(calls) == 2
            assert all(c["model"] == "unit-test-model" for c in calls)

    asyncio.run(run())


def test_unsupported_number_reverts_to_original_before_emitting(tmp_path):
    class WrongNumber(ScriptedLLM):
        async def stream(self, model, messages):
            yield "假期有 9", None
            yield "9 天。", 4

    async def run():
        app = app_at(tmp_path)
        async with app.router.lifespan_context(app):
            agent = app.state.agent
            agent.llm = WrongNumber(
                [
                    ("knowledge", {"query": "年假"}),
                    ("finish", {"action": "answer", "select_hits": True}),
                ]
            )
            pieces = []

            async def collect(text):
                pieces.append(text)

            answer = await agent.answer(msg("我能休几天年假？"), collect)
            assert "5 天" in answer and "99 天" not in answer
            assert not any("99 天" in p for p in pieces)

    asyncio.run(run())
