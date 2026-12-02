from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

BEIJING = timezone(timedelta(hours=8))


def now() -> datetime:
    return datetime.now(BEIJING)


class Employee(BaseModel):
    id: str
    name: str
    department: str


class Attendance(BaseModel):
    employee_id: str
    day: date
    check_in: str


class Order(BaseModel):
    id: str
    day: date
    amount_fen: int = Field(ge=0)
    status: Literal["已支付", "已退款"]


def mock_routes() -> APIRouter:
    router = APIRouter(prefix="/api", include_in_schema=False)
    today = now().date()
    employees = {
        f"{i:03}": Employee(id=f"{i:03}", name=name, department=dept)
        for i, (name, dept) in enumerate(
            zip(
                "张三 李晴 王海 陈林 林芳 刘云 唐乐 吴平 钱宁 赵月".split(),
                "研发部 财务部 运营部 研发部 人力部 采购部 销售部 行政部 客服部 设计部".split(),
            ),
            1,
        )
    }
    days = [today - timedelta(days=i) for i in range(21)]
    attendance = [
        Attendance(employee_id=emp, day=d, check_in="09:15" if d.day % 4 == 0 else "08:55")
        for emp in employees
        for d in days
        if d.weekday() < 5 and d.weekday() != int(emp) % 6
    ]
    orders = [
        Order(
            id=f"O{d:%Y%m%d}{i}",
            day=d,
            amount_fen=10000 + 310 * i + 87 * d.day,
            status="已退款" if i == 0 and d.weekday() == 3 else "已支付",
        )
        for d in days
        for i in range(1 + d.weekday() % 3)
    ]

    @router.get("/employee/{employee_id}")
    def employee(employee_id: str) -> Employee:
        if employee_id not in employees:
            raise HTTPException(404, "员工不存在")
        return employees[employee_id]

    @router.get("/employees")
    def by_name(name: str) -> list[Employee]:
        return [e for e in employees.values() if e.name == name]

    @router.get("/attendance")
    def punches(employee_id: str, start: date, end: date) -> list[Attendance]:
        employee(employee_id)
        return [p for p in attendance if p.employee_id == employee_id and start <= p.day <= end]

    @router.get("/orders")
    def sales(start: date, end: date) -> list[Order]:
        return [o for o in orders if start <= o.day <= end]

    return router
