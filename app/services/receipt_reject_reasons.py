"""Why a receipt was rejected: the built-in reasons, a shop's own reasons, and its changes to both.

Built-in reasons are constants here, so a new one reaches every shop; the database keeps only what a shop
changed or added. Every read and write takes the shop as ``shop_id`` (``None`` = the platform) and filters
on it, so a reference from a callback or a form can never reach another shop's reason.

A reason has a *reference* («s.fake» or «c.12»), short enough for callback data, and a *code* («fake» or
«custom:12»), which is stored on the payment. The penalty and its duration are read when a rejection is
recorded; changing them later never changes past rejections.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sqlalchemy import ColumnElement, delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import Payment, PaymentReceiptFingerprint, PaymentStatus, ReceiptRejectReason
from app.services.numbers import to_fa_digits
from app.services.shop_scope import is_platform_admin, shop_owner_id

PERMISSION = "shop_settings"
TITLE_MAX = 60
CUSTOMER_TEXT_MAX = 300
PENALTY_MAX = 50
DURATION_MAX_DAYS = 730
PENALTY_CHOICES = (0, 2, 5, 10, 15, 20, 30, 40, 50)
DURATION_CHOICES = (30, 60, 90, 180, 365)
# Own reasons per shop, so the bot's picker stays a usable keyboard.
MAX_CUSTOM_REASONS = 12
BUTTON_LABEL_LENGTH = 40
SYSTEM_PREFIX, CUSTOM_PREFIX = "s", "c"
CUSTOM_CODE_PREFIX = "custom:"
REF_PATTERN = r"(?:s\.[a-z_]{1,32}|c\.[0-9]{1,10})"
# Namespace for ``pg_advisory_xact_lock(namespace, shop)``; any constant unique to this module.
_LOCK_NAMESPACE = 7_301_183
_REF = re.compile(REF_PATTERN)
_WHITESPACE = re.compile(r"\s+")

CODE_FAKE = "fake"
CODE_REUSED = "reused"
CODE_CUSTOMER_CANCEL = "customer_cancel"

NOT_FOUND = "این دلیل پیدا نشد؛ شاید حذف یا خاموش شده باشد"
REASON_REQUIRED = "دلیل رد را انتخاب کنید"
TITLE_REQUIRED = "عنوان دلیل را بنویسید"
TITLE_TOO_LONG = f"عنوان دلیل حداکثر {to_fa_digits(TITLE_MAX)} نویسه است"
CUSTOMER_TEXT_REQUIRED = "متنی را که مشتری می‌بیند بنویسید"
CUSTOMER_TEXT_TOO_LONG = f"متن مشتری حداکثر {to_fa_digits(CUSTOMER_TEXT_MAX)} نویسه است"
PENALTY_INVALID = f"کسر امتیاز باید عددی از ۰ تا {PENALTY_MAX} باشد"
DURATION_INVALID = f"مدت اثر باید عددی از ۱ تا {DURATION_MAX_DAYS} روز یا «همیشگی» باشد"
LIMIT_REACHED = f"حداکثر {to_fa_digits(MAX_CUSTOM_REASONS)} دلیل اختصاصی می‌توانید داشته باشید"
LAST_REASON = "دست‌کم یک دلیل باید روشن بماند"


class RejectReasonError(ValueError):
    """A reason that breaks a rule or does not exist here; the message is safe to show to staff."""


@dataclass(frozen=True, slots=True)
class RejectReason:
    ref: str
    code: str
    title: str
    customer_text: str
    penalty: int = 0
    # How long the penalty counts; None = for good.
    duration_days: int | None = None
    needs_confirmation: bool = False
    is_enabled: bool = True
    is_changed: bool = False

    @property
    def is_system(self) -> bool:
        return self.ref.startswith(f"{SYSTEM_PREFIX}.")


@dataclass(frozen=True, slots=True)
class ReasonDraft:
    """What staff submit for one reason, before it is checked. A built-in reason keeps its own title."""

    title: str
    customer_text: str
    penalty: object = 0
    duration_days: object = None
    is_enabled: bool = True


def _system(
    code: str, title: str, customer_text: str, *, penalty: int = 0, days: int | None = None, confirm: bool = False
) -> RejectReason:
    return RejectReason(f"{SYSTEM_PREFIX}.{code}", code, title, customer_text, penalty, days, confirm)


# In the order the reviewer sees them: the everyday reasons first, the accusations after them.
SYSTEM_REASONS: tuple[RejectReason, ...] = (
    _system("not_received", "مبلغ به حساب نرسیده", "واریزی با این مشخصات به حساب ما نرسیده است.", penalty=15, days=180),
    _system("amount_less", "واریز کمتر از مبلغ", "مبلغ واریزشده کمتر از مبلغ درخواستی است.", penalty=5, days=90),
    _system("unreadable", "تصویر ناخوانا", "رسید ناخوانا است؛ لطفاً تصویر واضح‌تری بفرستید.", penalty=2, days=30),
    _system("unrelated_image", "تصویر نامربوط", "تصویر ارسالی رسید پرداخت نیست.", penalty=3, days=60),
    _system("old_receipt", "رسید قدیمی", "این رسید مربوط به قبل از این سفارش است.", penalty=10, days=180),
    _system("wrong_card", "واریز به کارت اشتباه", "مبلغ به کارتی جز کارت اعلام‌شده واریز شده است.", penalty=2, days=60),
    _system("name_mismatch", "نام واریزکننده متفاوت", "نام واریزکننده با اطلاعات سفارش یکی نیست.", penalty=5, days=90),
    _system(CODE_CUSTOMER_CANCEL, "انصراف مشتری", "پرداخت به درخواست شما لغو شد."),
    _system(
        CODE_REUSED, "رسید تکراری", "این رسید قبلاً برای پرداخت دیگری ثبت شده است.", penalty=30, days=365, confirm=True
    ),
    # The customer is told politely that the receipt was not accepted, never accused.
    _system(
        CODE_FAKE, "رسید جعلی", "رسید ارسالی تأیید نشد. اگر مبلغ را واریز کرده‌اید، با پشتیبانی تماس بگیرید.",
        penalty=40, days=365, confirm=True,
    ),
)
_SYSTEM_BY_CODE = {reason.code: reason for reason in SYSTEM_REASONS}
# A rejection nobody judged (emptying the queue, a bulk action): never offered in a picker, never a penalty.
STAFF_CLEANUP = _system("staff_cleanup", "رد بدون بررسی", "")
# Rejections that say nothing about the customer.
NEUTRAL_CODES = frozenset({STAFF_CLEANUP.code, CODE_CUSTOMER_CANCEL})


def reasons_shop(staff: dict) -> int | None:
    """The shop whose reasons ``staff`` manages (None = platform); ``PermissionError`` without a shop."""
    if is_platform_admin(staff):
        return None
    shop_id = shop_owner_id(staff)
    if not shop_id:
        raise PermissionError("محدوده فروشگاه مشخص نیست")
    return int(shop_id)


def _in_shop(shop_id: int | None) -> ColumnElement[bool]:
    if shop_id is None:
        return ReceiptRejectReason.shop_id.is_(None)
    return ReceiptRejectReason.shop_id == int(shop_id)


def _from_row(row: ReceiptRejectReason) -> RejectReason | None:
    """The reason a row stands for; None for a change to a built-in reason that no longer exists."""
    if row.system_code is None:
        return RejectReason(
            f"{CUSTOM_PREFIX}.{row.id}", f"{CUSTOM_CODE_PREFIX}{row.id}", row.title, row.customer_text,
            row.penalty, row.duration_days, row.needs_confirmation, row.is_enabled,
        )
    system = _SYSTEM_BY_CODE.get(row.system_code)
    if system is None:
        return None
    return replace(
        system, customer_text=row.customer_text, penalty=row.penalty, duration_days=row.duration_days,
        is_enabled=row.is_enabled, is_changed=True,
    )


async def list_reasons(
    session: AsyncSession, shop_id: int | None, *, include_disabled: bool = False
) -> list[RejectReason]:
    """The shop's reasons: built-in ones first, in their fixed order, then its own, oldest first."""
    rows = (await session.scalars(
        select(ReceiptRejectReason).where(_in_shop(shop_id)).order_by(ReceiptRejectReason.id)
        .limit(len(SYSTEM_REASONS) + MAX_CUSTOM_REASONS * 2)
    )).all()
    stored = [(row, _from_row(row)) for row in rows]
    changed = {row.system_code: reason for row, reason in stored if row.system_code and reason}
    reasons = [changed.get(system.code, system) for system in SYSTEM_REASONS]
    reasons += [reason for row, reason in stored if row.system_code is None and reason]
    return [reason for reason in reasons if include_disabled or reason.is_enabled]


async def get_reason(
    session: AsyncSession, shop_id: int | None, ref: object, *, include_disabled: bool = False
) -> RejectReason:
    """The shop's reason behind ``ref``; ``RejectReasonError`` for a missing, disabled or foreign one."""
    if not isinstance(ref, str) or not ref:
        raise RejectReasonError(REASON_REQUIRED)
    if _REF.fullmatch(ref):
        for reason in await list_reasons(session, shop_id, include_disabled=include_disabled):
            if reason.ref == ref:
                return reason
    raise RejectReasonError(NOT_FOUND)


def _line(raw: object, *, limit: int, missing: str, too_long: str) -> str:
    value = _WHITESPACE.sub(" ", raw if isinstance(raw, str) else "").strip()
    if not value:
        raise RejectReasonError(missing)
    if len(value) > limit:
        raise RejectReasonError(too_long)
    return value


def _whole(raw: object, *, low: int, high: int, error: str) -> int:
    # type(), not isinstance(): a bool is an int, and True must not become 1.
    if type(raw) is not int or not low <= raw <= high:
        raise RejectReasonError(error)
    return raw


def _checked(draft: ReasonDraft) -> dict[str, object]:
    return {
        "title": _line(draft.title, limit=TITLE_MAX, missing=TITLE_REQUIRED, too_long=TITLE_TOO_LONG),
        "customer_text": _line(
            draft.customer_text, limit=CUSTOMER_TEXT_MAX, missing=CUSTOMER_TEXT_REQUIRED,
            too_long=CUSTOMER_TEXT_TOO_LONG,
        ),
        "penalty": _whole(draft.penalty, low=0, high=PENALTY_MAX, error=PENALTY_INVALID),
        "duration_days": None if draft.duration_days is None else _whole(
            draft.duration_days, low=1, high=DURATION_MAX_DAYS, error=DURATION_INVALID
        ),
        "is_enabled": bool(draft.is_enabled),
    }


def penalty_choices(current: int) -> list[int]:
    """The penalties offered as buttons, with the stored one always among them."""
    return sorted({*PENALTY_CHOICES, current})


def duration_choices(current: int | None) -> list[int | None]:
    """The durations offered as buttons, shortest first, «for good» last."""
    days = {*DURATION_CHOICES, *([current] if current else [])}
    return [*sorted(days), None]


def draft_of(reason: RejectReason) -> ReasonDraft:
    return ReasonDraft(reason.title, reason.customer_text, reason.penalty, reason.duration_days, reason.is_enabled)


async def _lock_shop(session: AsyncSession, shop_id: int | None) -> None:
    """Serialize a shop's writes, so the cap and «one stays on» hold for two staff saving at once."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :shop)"), {"namespace": _LOCK_NAMESPACE, "shop": int(shop_id or 0)}
    )


async def create_reason(session: AsyncSession, shop_id: int | None, draft: ReasonDraft) -> RejectReason:
    """Add one of the shop's own reasons; the caller commits."""
    values = _checked(draft)
    await _lock_shop(session, shop_id)
    count = await session.scalar(
        select(func.count()).select_from(ReceiptRejectReason)
        .where(_in_shop(shop_id), ReceiptRejectReason.system_code.is_(None))
    )
    if int(count or 0) >= MAX_CUSTOM_REASONS:
        raise RejectReasonError(LIMIT_REACHED)
    row = ReceiptRejectReason(shop_id=shop_id, needs_confirmation=False, **values)
    session.add(row)
    await session.flush()
    return _from_row(row)


async def update_reason(session: AsyncSession, shop_id: int | None, ref: object, draft: ReasonDraft) -> RejectReason:
    """Save a reason's texts, penalty, duration and switch; the caller commits.

    A built-in reason keeps its title and its confirmation step, and gets a row with the shop's changes.
    """
    await _lock_shop(session, shop_id)
    current = await get_reason(session, shop_id, ref, include_disabled=True)
    values = _checked(replace(draft, title=current.title) if current.is_system else draft)
    if current.is_enabled and not values["is_enabled"] and len(await list_reasons(session, shop_id)) <= 1:
        raise RejectReasonError(LAST_REASON)
    row = await _row_of(session, shop_id, current)
    if row is None:
        row = ReceiptRejectReason(
            shop_id=shop_id, system_code=current.code, needs_confirmation=current.needs_confirmation, **values
        )
        session.add(row)
    else:
        for name, value in values.items():
            setattr(row, name, value)
        row.updated_at = datetime.now(timezone.utc)
    await session.flush()
    return _from_row(row)


async def _row_of(session: AsyncSession, shop_id: int | None, reason: RejectReason) -> ReceiptRejectReason | None:
    match = (
        ReceiptRejectReason.system_code == reason.code if reason.is_system
        else ReceiptRejectReason.id == int(reason.ref.partition(".")[2])
    )
    return await session.scalar(select(ReceiptRejectReason).where(_in_shop(shop_id), match).with_for_update())


async def set_enabled(session: AsyncSession, shop_id: int | None, ref: object, enabled: bool) -> RejectReason:
    current = await get_reason(session, shop_id, ref, include_disabled=True)
    return await update_reason(session, shop_id, ref, replace(draft_of(current), is_enabled=enabled))


async def remove_reason(session: AsyncSession, shop_id: int | None, ref: object) -> bool:
    """Delete one of the shop's own reasons, or put a built-in one back to its defaults; the caller commits.

    Returns True when the reason is gone and False when it went back to its defaults. Payments rejected
    with it keep its title.
    """
    await _lock_shop(session, shop_id)
    current = await get_reason(session, shop_id, ref, include_disabled=True)
    if not current.is_system and current.is_enabled and len(await list_reasons(session, shop_id)) <= 1:
        raise RejectReasonError(LAST_REASON)
    row = await _row_of(session, shop_id, current)
    if row is not None:
        await session.execute(delete(ReceiptRejectReason).where(ReceiptRejectReason.id == row.id))
    return not current.is_system


async def looks_reused(session: AsyncSession, payment: Payment) -> bool:
    """Whether the receipt's image already paid for something, or came from someone else.

    A customer who sends the same genuine receipt again after a rejection is not reusing it.
    """
    mine, other = aliased(PaymentReceiptFingerprint), aliased(PaymentReceiptFingerprint)
    found = await session.scalar(
        select(other.id)
        .join(mine, or_(other.file_unique_id == mine.file_unique_id, other.sha256 == mine.sha256))
        .join(Payment, Payment.id == other.payment_id)
        .where(
            mine.payment_id == int(payment.id),
            other.payment_id != int(payment.id),
            or_(Payment.status == PaymentStatus.APPROVED.value, Payment.user_id != int(payment.user_id)),
        )
        .limit(1)
    )
    return found is not None


async def reasons_for_review(session: AsyncSession, payment: Payment, shop_id: int | None) -> list[RejectReason]:
    """The reasons a reviewer may pick for ``payment``; «reused» comes first when the image was used before."""
    reasons = await list_reasons(session, shop_id)
    if any(reason.code == CODE_REUSED for reason in reasons) and await looks_reused(session, payment):
        reasons.sort(key=lambda reason: reason.code != CODE_REUSED)
    return reasons


def button_label(title: str) -> str:
    return title if len(title) <= BUTTON_LABEL_LENGTH else title[: BUTTON_LABEL_LENGTH - 1] + "…"


def picker_items(reasons: Iterable[RejectReason]) -> list[dict[str, object]]:
    """What a reviewer's screen needs of each reason."""
    return [
        {"ref": r.ref, "title": r.title, "customer_text": r.customer_text, "confirm": r.needs_confirmation}
        for r in reasons
    ]
