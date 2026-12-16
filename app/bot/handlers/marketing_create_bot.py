"""New gift codes and new catalog discounts from the owner and shop bots.

Short forms on the gift-code list («🎁 کدهای هدیه») and the discount list («🏷 تخفیف‌ها»).
They save through the same services as the web forms (``create_gift_code`` and
``create_discount``), which validate every value and scope every write by the shop the
signed-in staff manages. Plan limits, purchase types and editing stay on the web page.
"""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import REQUEST_KEY, BotContext, Choice, Step, Wizard, register_wizard, whole_number
from app.bot.nav_input import QuickAnswer, zero_answer
from app.bot.marketing_panels import GIFT_PANEL_CALLBACK, SHOP_GIFT_PANEL_CALLBACK
from app.bot.shop_marketing_entries import DISCOUNTS_CALLBACK
from app.db.models import Plan, PlanCategory
from app.services.catalog_discounts import MODES, SCOPES, DiscountInput, create_discount, discount_scope
from app.services.catalog_pricing import MAX_PRICE
from app.services.db_safe import rollback_quiet
from app.services.gift_codes import (
    GIFT_CODES_PERMISSION,
    MAX_AMOUNT,
    MAX_EXPIRY_DAYS,
    MAX_USES,
    create_gift_code,
    gift_code_scope,
)
from app.services.numbers import to_fa_digits
from app.services.staff_audit import actor_from_staff

CHOICE_LIMIT = 30
MAX_DISCOUNT_HOURS = 8760
AUTO_CODE = "-"
# A generated code is taken from the form's request key, so a repeated «ثبت» names the same code
# and the second save is refused by the unique code instead of creating a second code.
AUTO_CODE_PREFIX = "GIFT-"
AUTO_CODE_LENGTH = 10
YES_NO = (Choice("1", "بله"), Choice("0", "خیر"))
GIFT_KIND_CHOICES = (Choice("wallet", "💰 شارژ کیف پول"), Choice("discount", "٪ تخفیف خرید"))
REDUCTION_CHOICES = (Choice("percent", "٪ درصدی"), Choice("amount", "💰 مبلغ ثابت (تومان)"))


def _text(label: str, upper: int) -> Any:
    def parse(raw: str) -> str:
        text = raw.strip()
        if not 1 <= len(text) <= upper:
            raise ValueError(f"«{label}» باید بین ۱ تا {to_fa_digits(upper)} نویسه باشد")
        return text

    return parse


# ---- gift codes --------------------------------------------------------------------------------


async def _gift_actor(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(
        session, ctx, permission=GIFT_CODES_PERMISSION, scope=gift_code_scope, shop_action="res_gift_codes",
    )


def _gift_back(actor: FeatureActor) -> str:
    return GIFT_PANEL_CALLBACK if actor.shop_id is None else SHOP_GIFT_PANEL_CALLBACK


def _code(raw: str) -> str:
    text = "".join(raw.split()).upper()
    if text == AUTO_CODE:
        return ""
    if not 3 <= len(text) <= 64:
        raise ValueError("کد باید بین ۳ تا ۶۴ نویسه باشد؛ یا «🎲 کد خودکار» را بزنید")
    return text


def auto_code(request_key: str) -> str:
    return AUTO_CODE_PREFIX + request_key[:AUTO_CODE_LENGTH].upper()


def gift_rules(values: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    """The ``create_gift_code`` rules the form describes; 0 means "none" for the optional limits."""
    is_discount = values.get("kind") == "discount"
    per_user = int(values.get("per_user") or 0)
    cap = int(values.get("max_discount") or 0)
    days = int(values.get("expire_days") or 0)
    return {
        "kind": "discount" if is_discount else "wallet",
        "amount": 0 if is_discount else int(values.get("amount") or 0),
        "percent": int(values.get("percent") or 0) if is_discount else 0,
        "max_discount_toman": cap if is_discount and cap > 0 else None,
        "max_uses": int(values.get("max_uses") or 1),
        "max_uses_per_user": per_user or None,
        "expires_at": now + timedelta(days=days) if days > 0 else None,
        "first_purchase_only": is_discount and values.get("first_only") == "1",
    }


async def _create_gift_code(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
    code = str(values.get("code") or "") or auto_code(str(values.get(REQUEST_KEY) or ""))
    try:
        row = await create_gift_code(
            session, code=code, reseller_id=actor.shop_id,
            audit=actor_from_staff(actor.staff, shop_id=actor.shop_id),
            **gift_rules(values, now=datetime.now(timezone.utc)),
        )
    except ValueError:
        await rollback_quiet(session)
        raise
    return f"کد <code>{html.escape(row.code)}</code> ساخته شد."


def _is_discount(values: dict[str, Any]) -> bool:
    return values.get("kind") == "discount"


GIFT_CODE_WIZARD = register_wizard(Wizard(
    key="gc_new",
    title="کد هدیهٔ تازه",
    intro="محدودیت پلن و نوع خرید را بعداً از وب‌پنل می‌توانید اضافه کنید.",
    steps=(
        Step("kind", "نوع کد", "نوع کد:", choices=GIFT_KIND_CHOICES),
        Step("amount", "مبلغ شارژ", "مبلغ شارژ کیف پول به تومان:",
             parse=whole_number("مبلغ شارژ", 1, MAX_AMOUNT), when=lambda v: not _is_discount(v)),
        Step("percent", "درصد تخفیف", "چند درصد تخفیف؟ (۱ تا ۱۰۰)",
             parse=whole_number("درصد تخفیف", 1, 100), when=_is_discount),
        Step("max_discount", "سقف تخفیف", "سقف تخفیف هر خرید به تومان (۰ = بدون سقف):",
             parse=whole_number("سقف تخفیف", 0, MAX_AMOUNT), when=_is_discount,
             quick=(zero_answer("بدون سقف"),)),
        Step("first_only", "فقط خرید اول", "فقط برای اولین خرید مشتری؟", choices=YES_NO, when=_is_discount),
        Step("max_uses", "سقف کل استفاده", f"کد روی هم چند بار استفاده شود؟ (۱ تا {to_fa_digits(MAX_USES)})",
             parse=whole_number("سقف کل استفاده", 1, MAX_USES)),
        Step("per_user", "سقف هر مشتری", "هر مشتری چند بار؟ (۰ = بدون محدودیت)",
             parse=whole_number("سقف هر مشتری", 0, MAX_USES), quick=(zero_answer("بدون محدودیت"),)),
        Step("expire_days", "اعتبار (روز)", "چند روز معتبر باشد؟ (۰ = بدون تاریخ انقضا)",
             parse=whole_number("اعتبار", 0, MAX_EXPIRY_DAYS), quick=(zero_answer("بدون انقضا"),)),
        Step("code", "کد", "متن کد را بفرستید (حروف انگلیسی و عدد)، یا «🎲 کد خودکار» را بزنید.", parse=_code,
             quick=(QuickAnswer("🎲 کد خودکار", "-"),)),
    ),
    authorize=_gift_actor,
    submit=_create_gift_code,
    back=_gift_back,
    labels={"code": lambda value: value or "خودکار"},
))


# ---- catalog discounts -------------------------------------------------------------------------


async def _discount_actor(session: AsyncSession, ctx: BotContext) -> FeatureActor | None:
    return await feature_actor(
        session, ctx, permission="catalog_discounts", scope=discount_scope, shop_action="res_discounts",
    )


async def _plan_choices(session: AsyncSession, actor: FeatureActor, _values: dict[str, Any]) -> list[Choice]:
    rows = await session.execute(
        select(Plan.id, Plan.name)
        .where(Plan.owner_reseller_id == actor.shop_id, Plan.is_active.is_(True), Plan.is_trial.is_(False))
        .order_by(Plan.id)
        .limit(CHOICE_LIMIT)
    )
    return [Choice(str(row.id), row.name) for row in rows]


async def _category_choices(session: AsyncSession, actor: FeatureActor, _values: dict[str, Any]) -> list[Choice]:
    rows = await session.execute(
        select(PlanCategory.id, PlanCategory.name)
        .where(
            PlanCategory.owner_reseller_id == actor.shop_id, PlanCategory.is_active.is_(True),
            PlanCategory.audience == "users",
        )
        .order_by(PlanCategory.id)
        .limit(CHOICE_LIMIT)
    )
    return [Choice(str(row.id), row.name) for row in rows]


def discount_input(values: dict[str, Any]) -> DiscountInput:
    scope = str(values.get("scope") or "")
    mode = str(values.get("mode") or "")
    kind = str(values.get("kind") or "")
    return DiscountInput(
        title=str(values.get("title") or ""),
        scope=scope,
        mode=mode,
        reduction_kind=kind,
        reduction_value=int(values.get("percent" if kind == "percent" else "amount") or 0),
        duration_hours=int(values.get("hours") or 0) if mode == "temporary" else None,
        plan_id=int(values["plan"]) if scope == "plan" and str(values.get("plan") or "").isdigit() else None,
        category_id=int(values["category"]) if scope == "category" and str(values.get("category") or "").isdigit() else None,
        notify=values.get("notify") == "1",
        request_key=str(values.get(REQUEST_KEY) or ""),
    )


async def _create_discount(session: AsyncSession, actor: FeatureActor, values: dict[str, Any]) -> str:
    try:
        row = await create_discount(session, actor.staff, discount_input(values))
    except (ValueError, PermissionError) as exc:
        await rollback_quiet(session)
        raise ValueError(str(exc)) from exc
    return f"تخفیف «{html.escape(row.title)}» فعال شد."


SCOPE_CHOICES = tuple(Choice(key, label) for key, label in SCOPES.items())
MODE_CHOICES = tuple(Choice(key, label) for key, label in MODES.items())

DISCOUNT_WIZARD = register_wizard(Wizard(
    key="dsc_new",
    title="تخفیف تازه",
    intro="تخفیف زمان‌دار بعد از مدتش خودبه‌خود تمام می‌شود؛ کاهش دائمی قیمت پایه را تا وقتی متوقف نکنید کم می‌کند.",
    steps=(
        Step("title", "عنوان", "عنوان تخفیف را بفرستید (در اطلاع‌رسانی به مشتری‌ها هم دیده می‌شود).",
             parse=_text("عنوان", 128)),
        Step("scope", "محدوده", "تخفیف روی کدام بخش باشد؟", choices=SCOPE_CHOICES),
        Step("plan", "پلن", "پلن را انتخاب کنید:", load_choices=_plan_choices, when=lambda v: v.get("scope") == "plan"),
        Step("category", "دسته‌بندی", "دسته‌بندی را انتخاب کنید:", load_choices=_category_choices,
             when=lambda v: v.get("scope") == "category"),
        Step("mode", "نوع", "نوع تخفیف:", choices=MODE_CHOICES),
        Step("kind", "نحوهٔ کاهش", "قیمت چطور کم شود؟", choices=REDUCTION_CHOICES),
        Step("percent", "درصد", "چند درصد؟ (۱ تا ۱۰۰)", parse=whole_number("درصد", 1, 100),
             when=lambda v: v.get("kind") == "percent"),
        Step("amount", "مبلغ", "چند تومان از قیمت کم شود؟", parse=whole_number("مبلغ", 1, MAX_PRICE),
             when=lambda v: v.get("kind") == "amount"),
        Step("hours", "مدت (ساعت)", f"چند ساعت فعال بماند؟ (۱ تا {to_fa_digits(MAX_DISCOUNT_HOURS)})",
             parse=whole_number("مدت", 1, MAX_DISCOUNT_HOURS), when=lambda v: v.get("mode") == "temporary"),
        Step("notify", "اطلاع‌رسانی", "به مشتری‌ها پیام اطلاع‌رسانی فرستاده شود؟", choices=YES_NO),
    ),
    authorize=_discount_actor,
    submit=_create_discount,
    back=lambda _actor: DISCOUNTS_CALLBACK,
))
