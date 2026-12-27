"""Shared renewal arithmetic and customer previews."""

from __future__ import annotations

import math
import secrets
import time
from dataclasses import dataclass, field
from datetime import timezone
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.catalog_pricing import quote_product
from app.db.models import Plan
from app.services.orders import list_active_plans
from app.services.panel_identity import for_service
from app.services.plan_categories import shop_categories_for_menu
from app.services.plan_hwid import renewal_device_payload, renewal_device_summary, renewal_device_terms
from app.services.renewal_carry import CARRY_TIME, CARRY_VOLUME, plan_carries
from app.services import pasarguard
from app.services.plan_panel_groups import plan_names_groups, plan_target_group_ids, plan_uses_panel_groups
from app.services.renewal_category import (
    OTHER_CATEGORY_NOTICE,
    OTHER_CATEGORY_UNSUPPORTED,
    OWN_CATEGORY_ONLY,
    is_other_category,
    may_renew_onto,
    offered_plans,
)
from app.services.renewal_category_settings import allows_other_category
from app.services.switched_off import assert_service_switched_on
from app.services.users import get_all_settings
from app.services.formatting import (
    format_bytes, format_expire_short, hold_duration_from_info, is_on_hold_status,
    parse_expire,
)
from app.services.account_hold_guard import assert_service_not_held
from app.services.service_freeze_guard import assert_not_frozen
from app.services.service_live_info import validate_service_info
from app.services.service_mutation_guard import (  # noqa: F401 - re-exported for existing importers
    SERVICE_REMOVED_FROM_PANEL,
    assert_service_on_panel,
    assert_service_quota_available,
)

GB = 1024**3
PANEL_DOWN = "پنل الان پاسخ نداد؛ چند دقیقهٔ دیگر دوباره تلاش کنید."
# What a panel read raises when the panel refuses, times out or cannot be reached.
PANEL_ERRORS = (pasarguard.PasarGuardError, httpx.HTTPError, TimeoutError, OSError)
PREVIEW_STALE = "پلن تغییر کرده یا پیش‌نمایش معتبر نیست؛ دوباره پلن تمدید را انتخاب کنید"
PREVIEW_NOTICE = "پیش‌نمایش بر اساس مانده فعلی است؛ مصرف و گذشت زمان تا اجرای تمدید از مانده کم می‌شود."


RENEWAL_CURRENT = "current"
RENEWAL_UPGRADE = "upgrade"
RENEWAL_DOWNGRADE = "downgrade"
RENEWAL_LABELS = {
    RENEWAL_CURRENT: "🔄 پلن فعلی",
    RENEWAL_UPGRADE: "⬆️ ارتقا",
    RENEWAL_DOWNGRADE: "⬇️ تنزل",
}


@dataclass(slots=True)
class RenewalChoices:
    """The plans a service can be renewed onto, as the renewal screen groups them.

    With shop categories, the service's own plan is offered first on its own and the other plans
    are reached through their category, like in the shop; without categories every plan is
    listed, the current one first.
    """

    options: list[Any]
    current: Any | None
    categories: list[Any]
    relations: dict[int, str | None] = field(default_factory=dict)

    @property
    def uncategorized(self) -> list[Any]:
        return [p for p in self.options if getattr(p, "category_id", None) is None]

    def category(self, category_id: int) -> Any | None:
        return next((c for c in self.categories if int(c.id) == int(category_id)), None)

    def in_category(self, category_id: int | None) -> list[Any]:
        if category_id is None:
            return self.uncategorized
        return [p for p in self.options if getattr(p, "category_id", None) is not None
                and int(p.category_id) == int(category_id)]


async def load_renewal_choices(session: AsyncSession, service: Any, *, shop_id: int | None = None) -> RenewalChoices:
    """The renewal choices of ``service`` in its shop's catalog (``shop_id`` None: the bot's own shop)."""
    plans = await list_active_plans(session, include_trial=False, reseller_id=shop_id)
    other_category = allows_other_category(await get_all_settings(session, reseller_id=shop_id))
    plans = renewal_offer(plans, current_plan=await current_plan_of(session, service), other_category=other_category)
    categories = await shop_categories_for_menu(session, fixed_plans=plans, reseller_id=shop_id)
    return renewal_choices(plans, categories, current_plan_id=getattr(service, "plan_id", None))


def renewal_offer(plans: list[Any], *, current_plan: Any | None, other_category: bool) -> list[Any]:
    """The plans a service may renew onto: its own category, plus the rest when the shop allows it.

    Another category's plan must name its panel groups: a plan whose groups PasarGuard picks, or
    one that chose none, has none to move the service onto.
    """
    if not other_category:
        return offered_plans(plans, current_plan=current_plan)
    return [p for p in plans if may_renew_onto(current_plan, p) or plan_names_groups(p)]


async def current_plan_of(session: AsyncSession, service: Any) -> Plan | None:
    """The service's own plan, active or not: its category decides where a renewal may go."""
    plan_id = getattr(service, "plan_id", None)
    return await session.get(Plan, int(plan_id)) if plan_id else None


async def selection_terms(session: AsyncSession, *, service: Any, plan: Any, shop_id: int | None) -> dict:
    """The terms to freeze for renewing ``service`` onto ``plan``.

    Within the service's category they are the plan's own. Another category's plan, when the shop
    allows it, starts the service afresh on that plan's panel groups and carries nothing over.
    """
    terms = renewal_terms(plan)
    if not is_other_category(await current_plan_of(session, service), plan):
        return terms
    if not allows_other_category(await get_all_settings(session, reseller_id=shop_id)):
        raise ValueError(OWN_CATEGORY_ONLY)
    if plan_uses_panel_groups(plan):
        raise ValueError(OTHER_CATEGORY_UNSUPPORTED)
    return other_category_terms(terms, await _other_category_groups(session, plan, shop_id))


async def _other_category_groups(session: AsyncSession, plan: Any, shop_id: int | None) -> list[int]:
    pg = await pasarguard.get_pg_for_reseller(session, shop_id) if shop_id else pasarguard.get_pg()
    try:
        group_ids = await plan_target_group_ids(pg, plan)
    except PANEL_ERRORS as exc:
        raise ValueError(PANEL_DOWN) from exc
    if not group_ids:
        raise ValueError(OTHER_CATEGORY_UNSUPPORTED)
    return group_ids


def other_category_terms(terms: dict, group_ids: list[int]) -> dict:
    """Terms that start afresh on ``group_ids``: nothing of the old period carries over."""
    return {
        **terms, "carry_volume": False, "carry_time": False, "carry_remaining": False,
        "group_ids": [int(g) for g in group_ids],
    }


def preview_terms_match(quoted: Any, plan: Any) -> bool:
    """Whether terms a preview showed still describe ``plan`` (a plan edit since then voids them)."""
    if not isinstance(quoted, dict):
        return False
    expected = renewal_terms(plan)
    if "group_ids" in quoted:
        group_ids = terms_group_ids(quoted)
        if not group_ids or group_ids != quoted["group_ids"]:
            return False
        expected = other_category_terms(expected, group_ids)
    return quoted == expected


def renewal_choices(plans: list[Any], categories: list[Any], *, current_plan_id: int | None) -> RenewalChoices:
    """Group the shop's renewable ``plans``; ``categories`` are the shop's categories that list them."""
    current = next((p for p in plans if current_plan_id is not None and int(p.id) == int(current_plan_id)), None)
    relations = {int(p.id): renewal_relation(current, p) for p in plans}
    ordered = sorted(plans, key=lambda p: relations[int(p.id)] != RENEWAL_CURRENT)
    used = {int(p.category_id) for p in plans if getattr(p, "category_id", None) is not None}
    return RenewalChoices(
        options=ordered,
        current=current,
        categories=[c for c in categories if int(c.id) in used],
        relations=relations,
    )


def _plan_size(plan) -> tuple[float, float]:
    """(volume, days) where an unset or zero value means unlimited."""
    volume = float(plan.data_limit_gb or 0)
    days = float(plan.duration_days or 0)
    return (volume if volume > 0 else math.inf, days if days > 0 else math.inf)


def renewal_relation(current_plan, target_plan) -> str | None:
    """How renewing onto ``target_plan`` compares to the service's plan; None when it is not comparable."""
    if current_plan is None:
        return None
    if int(target_plan.id) == int(current_plan.id):
        return RENEWAL_CURRENT
    current, target = _plan_size(current_plan), _plan_size(target_plan)
    if target == current:
        return None
    if all(t >= c for t, c in zip(target, current, strict=True)):
        return RENEWAL_UPGRADE
    if all(t <= c for t, c in zip(target, current, strict=True)):
        return RENEWAL_DOWNGRADE
    return None


class RenewalPendingReview(ValueError):
    def __init__(self):
        super().__init__("نتیجه تمدید نیاز به بررسی پشتیبانی دارد؛ پرداخت شما ثبت شده است. دوباره خرید نکنید.")


def renewal_terms(plan) -> dict:
    volume = plan.data_limit_gb
    days = plan.duration_days
    if volume is not None and (
        isinstance(volume, bool) or not math.isfinite(float(volume)) or float(volume) < 0
    ):
        raise ValueError("حجم پلن تمدید نامعتبر است")
    if isinstance(days, bool) or days is None or int(days) != days or days < 0:
        raise ValueError("مدت پلن تمدید نامعتبر است")
    volume_bytes = int(float(volume) * GB) if volume else None
    if volume_bytes is not None and volume_bytes <= 0:
        raise ValueError("حجم پلن تمدید نامعتبر است")
    return {
        "version": 1,
        "volume_bytes": volume_bytes,
        "duration_seconds": int(days) * 86400,
        # Frozen on the order so a later plan edit cannot change a paid renewal.
        "carry_volume": plan_carries(plan, CARRY_VOLUME),
        "carry_time": plan_carries(plan, CARRY_TIME),
        # Read by code before the split (a rollback): true only when both parts carry.
        "carry_remaining": plan_carries(plan, CARRY_VOLUME) and plan_carries(plan, CARRY_TIME),
        # The plan's device limit wins on every renewal; absent leaves the user's own (and keeps
        # quotes issued before device limits equal to the terms of a plan that sets none).
        **renewal_device_terms(plan),
    }


def terms_group_ids(terms: dict) -> list[int]:
    """The panel groups frozen on the terms (only a reservation from another category has them)."""
    raw = terms.get("group_ids")
    if not isinstance(raw, list):
        return []
    return [int(g) for g in raw if type(g) is int and g > 0]


def terms_carry(terms: dict) -> tuple[bool, bool]:
    """``(volume, time)`` carry of frozen terms; orders paid before the split hold one flag."""
    both = bool(terms.get("carry_remaining", True))
    return bool(terms.get("carry_volume", both)), bool(terms.get("carry_time", both))


def carry_loss_warning(
    *, lost_bytes: int | None, lost_seconds: int | None, volume_after: str, time_after: str
) -> str | None:
    """The buyer-facing warning for a renewal that drops part of the quota: what is lost, what remains.

    None when nothing is left to lose (an unlimited or used-up quota is not "lost").
    """
    labels: list[str] = []
    lost: list[str] = []
    if lost_bytes:
        labels.append("حجم")
        lost.append(f"{format_bytes(lost_bytes)} حجم")
    if lost_seconds and lost_seconds >= 60:
        days = f"{lost_seconds / 86400:.1f}".rstrip("0").rstrip(".")
        labels.append("زمان")
        lost.append(f"{days} روز زمان")
    if not lost:
        return None
    return (
        f"⚠️ توجه: مانده {' و '.join(labels)} به دوره جدید منتقل نمی‌شود؛ "
        f"با این تمدید، {' و '.join(lost)} باقی‌ماندهٔ فعلی شما از بین می‌رود. "
        f"بعد از تمدید فقط {volume_after} حجم و {time_after} زمان خواهید داشت."
    )


def _renewal_warnings(
    *, carry_volume: bool, carry_time: bool, on_hold: bool, remaining, added, old_seconds, seconds, new_seconds,
    volume_after: str, time_after: str,
) -> list[str]:
    warnings = []
    loss = carry_loss_warning(
        lost_bytes=None if carry_volume else remaining,
        lost_seconds=None if carry_time else old_seconds,
        volume_after=volume_after, time_after=time_after,
    )
    if loss:
        warnings.append(loss)
    if on_hold and new_seconds is None:
        warnings.append("پلن زمان نامحدود، سرویس را بدون انتظار برای اتصال فعال می‌کند.")
    if remaining is None and added is not None:
        warnings.append("با این پلن، حجم نامحدود به حجم محدود پلن تبدیل می‌شود.")
    if old_seconds is None and seconds:
        warnings.append("با این پلن، زمان نامحدود به مدت محدود پلن تبدیل می‌شود.")
    return warnings


def calculate_renewal(info: dict, terms: dict, *, now: int | None = None) -> dict:
    info = validate_service_info(info)
    if info.get("error"):
        raise ValueError("اطلاعات زمان یا حجم سرویس کامل نیست؛ دوباره به‌روزرسانی کنید")
    now = int(time.time()) if now is None else int(now)
    carry_volume, carry_time = terms_carry(terms)
    used = info["used_traffic"]
    old_limit = info["data_limit"]
    remaining = max(0, old_limit - used) if old_limit else None
    added = terms["volume_bytes"]
    transferred = (remaining or 0) if carry_volume and added is not None else 0
    new_remaining = None if added is None else transferred + added
    limit = None if new_remaining is None else used + new_remaining
    old_expire = parse_expire(info.get("expire", info.get("expire_date")))
    if old_expire is not None and old_expire.tzinfo is None:
        old_expire = old_expire.replace(tzinfo=timezone.utc)
    expire_ts = int(old_expire.timestamp()) if old_expire else None
    seconds = terms["duration_seconds"]
    on_hold = is_on_hold_status(info.get("status")) and expire_ts is None
    old_seconds = hold_duration_from_info(info) if on_hold else (
        max(0, expire_ts - now) if expire_ts is not None else None
    )
    carried_seconds = (old_seconds or 0) if carry_time and seconds else 0
    new_seconds = None if seconds == 0 else carried_seconds + seconds
    target_expire = None if new_seconds is None or on_hold else now + new_seconds
    pending_start = on_hold and new_seconds is not None
    payload = {"status": "on_hold" if pending_start else "active", "data_limit": limit or 0, "expire": target_expire or 0}
    if pending_start:
        payload["on_hold_expire_duration"] = new_seconds
    payload.update(renewal_device_payload(terms))
    group_ids = terms_group_ids(terms)
    if group_ids:
        # A reservation from another category moves the user onto the new plan's groups.
        payload["group_ids"] = group_ids
    volume_label = lambda value: "نامحدود" if value is None else format_bytes(value)
    time_label = lambda value: "نامحدود" if value is None else f"{value / 86400:.2f}".rstrip("0").rstrip(".") + " روز"
    carry_note = {True: " (منتقل می‌شود)", False: " (از بین می‌رود)"}
    rows = [
        ("حجم مانده", f"{volume_label(remaining)}{carry_note[carry_volume]}"),
        ("حجم پلن", volume_label(added)),
        ("حجم پس از تمدید", volume_label(new_remaining)),
        ("زمان مانده", f"{time_label(old_seconds)}{carry_note[carry_time]}"),
        ("زمان پلن", time_label(seconds or None)),
        ("زمان پس از تمدید", time_label(new_seconds) + (" پس از اتصال" if pending_start else "")),
    ]
    if target_expire:
        rows.append(("انقضای جدید", format_expire_short(target_expire)))
    warnings = _renewal_warnings(
        carry_volume=carry_volume, carry_time=carry_time, on_hold=on_hold, remaining=remaining,
        added=added, old_seconds=old_seconds, seconds=seconds, new_seconds=new_seconds,
        volume_after=volume_label(new_remaining), time_after=time_label(new_seconds),
    )
    device_row, device_warning = renewal_device_summary(info.get("hwid_limit"), terms)
    rows.extend(device_row)
    warnings.extend(device_warning)
    return {
        "payload": payload, "remaining_bytes": remaining,
        # What this renewal moves into the new period (renewal_category refuses it across categories).
        "carried_bytes": transferred, "carried_seconds": carried_seconds,
        "result_remaining_bytes": new_remaining, "result_seconds": new_seconds,
        "carry_remaining": carry_volume and carry_time,
        "carry_volume": carry_volume, "carry_time": carry_time,
        # Where the new period starts, for display (service_period); not part of the panel write.
        "period_start": {"used": used, "lifetime": info.get("lifetime_used_traffic")},
        # The same figures as label/value pairs (the rich preview's table) and as text lines.
        "rows": rows, "lines": [f"{label}: {value}" for label, value in rows],
        "warnings": warnings, "notice": PREVIEW_NOTICE,
    }


async def validate_renewal_selection(session, *, user_id, service, plan, shop_id):
    if not plan or not plan.is_active:
        raise ValueError("پلن تمدید نامعتبر است")
    if plan.is_trial:
        raise ValueError("پلن تست برای تمدید مجاز نیست")
    if plan.owner_reseller_id != shop_id:
        raise ValueError("این پلن در این فروشگاه موجود نیست")
    await assert_service_may_renew(session, user_id=user_id, service=service, shop_id=shop_id)
    return await selection_terms(session, service=service, plan=plan, shop_id=shop_id)


async def assert_service_may_renew(session: AsyncSession, *, user_id: int, service: Any, shop_id: int | None) -> None:
    """Refuse a renewal, or a plan change, of a service that is not this customer's or may not change now."""
    if service.bot_user_id != user_id:
        raise ValueError("سرویس متعلق به شما نیست")
    if not service.pg_user_id or (service.remark or "").strip() == "linked":
        raise ValueError("تمدید این سرویس از این مسیر ممکن نیست")
    await assert_not_frozen(session, service.id)
    await assert_service_not_held(session, service.id)
    assert_service_on_panel(service)
    from app.services.service_automation import service_shop_id
    if await service_shop_id(session, service) != shop_id:
        raise ValueError("سرویس این فروشگاه نیست")
    await assert_service_quota_available(session, service.id)


async def preview_renewal(session, *, user_id, service, plan) -> dict:
    from app.services.orders import _shop_reseller_id

    shop_id = _shop_reseller_id()
    terms = await validate_renewal_selection(
        session, user_id=user_id, service=service, plan=plan, shop_id=shop_id,
    )
    pg = for_service(
        await pasarguard.get_pg_for_reseller(session, shop_id) if shop_id else pasarguard.get_pg(), service
    )
    info = await pg.get_user_by_id(service.pg_user_id)
    assert_service_switched_on(info)
    result = calculate_renewal(info, terms)
    result.pop("payload")
    result.pop("period_start")
    if terms_group_ids(terms):
        result["warnings"].insert(0, OTHER_CATEGORY_NOTICE)
    quote = await quote_product(session, plan, shop_id=shop_id)
    return {**result, **quote.payload(), "terms": terms, "plan_name": plan.name, "request_key": secrets.token_hex(16)}
