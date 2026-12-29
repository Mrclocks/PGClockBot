"""Turn a gift or discount code of the old bot into this panel's own rules, or say why it cannot be."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from app.services.bot_migration.plan_matching import PlannedPlan, plans_of_code
from app.services.bot_migration.source_data import SourceCode
from app.services.charge_codes import normalize_charge_code
from app.services.gift_codes import MAX_CODE_PLANS, MAX_USES, validate_rules

NOTE = "منتقل‌شده از ربات قبلی"
_CODE_LIMIT = 64


class CodeRefused(ValueError):
    """The code does not move; the message is the reason in the report."""


def _uses(code: SourceCode) -> tuple[int | None, int]:
    """(most uses, uses so far). A cap above this panel's own keeps as many remaining uses as fit."""
    if code.max_uses is None:
        return None, code.used_count
    left = code.max_uses - code.used_count
    if left <= 0:
        raise CodeRefused("ظرفیت استفاده‌اش تمام شده بود")
    return (code.max_uses, code.used_count) if code.max_uses <= MAX_USES else (min(left, MAX_USES), 0)


def _plan_ids(code: SourceCode, plans: Sequence[PlannedPlan], ids: Sequence[int]) -> list[str] | None:
    allowed = plans_of_code(code, plans)
    if allowed is None:
        return None
    if not allowed:
        raise CodeRefused("فقط برای پلن‌هایی بود که منتقل نشدند")
    if len(allowed) > MAX_CODE_PLANS:
        raise CodeRefused("به پلن‌های بیشتری از سقف این پنل محدود بود")
    return [str(ids[index]) for index in allowed]


def code_row(
    code: SourceCode, plans: Sequence[PlannedPlan], plan_ids: Sequence[int], *, now: datetime
) -> dict[str, Any]:
    """A switched-off row for ``charge_codes`` with the uses so far; ``CodeRefused`` when it cannot be kept."""
    key = normalize_charge_code(code.code)
    if not key or len(key) > _CODE_LIMIT:
        raise CodeRefused("متن کد خالی یا بلندتر از حد مجاز بود")
    if code.expires_at and code.expires_at <= now:
        raise CodeRefused("تاریخش گذشته بود")
    max_uses, used_count = _uses(code)
    is_discount = code.kind == "discount"
    limits = _plan_ids(code, plans, plan_ids) if is_discount else None
    types = set(code.purchase_types)
    if limits and types:
        types &= {"new", "renew"}
    if code.first_purchase_only and types and "new" not in types:
        raise CodeRefused("فقط برای خرید اول بود، ولی روی خرید جدید کار نمی‌کرد")
    try:
        rules = validate_rules(
            kind=code.kind, amount=code.amount, percent=code.percent, max_uses=max_uses,
            max_uses_per_user=min(code.max_uses_per_user, MAX_USES) if code.max_uses_per_user else None,
            expires_at=code.expires_at, first_purchase_only=code.first_purchase_only and is_discount,
            purchase_types=sorted(types), plan_ids=limits,
        )
    except ValueError as exc:
        raise CodeRefused(str(exc)) from exc
    return {"code": key, "note": NOTE, "is_active": False, "used_count": used_count, **rules}
