from datetime import date, timedelta
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.business.api import now
from app.kb.index import Library


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Search(Args):
    query: str = Field(min_length=1, max_length=300)


class EmployeeArgs(Args):
    identifier: str = Field(description="三位员工编号或完整姓名", min_length=1, max_length=40)


class Period(Args):
    period: Literal["today", "last_week", "last_wednesday", "specific"]
    day: date | None = Field(None, description="specific 对应的日期")

    def bounds(self) -> tuple[date, date]:
        today = now().date()
        monday = today - timedelta(days=today.weekday() + 7)
        if self.period == "last_week":
            return monday, monday + timedelta(days=6)
        if self.period == "last_wednesday":
            return monday + timedelta(days=2), monday + timedelta(days=2)
        if self.period == "specific" and not self.day:
            raise ValueError("请提供具体日期")
        day = self.day if self.period == "specific" else today
        return day, day


class AttendanceArgs(Period, EmployeeArgs):
    pass


class Finish(Args):
    action: Literal["answer", "general", "not_found", "refuse", "ask_employee", "ask_detail"]
    sources: list[str] = Field(default_factory=list, description="回答制度题时选取本轮相关的片段 id")


TOOLS = {
    "knowledge": (Search, "查制度、手册、入职、流程。追问或总结制度也须重新检索。query 提炼关键词。"),
    "employee": (EmployeeArgs, "根据编号或姓名获取员工部门与资料。"),
    "attendance": (AttendanceArgs, "查员工考勤；先从当前会话识别员工编号或姓名。"),
    "orders": (Period, "查询订单数量、扣除退款后的销售额。"),
    "time_now": (Args, "获取当前北京时间。"),
    "finish": (
        Finish,
        "工具已足够时作答。文档无关的寒暄或通用知识选 general。"
        "公司制度、目标、内部事实缺少证据时选 not_found，禁止猜测。"
        "索取个人隐私或敏感数据时选 refuse。sources 只能选本轮有直接证据的片段。",
    ),
}


def definitions() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {"name": n, "description": desc, "parameters": typ.model_json_schema()},
        }
        for n, (typ, desc) in TOOLS.items()
    ]


class Toolbox:
    def __init__(self, library: Library, api: httpx.AsyncClient):
        self.library = library
        self.api = api

    async def run(self, name: str, raw: dict) -> dict:
        args = TOOLS[name][0].model_validate(raw)
        if isinstance(args, Search):
            return {"sources": self.library.search(args.query)}
        if name == "time_now":
            return {"answer": now().strftime("当前北京时间为 %Y-%m-%d %H:%M。")}
        emp = None
        if isinstance(args, EmployeeArgs):
            key = args.identifier.strip()
            if key.isdecimal():
                resp = await self.api.get("/api/employee/" + key.zfill(3))
                if resp.status_code == 404:
                    return {"answer": "未找到该员工，请核对编号。"}
                resp.raise_for_status()
                emp = resp.json()
            else:
                resp = await self.api.get("/api/employees", params={"name": key})
                resp.raise_for_status()
                matches = resp.json()
                if len(matches) != 1:
                    return {"answer": "无法唯一定位员工，请提供员工编号。"}
                emp = matches[0]
            if name == "employee":
                return {
                    "answer": f"员工 {emp['id']} {emp['name']} 属于{emp['department']}。",
                    "employee_id": emp["id"],
                }
        if not isinstance(args, Period):
            raise ValueError("工具参数不匹配")
        start, end = args.bounds()
        params = {"start": start.isoformat(), "end": end.isoformat()}
        span = f"{start} 至 {end}"
        if name == "attendance":
            resp = await self.api.get("/api/attendance", params={**params, "employee_id": emp["id"]})
            resp.raise_for_status()
            days = sorted({p["day"] for p in resp.json()})
            detail = "、".join(days) or "无打卡记录"
            return {
                "answer": f"{span}，{emp['name']}（{emp['id']}）有 {len(days)} 天出勤记录。{detail}。",
                "employee_id": emp["id"],
            }
        resp = await self.api.get("/api/orders", params=params)
        resp.raise_for_status()
        rows = resp.json()
        paid = [r for r in rows if r["status"] == "已支付"]
        total = sum(r["amount_fen"] for r in paid)
        return {
            "answer": f"{span} 共 {len(rows)} 笔订单，含退款 {len(rows) - len(paid)} 笔。净销售额为 {total // 100}.{total % 100:02d} 元。"
        }
