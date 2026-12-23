"""Find where a bank deposit was already seen in one shop, and how sure that is.

Kinds of evidence, strongest first:

- ``FILE``: the same photo as a deposit already counted. Certain.
- ``TRANSACTION``: the same tracking number and amount, with no differing date or destination card. Certain.
- ``NUMBER``: the same tracking number with another amount, date or card. Banks reuse short numbers, so a person decides.
- ``WAITING``: the same photo or number on a receipt that waits for review in the bot.
- ``LOOKALIKE``: a photo that looks the same, for the same amount (``receipt_signature``).
- ``AMOUNT``: only the same amount around the same time; a hint shown when staff look a deposit up.

Only the first two ever stop anything. Every query is limited to one shop (``shop_id`` None = the platform).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DepositImage, DepositRecord, Order, Payment, PaymentReceiptFingerprint, PaymentStatus
from app.services.shop_scope import payment_shop_clause
from app.services.numbers import to_fa_digits
from app.services.receipt_signature import looks_same

STATUS_REVIEW, STATUS_USED, STATUS_RELEASED = "review", "used", "released"
SOURCE_BOT, SOURCE_MANUAL = "bot", "manual"
DELIVERING = "delivering"

FILE, TRANSACTION, NUMBER, WAITING, LOOKALIKE, AMOUNT = "file", "transaction", "number", "waiting", "lookalike", "amount"
_ORDER = (FILE, TRANSACTION, NUMBER, WAITING, LOOKALIKE, AMOUNT)
CERTAIN = frozenset({FILE, TRANSACTION})
KIND_LABELS = {
    FILE: "همین تصویر رسید",
    TRANSACTION: "همین شمارهٔ پیگیری و مبلغ",
    NUMBER: "شمارهٔ پیگیری یکسان با مبلغ، تاریخ یا کارت متفاوت",
    WAITING: "همین رسید در صف بررسی ربات",
    LOOKALIKE: "تصویر بسیار شبیه با همین مبلغ",
    AMOUNT: "فقط مبلغ یکسان در زمان نزدیک",
}

MATCH_LIMIT = 8
LOOKALIKE_WINDOW = timedelta(days=45)
# Photos compared for one receipt; the newest ones of the same amount.
LOOKALIKE_CANDIDATES = 300
# The largest row id its column holds; a longer number in an address is nobody's row.
ROW_ID_MAX = 2**31 - 1
AMOUNT_WINDOW = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class ReceiptMarks:
    """What identifies one receipt photo without keeping the photo."""

    file_unique_id: str | None = None
    sha256: str | None = None
    signature: bytes | None = None


@dataclass(frozen=True, slots=True)
class DepositEvidence:
    """What is known about one deposit."""

    amount: int | None = None
    tracking_number: str | None = None
    card_last4: str | None = None
    paid_on: date | None = None
    photos: tuple[ReceiptMarks, ...] = ()


@dataclass(frozen=True, slots=True)
class DepositMatch:
    """A deposit seen before: a counted one (``record``) or a receipt waiting in the bot (``payment_id``)."""

    kind: str
    record: DepositRecord | None = None
    payment_id: int | None = None

    @property
    def is_certain(self) -> bool:
        return self.kind in CERTAIN

    @property
    def label(self) -> str:
        return KIND_LABELS[self.kind]

    @property
    def where(self) -> str:
        """Which earlier use this is, in a few words for staff."""
        if self.record is None:
            return f"پرداخت #{to_fa_digits(self.payment_id)}"
        if self.record.source == SOURCE_MANUAL:
            return f"ثبت دستی #{to_fa_digits(self.record.id)}"
        return f"پرداخت #{to_fa_digits(self.record.payment_ref)}"


def in_shop(shop_id: int | None) -> ColumnElement[bool]:
    return DepositRecord.shop_id.is_(None) if shop_id is None else DepositRecord.shop_id == int(shop_id)


def _same_photo(model: type[DepositImage] | type[PaymentReceiptFingerprint], photos: tuple[ReceiptMarks, ...]):
    """The clause for the same file, or None when no photo can be compared."""
    files = [photo.file_unique_id for photo in photos if photo.file_unique_id]
    digests = [photo.sha256 for photo in photos if photo.sha256]
    clauses = [model.file_unique_id.in_(files)] if files else []
    if digests:
        clauses.append(model.sha256.in_(digests))
    return or_(*clauses) if clauses else None


def _not_payment(payment_id: int | None) -> ColumnElement[bool]:
    if payment_id is None:
        return DepositRecord.id.is_not(None)
    return or_(DepositRecord.payment_id.is_(None), DepositRecord.payment_id != int(payment_id))


def _is_same_transaction(record: DepositRecord, evidence: DepositEvidence) -> bool:
    """Same number and amount, and neither the date nor the card says it is another transaction."""
    if evidence.amount is None or int(record.amount) != int(evidence.amount):
        return False
    return all(
        ours is None or theirs is None or ours == theirs
        for ours, theirs in ((evidence.paid_on, record.paid_on), (evidence.card_last4, record.card_last4))
    )


async def counted_matches(
    session: AsyncSession, shop_id: int | None, evidence: DepositEvidence, *, payment_id: int | None = None
) -> list[DepositMatch]:
    """Counted deposits with the same photo or number; ``payment_id`` is the payment being judged itself."""
    base = select(DepositRecord).where(in_shop(shop_id), DepositRecord.status == STATUS_USED, _not_payment(payment_id))
    base = base.order_by(DepositRecord.id).limit(MATCH_LIMIT)
    found: list[DepositMatch] = []
    same_photo = _same_photo(DepositImage, evidence.photos)
    if same_photo is not None:
        rows = await session.scalars(base.where(DepositRecord.id.in_(select(DepositImage.record_id).where(same_photo))))
        found += [DepositMatch(FILE, row) for row in rows]
    if evidence.tracking_number:
        rows = await session.scalars(base.where(DepositRecord.tracking_number == evidence.tracking_number))
        found += [DepositMatch(TRANSACTION if _is_same_transaction(row, evidence) else NUMBER, row) for row in rows]
    return found


async def _waiting_matches(
    session: AsyncSession, shop_id: int | None, evidence: DepositEvidence, payment_id: int | None
) -> list[DepositMatch]:
    """Receipts still waiting in the bot with the same photo, or with this number already read off them."""
    clauses = []
    same_photo = _same_photo(PaymentReceiptFingerprint, evidence.photos)
    if same_photo is not None:
        clauses.append(Payment.id.in_(select(PaymentReceiptFingerprint.payment_id).where(same_photo)))
    if evidence.tracking_number:
        noted = select(DepositRecord.payment_id).where(
            in_shop(shop_id), DepositRecord.status == STATUS_REVIEW, DepositRecord.payment_id.is_not(None),
            DepositRecord.tracking_number == evidence.tracking_number,
        )
        clauses.append(Payment.id.in_(noted))
    if not clauses:
        return []
    query = (
        select(Payment.id).join(Order, Order.id == Payment.order_id, isouter=True)
        .where(payment_shop_clause(shop_id), Payment.status == PaymentStatus.PENDING.value, or_(*clauses))
        .order_by(Payment.id).limit(MATCH_LIMIT)
    )
    if payment_id is not None:
        query = query.where(Payment.id != int(payment_id))
    return [DepositMatch(WAITING, payment_id=int(found)) for found in await session.scalars(query)]


def _first_lookalikes(candidates: list[tuple[int, bytes]], signatures: list[bytes]) -> list[int]:
    found: list[int] = []
    for record_id, theirs in candidates:
        if record_id not in found and any(looks_same(ours, theirs) for ours in signatures):
            found.append(record_id)
    return found[:MATCH_LIMIT]


async def _lookalike_matches(
    session: AsyncSession, shop_id: int | None, evidence: DepositEvidence, payment_id: int | None
) -> list[DepositMatch]:
    signatures = [photo.signature for photo in evidence.photos if photo.signature]
    if not signatures or evidence.amount is None:
        return []
    rows = await session.execute(
        select(DepositImage.record_id, DepositImage.signature)
        .join(DepositRecord, DepositRecord.id == DepositImage.record_id)
        .where(
            in_shop(shop_id), DepositRecord.status == STATUS_USED, _not_payment(payment_id),
            DepositRecord.amount == int(evidence.amount), DepositImage.signature.is_not(None),
            DepositRecord.created_at >= datetime.now(timezone.utc) - LOOKALIKE_WINDOW,
        )
        .order_by(DepositRecord.id.desc()).limit(LOOKALIKE_CANDIDATES)
    )
    ids = await asyncio.to_thread(_first_lookalikes, [(int(i), bytes(s)) for i, s in rows], signatures)
    if not ids:
        return []
    records = await session.scalars(select(DepositRecord).where(DepositRecord.id.in_(ids)).order_by(DepositRecord.id))
    return [DepositMatch(LOOKALIKE, record) for record in records]


async def _amount_matches(session: AsyncSession, shop_id: int | None, evidence: DepositEvidence) -> list[DepositMatch]:
    if evidence.amount is None:
        return []
    now = datetime.now(timezone.utc)
    near = DepositRecord.created_at >= now - AMOUNT_WINDOW
    if evidence.paid_on is not None:
        near = DepositRecord.paid_on.between(evidence.paid_on - AMOUNT_WINDOW, evidence.paid_on + AMOUNT_WINDOW)
    rows = await session.scalars(
        select(DepositRecord)
        .where(in_shop(shop_id), DepositRecord.status == STATUS_USED, DepositRecord.amount == int(evidence.amount), near)
        .order_by(DepositRecord.id.desc()).limit(MATCH_LIMIT)
    )
    return [DepositMatch(AMOUNT, record) for record in rows]


def _strongest_first(matches: list[DepositMatch]) -> list[DepositMatch]:
    """One row per earlier use, with its strongest evidence."""
    best: dict[tuple[str, int], DepositMatch] = {}
    for match in sorted(matches, key=lambda item: _ORDER.index(item.kind)):
        key = ("r", int(match.record.id)) if match.record is not None else ("p", int(match.payment_id or 0))
        best.setdefault(key, match)
    return list(best.values())[:MATCH_LIMIT]


async def find_matches(
    session: AsyncSession, shop_id: int | None, evidence: DepositEvidence, *,
    payment_id: int | None = None, similar: bool = True, hints: bool = False,
) -> list[DepositMatch]:
    """Every earlier use of this deposit, strongest evidence first; ``hints`` adds equal amounts."""
    found = await counted_matches(session, shop_id, evidence, payment_id=payment_id)
    found += await _waiting_matches(session, shop_id, evidence, payment_id)
    if similar:
        found += await _lookalike_matches(session, shop_id, evidence, payment_id)
    if hints:
        found += await _amount_matches(session, shop_id, evidence)
    return _strongest_first(found)


async def photos_of_payment(session: AsyncSession, payment_id: int) -> tuple[ReceiptMarks, ...]:
    rows = await session.scalars(
        select(PaymentReceiptFingerprint).where(PaymentReceiptFingerprint.payment_id == int(payment_id))
        .order_by(PaymentReceiptFingerprint.id).limit(MATCH_LIMIT)
    )
    return tuple(ReceiptMarks(row.file_unique_id, row.sha256, row.signature) for row in rows)
