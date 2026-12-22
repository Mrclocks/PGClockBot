"""How far a shop can trust a customer's receipts: a score from 0 to 100 and the events behind it.

Every customer starts at ``START_SCORE``. A rejected receipt takes off the penalty of its reason, an
approved one adds a little, and staff can undo an event or change the score by hand. An event stops
counting when it expires or is undone. The score is summed from the events when it is read, by one query
for any number of customers, so there is no stored total that two reviewers could overwrite.

Everything belongs to one shop (``shop_id`` None = the platform): a shop never sees what another shop
recorded. Customers never see the score, the penalties or the notes.

The ``record_*`` functions add to the caller's transaction, so an event exists exactly when the decision
behind it does. Decisions nobody made (automatic approvals, emptying the queue) record nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import ColumnElement, Row, Select, String, and_, case, cast, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, CustomerTrustEvent, Order, Payment, PaymentStatus
from app.services.authz import authz_from_staff, can_shop
from app.services.list_query import ilike_pattern
from app.services.numbers import to_fa_digits
from app.services.receipt_reject_reasons import (
    CODE_FAKE,
    NEUTRAL_CODES,
    SYSTEM_PREFIX,
    RejectReason,
    get_reason,
)
from app.services.shop_manual_adjust import ManualAdjustError, adjustable_customer
from app.services.shop_membership import is_shop_customer
from app.services.shop_scope import payment_shop_id
from app.services.staff_audit import StaffActor, add_staff_action

VIEW_PERMISSION = "payments"
ADJUST_PERMISSION = "trust_adjust"

START_SCORE = 70
TRUSTED_FROM, NORMAL_FROM, SUSPICIOUS_FROM = 80, 50, 25
FAKE_WINDOW = timedelta(days=90)
FAKES_FOR_RISKY = 2
# An approved receipt helps a little and for a while; the cap stops many tiny payments buying trust.
BONUS_POINTS = 2
BONUS_LASTS = timedelta(days=180)
BONUS_WINDOW = timedelta(days=30)
BONUS_WINDOW_CAP = 10
ADJUST_MAX = 30
NOTE_MAX = 200
ACTOR_MAX = 128
PAGE_SIZE = 30
HISTORY_LIMIT = 50
REPORT_DAYS = 30
REPORT_LIMIT = 8

KIND_REJECT, KIND_BONUS, KIND_FAKE, KIND_MANUAL = "reject", "bonus", "fake", "manual"
LEVEL_TRUSTED, LEVEL_NORMAL, LEVEL_SUSPICIOUS, LEVEL_RISKY = "trusted", "normal", "suspicious", "risky"
LEVEL_LABELS = {
    LEVEL_TRUSTED: "معتمد", LEVEL_NORMAL: "عادی", LEVEL_SUSPICIOUS: "مشکوک", LEVEL_RISKY: "پرریسک",
}
LEVEL_ICONS = {LEVEL_TRUSTED: "🟢", LEVEL_NORMAL: "🔵", LEVEL_SUSPICIOUS: "🟠", LEVEL_RISKY: "🔴"}
LOW_LEVELS = frozenset({LEVEL_SUSPICIOUS, LEVEL_RISKY})
BONUS_TITLE = "رسید تأییدشده"
MANUAL_TITLE = "تغییر دستی"
VOID_NOTE = "پرداخت ابطال شد"
REPLACED_NOTE = "با تصمیم تازه جایگزین شد"

NOT_FOUND = "مشتری پیدا نشد"
EVENT_GONE = "این مورد پیدا نشد یا قبلاً برگردانده شده است"
PAYMENT_NOT_FOUND = "پرداخت پیدا نشد"
NOT_JUDGED = "فقط برای رسید تأییدشده، ردشده یا ابطال‌شده می‌شود رسید جعلی ثبت کرد"
ALREADY_FAKE = "این رسید قبلاً جعلی ثبت شده است"
# A gateway or Stars payment keeps a «channel:reference» here; the file id of a customer's photo has no colon.
_REFERENCE_MARK = ":"
ROW_ID_MAX = 2**31 - 1
# Namespace for ``pg_advisory_xact_lock(namespace, user)``; any constant unique to this module.
_LOCK_NAMESPACE = 7_301_184
_JUDGED_STATUSES = frozenset(
    {PaymentStatus.APPROVED.value, PaymentStatus.REJECTED.value, PaymentStatus.VOIDED.value}
)


class TrustError(ValueError):
    """A trust change that breaks a rule or names something missing; safe to show to staff."""


@dataclass(frozen=True, slots=True)
class Trust:
    """A customer's standing in one shop now."""

    score: int = START_SCORE
    level: str = LEVEL_NORMAL
    rejections: int = 0
    fakes: int = 0
    # Those of the last ``FAKE_WINDOW``; ``FAKES_FOR_RISKY`` of them make the customer «پرریسک».
    recent_fakes: int = 0

    @property
    def label(self) -> str:
        return LEVEL_LABELS[self.level]

    @property
    def is_low(self) -> bool:
        return self.level in LOW_LEVELS


@dataclass(frozen=True, slots=True)
class TrustRow:
    user: BotUser
    trust: Trust
    last_event_at: datetime


def _in_shop(shop_id: int | None) -> ColumnElement[bool]:
    column = CustomerTrustEvent.shop_id
    return column.is_(None) if shop_id is None else column == int(shop_id)


def _counts(now: datetime) -> ColumnElement[bool]:
    return and_(
        CustomerTrustEvent.reversed_at.is_(None),
        or_(CustomerTrustEvent.expires_at.is_(None), CustomerTrustEvent.expires_at > now),
    )


def _standing(shop_id: int | None, now: datetime) -> Select:
    """One row per customer with events in the shop: score, level, and what is behind them."""
    event = CustomerTrustEvent
    counting = _counts(now)
    points = func.coalesce(func.sum(event.delta).filter(counting), 0)
    fakes = func.count().filter(and_(counting, event.kind == KIND_FAKE))
    recent_fakes = func.count().filter(
        and_(counting, event.kind == KIND_FAKE, event.created_at >= now - FAKE_WINDOW)
    )
    score = func.greatest(0, func.least(100, START_SCORE + points))
    level = case(
        (or_(recent_fakes >= FAKES_FOR_RISKY, score < SUSPICIOUS_FROM), LEVEL_RISKY),
        # A known fake keeps the customer low whatever the good receipts add up to.
        (or_(fakes > 0, score < NORMAL_FROM), LEVEL_SUSPICIOUS),
        (score < TRUSTED_FROM, LEVEL_NORMAL),
        else_=LEVEL_TRUSTED,
    )
    return (
        select(
            event.user_id.label("user_id"),
            score.label("score"),
            level.label("level"),
            func.count().filter(and_(counting, event.kind == KIND_REJECT)).label("rejections"),
            fakes.label("fakes"),
            recent_fakes.label("recent_fakes"),
            func.max(event.created_at).label("last_event_at"),
        )
        .where(_in_shop(shop_id))
        .group_by(event.user_id)
    )


def _trust_from(row: Row) -> Trust:
    return Trust(int(row.score), row.level, int(row.rejections), int(row.fakes), int(row.recent_fakes))


async def trust_of_many(
    session: AsyncSession, shop_id: int | None, user_ids: Iterable[int], *, now: datetime | None = None
) -> dict[int, Trust]:
    """The standing of each customer in the shop; one query, and the starting score without events."""
    wanted = {int(user_id) for user_id in user_ids}
    if not wanted:
        return {}
    standing = _standing(shop_id, now or datetime.now(timezone.utc))
    rows = await session.execute(standing.where(CustomerTrustEvent.user_id.in_(wanted)))
    found = {row.user_id: _trust_from(row) for row in rows}
    return {user_id: found.get(user_id, Trust()) for user_id in wanted}


async def trust_of(
    session: AsyncSession, shop_id: int | None, user_id: int, *, now: datetime | None = None
) -> Trust:
    return (await trust_of_many(session, shop_id, [user_id], now=now))[int(user_id)]


async def trust_for_staff(
    session: AsyncSession, staff: dict, shop_id: int | None, user_ids: Iterable[int]
) -> dict[int, Trust]:
    """The standing of customers this person already sees in the shop; empty without the right to see it."""
    if not can_shop(authz_from_staff(staff), VIEW_PERMISSION):
        return {}
    return await trust_of_many(session, shop_id, user_ids)


def score_explainer() -> tuple[str, str]:
    """How the score is made, in two short paragraphs for the staff who edit the rejection reasons."""
    fa = to_fa_digits
    return (
        f"هر مشتری با {fa(START_SCORE)} امتیاز از ۱۰۰ شروع می‌کند. هر رد رسید به اندازهٔ «کسر امتیاز» دلیلش کم می‌کند و بعد از "
        f"«مدت اثر» همان دلیل برمی‌گردد. هر رسید تأییدشده {fa(BONUS_POINTS)} امتیاز اضافه می‌کند، حداکثر "
        f"{fa(BONUS_WINDOW_CAP)} امتیاز در {fa(BONUS_WINDOW.days)} روز.",
        f"{fa(TRUSTED_FROM)} به بالا «{LEVEL_LABELS[LEVEL_TRUSTED]}»، {fa(NORMAL_FROM)} به بالا «{LEVEL_LABELS[LEVEL_NORMAL]}»، "
        f"{fa(SUSPICIOUS_FROM)} به بالا «{LEVEL_LABELS[LEVEL_SUSPICIOUS]}» و کمتر از آن «{LEVEL_LABELS[LEVEL_RISKY]}» است. "
        f"{fa(FAKES_FOR_RISKY)} رسید جعلی در {fa(FAKE_WINDOW.days)} روز هم مشتری را «{LEVEL_LABELS[LEVEL_RISKY]}» می‌کند. "
        "مشتری امتیازش را نمی‌بیند.",
    )


def trust_note(trust: Trust) -> str:
    """The reviewer's line under a receipt; fixed text and numbers only."""
    parts = [f"{LEVEL_ICONS[trust.level]} اعتماد مشتری: {to_fa_digits(trust.score)} از ۱۰۰ ({trust.label})"]
    if trust.fakes:
        parts.append(f"{to_fa_digits(trust.fakes)} رسید جعلی")
    if trust.rejections:
        parts.append(f"{to_fa_digits(trust.rejections)} رسید ردشده")
    return "، ".join(parts)


def _is_row_id(value: int) -> bool:
    """Whether an id from the address can name a row; a larger one would fail in the database."""
    return 1 <= int(value) <= ROW_ID_MAX


def _has_photo(payment: Payment) -> bool:
    receipt = (payment.receipt_file_id or "").strip()
    return bool(receipt) and _REFERENCE_MARK not in receipt


async def _add_event(session: AsyncSession, payment: Payment, shop_id: int | None, **values: object) -> bool:
    """Add the payment's event once; False when one of its kind already counts."""
    added = await session.scalar(
        insert(CustomerTrustEvent)
        .values(user_id=int(payment.user_id), shop_id=shop_id, payment_id=int(payment.id), **values)
        .on_conflict_do_nothing(
            index_elements=["payment_id", "kind"],
            index_where=text("payment_id IS NOT NULL AND reversed_at IS NULL"),
        )
        .returning(CustomerTrustEvent.id)
    )
    return added is not None


async def lock_trust(session: AsyncSession, user_id: int) -> None:
    """Hold this customer's trust until the caller commits, so the next decision sees this one."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :user)"), {"namespace": _LOCK_NAMESPACE, "user": int(user_id)}
    )


async def _undo_payment_events(
    session: AsyncSession, payment_id: int, kinds: tuple[str, ...], *, actor: str, note: str
) -> None:
    await session.execute(
        update(CustomerTrustEvent)
        .where(
            CustomerTrustEvent.payment_id == int(payment_id),
            CustomerTrustEvent.kind.in_(kinds),
            CustomerTrustEvent.reversed_at.is_(None),
        )
        .values(reversed_at=datetime.now(timezone.utc), reversed_by=actor[:ACTOR_MAX], reversal_note=note[:NOTE_MAX])
        .execution_options(synchronize_session=False)
    )


async def _add_judgement(
    session: AsyncSession, payment: Payment, shop_id: int | None, reason: RejectReason, *, actor: str, note: str | None
) -> bool:
    """Record what ``reason`` says about the customer; the penalty and its duration are fixed now."""
    now = datetime.now(timezone.utc)
    return await _add_event(
        session, payment, shop_id,
        kind=KIND_FAKE if reason.code == CODE_FAKE else KIND_REJECT,
        delta=-reason.penalty, reason_code=reason.code, title=reason.title, actor=actor[:ACTOR_MAX], note=note,
        expires_at=now + timedelta(days=reason.duration_days) if reason.duration_days else None,
    )


async def record_rejection(
    session: AsyncSession, payment: Payment, order: Order | None, reason: RejectReason, actor: StaffActor | None
) -> None:
    """A person rejected this receipt for ``reason``; the caller commits it with the rejection."""
    if actor is None or reason.code in NEUTRAL_CODES or not _has_photo(payment):
        return
    # A receipt approved earlier and put back (its delivery failed) must not keep its bonus.
    await _undo_payment_events(session, int(payment.id), (KIND_BONUS,), actor=actor.label, note=REPLACED_NOTE)
    await _add_judgement(session, payment, payment_shop_id(payment, order), reason, actor=actor.label, note=None)


async def record_approval(
    session: AsyncSession, payment: Payment, order: Order | None, actor: StaffActor | None
) -> None:
    """A person approved this receipt; the caller commits it with the approval."""
    if actor is None or not _has_photo(payment) or actor.user_id == int(payment.user_id):
        return
    shop_id = payment_shop_id(payment, order)
    user_id = int(payment.user_id)
    # Two receipts approved at the same moment must not both see room under the cap.
    await lock_trust(session, user_id)
    now = datetime.now(timezone.utc)
    earned = await session.scalar(
        select(func.coalesce(func.sum(CustomerTrustEvent.delta), 0)).where(
            CustomerTrustEvent.user_id == user_id, _in_shop(shop_id),
            CustomerTrustEvent.kind == KIND_BONUS, CustomerTrustEvent.reversed_at.is_(None),
            CustomerTrustEvent.created_at >= now - BONUS_WINDOW,
        )
    )
    if int(earned or 0) + BONUS_POINTS > BONUS_WINDOW_CAP:
        return
    await _add_event(
        session, payment, shop_id, kind=KIND_BONUS, delta=BONUS_POINTS, title=BONUS_TITLE,
        actor=actor.label[:ACTOR_MAX], expires_at=now + BONUS_LASTS,
    )


async def _fake_reason(session: AsyncSession, shop_id: int | None) -> RejectReason:
    return await get_reason(session, shop_id, f"{SYSTEM_PREFIX}.{CODE_FAKE}", include_disabled=True)


async def record_void(
    session: AsyncSession, payment: Payment, *, shop_id: int | None, actor: str, note: str, is_fake: bool
) -> None:
    """An approved payment was voided: its bonus goes, and a fake receipt is recorded when staff say so."""
    await _undo_payment_events(session, int(payment.id), (KIND_BONUS,), actor=actor, note=VOID_NOTE)
    if is_fake and _has_photo(payment):
        reason = await _fake_reason(session, shop_id)
        await _add_judgement(session, payment, shop_id, reason, actor=actor, note=note[:NOTE_MAX])


async def flag_fake(
    session: AsyncSession, shop_id: int | None, payment_id: int, actor: StaffActor, *, note: str | None = None
) -> int:
    """Record a receipt found to be fake after it was decided; returns the customer's id. The caller commits.

    For an approved payment that can no longer be voided, or one rejected for a milder reason. Money and
    services do not change.
    """
    payment = await session.get(Payment, int(payment_id)) if _is_row_id(payment_id) else None
    order = await session.get(Order, int(payment.order_id)) if payment and payment.order_id else None
    if payment is None or payment_shop_id(payment, order) != shop_id:
        raise TrustError(PAYMENT_NOT_FOUND)
    if payment.status not in _JUDGED_STATUSES or not _has_photo(payment):
        raise TrustError(NOT_JUDGED)
    reason = await _fake_reason(session, shop_id)
    if not await _add_judgement(session, payment, shop_id, reason, actor=actor.label, note=note):
        raise TrustError(ALREADY_FAKE)
    await _undo_payment_events(
        session, int(payment.id), (KIND_BONUS, KIND_REJECT), actor=actor.label, note=REPLACED_NOTE
    )
    add_staff_action(
        session, actor, action="trust_fake", target_type="payment", target_id=int(payment.id),
        amount=int(payment.amount or 0), reason=note,
    )
    return int(payment.user_id)


async def reverse_event(
    session: AsyncSession, shop_id: int | None, user_id: int, event_id: int, *, note: str, actor: StaffActor
) -> None:
    """Undo one event of the shop's customer, once; the caller commits."""
    if not (_is_row_id(user_id) and _is_row_id(event_id)):
        raise TrustError(EVENT_GONE)
    undone = await session.execute(
        update(CustomerTrustEvent)
        .where(
            CustomerTrustEvent.id == int(event_id), CustomerTrustEvent.user_id == int(user_id), _in_shop(shop_id),
            CustomerTrustEvent.reversed_at.is_(None),
        )
        .values(reversed_at=datetime.now(timezone.utc), reversed_by=actor.label[:ACTOR_MAX], reversal_note=note)
        .execution_options(synchronize_session=False)
    )
    if undone.rowcount != 1:
        raise TrustError(EVENT_GONE)
    add_staff_action(
        session, actor, action="trust_reverse", target_type="customer", target_id=int(user_id), reason=note
    )


async def viewable_customer(session: AsyncSession, shop_id: int | None, user_id: int) -> BotUser:
    """A customer whose standing staff of ``shop_id`` may read; anyone else reads as missing."""
    user = await session.get(BotUser, int(user_id)) if _is_row_id(user_id) else None
    if user is None or not (shop_id is None or await is_shop_customer(session, user, shop_id)):
        raise TrustError(NOT_FOUND)
    return user


async def trust_customer(session: AsyncSession, shop_id: int | None, user_id: int) -> BotUser:
    """The customer whose score staff of ``shop_id`` may change; never the shop itself or its staff."""
    if not _is_row_id(user_id):
        raise TrustError(NOT_FOUND)
    if shop_id is not None:
        try:
            return await adjustable_customer(session, shop_id, user_id)
        except ManualAdjustError as exc:
            raise TrustError(str(exc)) from exc
    return await viewable_customer(session, None, user_id)


async def adjust(
    session: AsyncSession, shop_id: int | None, user_id: int, delta: int, *, note: str, request_key: str,
    actor: StaffActor,
) -> None:
    """Change the score by hand, once per ``request_key``; the caller commits."""
    # type(), not isinstance(): a bool is an int.
    if type(delta) is not int or not 1 <= abs(delta) <= ADJUST_MAX:
        raise TrustError(to_fa_digits(f"تغییر باید بین ۱ و {ADJUST_MAX} امتیاز باشد"))
    customer = await trust_customer(session, shop_id, user_id)
    added = await session.scalar(
        insert(CustomerTrustEvent)
        .values(
            user_id=int(customer.id), shop_id=shop_id, kind=KIND_MANUAL, delta=delta, title=MANUAL_TITLE,
            actor=actor.label[:ACTOR_MAX], note=note, request_key=request_key,
        )
        .on_conflict_do_nothing(index_elements=["request_key"], index_where=text("request_key IS NOT NULL"))
        .returning(CustomerTrustEvent.id)
    )
    if added is not None:
        add_staff_action(
            session, actor, action="trust_adjust", target_type="customer", target_id=int(customer.id),
            amount=delta, reason=note,
        )


async def list_customers(
    session: AsyncSession, shop_id: int | None, *, level: str = "", query: str = "", page: int = 1,
    page_size: int = PAGE_SIZE,
) -> tuple[list[TrustRow], int]:
    """Customers with events in the shop, least trusted first: one page and the total."""
    standing = _standing(shop_id, datetime.now(timezone.utc)).subquery()
    chosen = select(BotUser, standing).join(standing, standing.c.user_id == BotUser.id)
    if level in LEVEL_LABELS:
        chosen = chosen.where(standing.c.level == level)
    if query:
        pattern = ilike_pattern(query)
        chosen = chosen.where(or_(
            BotUser.full_name.ilike(pattern, escape="\\"), BotUser.username.ilike(pattern, escape="\\"),
            cast(BotUser.telegram_id, String).ilike(pattern, escape="\\"),
        ))
    total = await session.scalar(select(func.count()).select_from(chosen.with_only_columns(BotUser.id).subquery()))
    rows = await session.execute(
        chosen.order_by(standing.c.score, standing.c.user_id.desc())
        .limit(page_size).offset((max(1, page) - 1) * page_size)
    )
    found = [
        TrustRow(row.BotUser, _trust_from(row), row.last_event_at)
        for row in rows
    ]
    return found, int(total or 0)


async def level_counts(session: AsyncSession, shop_id: int | None) -> dict[str, int]:
    standing = _standing(shop_id, datetime.now(timezone.utc)).subquery()
    rows = await session.execute(select(standing.c.level, func.count()).group_by(standing.c.level))
    return dict.fromkeys(LEVEL_LABELS, 0) | {level: int(count) for level, count in rows}


async def reason_report(session: AsyncSession, shop_id: int | None) -> list[tuple[str, int]]:
    """Why receipts were rejected in the last ``REPORT_DAYS`` days, most frequent first."""
    count = func.count()
    rows = await session.execute(
        select(func.max(CustomerTrustEvent.title), count)
        .where(
            _in_shop(shop_id), CustomerTrustEvent.kind.in_((KIND_REJECT, KIND_FAKE)),
            CustomerTrustEvent.reversed_at.is_(None),
            CustomerTrustEvent.created_at >= datetime.now(timezone.utc) - timedelta(days=REPORT_DAYS),
        )
        .group_by(CustomerTrustEvent.reason_code).order_by(count.desc()).limit(REPORT_LIMIT)
    )
    return [(title, int(number)) for title, number in rows]


async def history(session: AsyncSession, shop_id: int | None, user_id: int) -> list[CustomerTrustEvent]:
    """The customer's latest events in the shop, undone ones included."""
    rows = await session.scalars(
        select(CustomerTrustEvent).where(CustomerTrustEvent.user_id == int(user_id), _in_shop(shop_id))
        .order_by(CustomerTrustEvent.id.desc()).limit(HISTORY_LIMIT)
    )
    return list(rows)


async def fakes_elsewhere(session: AsyncSession, user_id: int) -> int:
    """Fake receipts of this customer in shops other than the platform's own; for the platform owner only."""
    return int(await session.scalar(
        select(func.count()).where(
            CustomerTrustEvent.user_id == int(user_id), CustomerTrustEvent.shop_id.is_not(None),
            CustomerTrustEvent.kind == KIND_FAKE, _counts(datetime.now(timezone.utc)),
        )
    ) or 0)


async def flagged_payment_ids(session: AsyncSession, payment_ids: Iterable[int]) -> set[int]:
    """Which of these payments already carry a counted fake record."""
    wanted = [int(payment_id) for payment_id in payment_ids]
    if not wanted:
        return set()
    rows = await session.scalars(
        select(CustomerTrustEvent.payment_id).where(
            CustomerTrustEvent.payment_id.in_(wanted), CustomerTrustEvent.kind == KIND_FAKE,
            CustomerTrustEvent.reversed_at.is_(None),
        )
    )
    return {int(payment_id) for payment_id in rows if payment_id is not None}
