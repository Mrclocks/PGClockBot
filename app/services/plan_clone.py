"""Copy a sales plan, inside the same catalog.

The copy is the same product, inactive until the shop turns it on: it keeps the category (a
service bought with it renews within that category), the rich description, the button style and
the extra-purchase prices.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Plan,
)
from app.services import bot_feedback_texts as feedback
from app.services.renewal_carry import CARRY_TIME, CARRY_VOLUME, plan_carries, set_plan_carry


async def clone_plan(session: AsyncSession, plan_id: int, *, owner_reseller_id: int | None) -> Plan:
    src = (
        await session.execute(select(Plan).where(Plan.id == int(plan_id)))
    ).scalar_one_or_none()
    if not src:
        raise ValueError("پلن پیدا نشد")
    if owner_reseller_id is None:
        if src.owner_reseller_id is not None:
            raise ValueError(feedback.NO_ACCESS)
    else:
        if int(src.owner_reseller_id or 0) != int(owner_reseller_id):
            raise ValueError(feedback.NO_ACCESS)
    copy = Plan(
        name=f"{src.name} (کپی)",
        description=src.description,
        description_rich=src.description_rich,
        price=int(src.price or 0),
        duration_days=int(src.duration_days or 30),
        data_limit_gb=src.data_limit_gb,
        pg_template_id=src.pg_template_id,
        pg_group_ids=src.pg_group_ids,
        pg_panel_groups=bool(src.pg_panel_groups),
        hwid_policy=src.hwid_policy,
        hwid_limit=src.hwid_limit,
        start_on_first_connect=bool(src.start_on_first_connect),
        first_connect_wait_days=src.first_connect_wait_days,
        pg_username_prefix=src.pg_username_prefix,
        pg_username_suffix=src.pg_username_suffix,
        pg_username_pattern=src.pg_username_pattern,
        button_style=src.button_style,
        category_id=src.category_id,
        owner_reseller_id=src.owner_reseller_id,
        is_active=False,
        is_trial=bool(src.is_trial),
        allow_buy_extra=bool(src.allow_buy_extra),
        extra_gb_price=int(src.extra_gb_price or 0),
        extra_month_price=int(src.extra_month_price or 0),
        sort_order=int(src.sort_order or 0),
    )
    set_plan_carry(copy, volume=plan_carries(src, CARRY_VOLUME), time=plan_carries(src, CARRY_TIME))
    session.add(copy)
    await session.commit()
    await session.refresh(copy)
    return copy
