"""Mini App of a shop's staff: move one customer's service to another plan."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store
from app.api.miniapp_staff_access import staff_errors, staff_member, valid_id
from app.services.miniapp_customer_services import change_plan, service_plans
from app.services.miniapp_staff import MiniStaff
from app.services.no_other_plan import NoOtherPlan, fix_path
from app.services.staff_plan_change import ALREADY_DONE, PlanChoice, StaffPlan


class PlanBody(BaseModel):
    """``amount`` is the price the window showed; ``key`` lets that window change the plan once."""

    model_config = ConfigDict(extra="forbid", strict=True)

    plan_id: int = Field(gt=0, lt=2**31)
    way: str = Field(max_length=16)
    payment: str = Field(max_length=16)
    amount: int = Field(ge=0, lt=2**31)
    reason: str = Field("", max_length=500)
    key: str = Field("", max_length=64)


def _plan_row(one: StaffPlan) -> dict[str, Any]:
    plan = one.plan
    return {
        "id": int(plan.id), "name": plan.name, "days": int(plan.duration_days or 0),
        "gigabytes": float(plan.data_limit_gb) if plan.data_limit_gb is not None else 0,
        "from_amount": min(way.amount for way in one.ways),
        "ways": [
            {
                "way": way.way, "title": way.title, "text": way.explanation, "amount": way.amount,
                "payments": list(way.payments), "lines": [f"{label}: {value}" for label, value in way.rows],
                "warnings": list(way.warnings),
            }
            for way in one.ways
        ],
    }


def _nothing(nothing: NoOtherPlan | None, who: MiniStaff) -> dict[str, str] | None:
    if nothing is None:
        return None
    path = fix_path(nothing, who.authz, shop_id=who.shop_id, is_owner=who.is_admin)
    return {"text": nothing.text, "hint": nothing.hint, "fix": nothing.fix, "label": nothing.fix_label, "path": path}


def register_miniapp_staff_plans(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/staff/services/{service_id}/plans")
    async def staff_service_plans(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "service plans"):
            view = await service_plans(session, who, valid_id(service_id))
            return _no_store({
                "wallet": view.wallet, "plans": [_plan_row(one) for one in view.plans],
                "nothing": _nothing(view.nothing, who),
            })

    @app.post("/api/mini/staff/services/{service_id}/plan")
    async def staff_change_plan(
        service_id: int, body: PlanBody, request: Request, session: AsyncSession = Depends(get_db)
    ):
        who = await staff_member(session, request, fresh=True)
        async with staff_errors(session, "service plan change"):
            choice = PlanChoice(body.plan_id, body.way, body.payment, body.amount, body.key)
            said = await change_plan(session, who, valid_id(service_id), choice, reason=body.reason)
            return _no_store({"changed": said != ALREADY_DONE, "message": said})
