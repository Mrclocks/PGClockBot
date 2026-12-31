"""Duplicate card-receipt detection: Telegram file id, image sha256 and a visual signature."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from typing import Any

from PIL import Image
from sqlalchemy import ColumnElement, and_, exists, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DepositRecord, Order, Payment, PaymentReceiptFingerprint, PaymentStatus
from app.services.shop_scope import payment_shop_clause
from app.services.deposit_matching import STATUS_RELEASED, ReceiptMarks
from app.services.receipt_signature import signature_of
from app.services.users import get_setting

log = logging.getLogger(__name__)

MAX_RECEIPT_BYTES = 8 * 1024 * 1024  # 8 MiB
DUPLICATE_LIMIT = 50
UPLOAD_FORMATS = ("JPEG", "PNG", "WEBP")
OTHER_SHOP_WARNING = "⚠️ همین تصویر رسید در فروشگاه دیگری هم فرستاده شده است."


def normalize_dup_policy(raw: str | None) -> str:
    val = (raw or "warn").strip().lower()
    return "block" if val == "block" else "warn"


async def get_receipt_dup_policy(
    session: AsyncSession, *, reseller_id: int | None = None
) -> str:
    raw = await get_setting(session, "receipt_dup_policy", "warn", reseller_id=reseller_id)
    return normalize_dup_policy(raw)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _same_file(file_unique_id: str | None, sha256: str | None) -> ColumnElement[bool] | None:
    """The clause for the same photo, or None when nothing can be compared."""
    fid = (file_unique_id or "").strip()
    digest = (sha256 or "").strip().lower()
    clauses = [PaymentReceiptFingerprint.file_unique_id == fid] if fid else []
    if digest:
        clauses.append(PaymentReceiptFingerprint.sha256 == digest)
    return or_(*clauses) if clauses else None


async def first_marks_of(session: AsyncSession, payment: Payment) -> ReceiptMarks:
    """The stored marks of the payment's current receipt; empty when none were kept."""
    row = await session.scalar(
        select(PaymentReceiptFingerprint)
        .where(PaymentReceiptFingerprint.payment_id == int(payment.id))
        # A photo held until its text arrived was stored before ``receipt_at``; extra photos come after the first.
        .order_by(PaymentReceiptFingerprint.created_at < payment.receipt_at, PaymentReceiptFingerprint.id)
        .limit(1)
    )
    return ReceiptMarks(row.file_unique_id, row.sha256, row.signature) if row is not None else ReceiptMarks()


async def find_duplicate_receipts(
    session: AsyncSession,
    *,
    file_unique_id: str | None,
    sha256: str | None,
    shop_id: int | None,
    exclude_payment_id: int | None = None,
) -> list[PaymentReceiptFingerprint]:
    """Fingerprints of the same photo on other payments of one shop (None = platform), oldest first."""
    same_file = _same_file(file_unique_id, sha256)
    if same_file is None:
        return []
    query = (
        select(PaymentReceiptFingerprint)
        .join(Payment, Payment.id == PaymentReceiptFingerprint.payment_id)
        .join(Order, Order.id == Payment.order_id, isouter=True)
        .where(same_file, payment_shop_clause(shop_id))
    )
    if exclude_payment_id is not None:
        query = query.where(PaymentReceiptFingerprint.payment_id != int(exclude_payment_id))
    return list(await session.scalars(query.order_by(PaymentReceiptFingerprint.id).limit(DUPLICATE_LIMIT)))


async def used_in_other_shop(
    session: AsyncSession, *, file_unique_id: str | None, sha256: str | None, shop_id: int | None
) -> bool:
    """Whether another shop received this photo; which one is never told."""
    same_file = _same_file(file_unique_id, sha256)
    if same_file is None:
        return False
    found = await session.scalar(
        select(PaymentReceiptFingerprint.id)
        .join(Payment, Payment.id == PaymentReceiptFingerprint.payment_id)
        .join(Order, Order.id == Payment.order_id, isouter=True)
        # A platform payment has no shop, so its comparison with one is unknown, not false.
        .where(same_file, not_(func.coalesce(payment_shop_clause(shop_id), False)))
        .limit(1)
    )
    return found is not None


async def blocks_upload(
    session: AsyncSession, matches: list[PaymentReceiptFingerprint], *, user_id: int
) -> bool:
    """Whether the «رد کردن آپلود» policy refuses the photo.

    A customer whose payment was rejected (wrong plan, closed order) sends the same genuine receipt again for the
    next one. That photo was never used, so it goes to a person instead of being refused. So does a photo whose
    deposit staff gave back.
    """
    payment_ids = {int(match.payment_id) for match in matches}
    given_back = exists(select(DepositRecord.id).where(
        DepositRecord.payment_id == Payment.id, DepositRecord.status == STATUS_RELEASED
    ))
    own_rejected = and_(Payment.user_id == int(user_id), Payment.status == PaymentStatus.REJECTED.value)
    excused = await session.scalars(select(Payment.id).where(Payment.id.in_(payment_ids), or_(own_rejected, given_back)))
    return bool(payment_ids - {int(payment_id) for payment_id in excused})


async def store_receipt_fingerprint(
    session: AsyncSession,
    *,
    payment_id: int,
    file_unique_id: str | None,
    sha256: str | None,
    signature: bytes | None = None,
    commit: bool = False,
) -> PaymentReceiptFingerprint:
    row = PaymentReceiptFingerprint(
        payment_id=int(payment_id),
        file_unique_id=(file_unique_id or "").strip() or None,
        sha256=(sha256 or "").strip().lower() or None,
        signature=signature,
    )
    session.add(row)
    await session.flush()
    if commit:
        await session.commit()
        await session.refresh(row)
    return row


def _marks_of(data: bytes) -> ReceiptMarks:
    return ReceiptMarks(sha256=sha256_bytes(data), signature=signature_of(data))


async def marks_of_image(data: bytes) -> ReceiptMarks:
    """The marks of an image's bytes; the work runs in a thread."""
    return await asyncio.to_thread(_marks_of, data)


def _marks_of_upload(data: bytes) -> ReceiptMarks | None:
    try:
        with Image.open(io.BytesIO(data), formats=UPLOAD_FORMATS) as image:
            image.verify()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    return _marks_of(data)


async def marks_of_upload(data: bytes) -> ReceiptMarks | None:
    """The marks of a file staff uploaded; None when it is not a JPG, PNG or WebP image."""
    return await asyncio.to_thread(_marks_of_upload, data)


async def download_receipt_marks(bot: Any, file_id: str) -> ReceiptMarks:
    marks, _ = await download_receipt_photo(bot, file_id)
    return marks


async def download_receipt_photo(bot: Any, file_id: str) -> tuple[ReceiptMarks, bytes]:
    """The digest and signature of a Telegram photo; empty when it cannot be read. Never logs file contents."""
    known = ReceiptMarks(), b""
    if not file_id or bot is None:
        return known
    try:
        tg_file = await bot.get_file(file_id)
        path = getattr(tg_file, "file_path", None)
        if not path:
            return known
        buf = await bot.download_file(path)
        if buf is None:
            return known
        data = buf.read() if hasattr(buf, "read") else bytes(buf)
        if not data or len(data) > MAX_RECEIPT_BYTES:
            return known
        return await marks_of_image(data), data
    except Exception:
        log.debug("receipt download failed", exc_info=True)
        return known


def format_dup_warning(matches: list[PaymentReceiptFingerprint]) -> str:
    ids = sorted({int(m.payment_id) for m in matches if m.payment_id})
    if not ids:
        return ""
    shown = ", ".join(f"#{i}" for i in ids[:8])
    extra = f" (+{len(ids) - 8})" if len(ids) > 8 else ""
    return (
        f"⚠️ هشدار رسید تکراری: همین تصویر قبلاً برای پرداخت {shown}{extra} ثبت شده."
    )
