from __future__ import annotations

"""Receipt submission: manual admin approve or optional auto-approve."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, Payment, PaymentReceiptFingerprint, PaymentStatus, Plan
from app.services.delivery import send_delivery_to_user
from app.services.customer_trust import trust_note, trust_of
from app.services.db_safe import rollback_quiet
from app.services.deposit_matching import DepositEvidence, DepositMatch, ReceiptMarks, counted_matches
from app.services.deposit_review import matches_note, matches_of_receipt, needs_person
from app.services.formatting import format_message
from app.services.notifications import (
    notify_approved_delivery_stuck,
    notify_auto_approve,
    notify_new_order,
    notify_new_subscription,
    notify_pending_approval,
    notify_verifier_rejected,
    notify_wallet_topup_ok,
)
from app.services.delivery_recovery_policy import PENDING_STAFF_NOTE, is_delivered, pending_buyer_note
from app.services.orders import DeliveryAttempt, approve_payment, attach_receipt, reject_payment
from app.services.receipt_reject_reasons import STAFF_CLEANUP
from app.services.receipt_rejection import tell_payer_rejected
from app.services.receipt_verifier import Evidence, claim_handoff, verify_photo
from app.services.pasarguard import failure_text
from app.services.payment_limits import PENDING_REVIEW_LIMIT, PaymentLimitError, assert_review_room
from app.services.payment_receipts import (
    EXTRA_ADDED,
    EXTRA_LIMIT,
    accepts_extra_receipt,
    add_extra_receipt,
    forget_held_photo,
    forward_extra_receipts,
)
from app.services.receipt_texts import (
    TEXT_RECEIPT,
    is_text_receipt,
    mark_shown_on_card,
    staff_text_note,
)
from app.services.receipt_risk import (
    ENABLED_KEY as RISK_ENABLED_KEY,
    HOLD_KEY as RISK_HOLD_KEY,
    LEVEL_REVIEW,
    REASON_UNASSESSED,
    ReceiptRisk,
    assess_receipt,
    risk_note,
)
from app.services.receipt_fingerprints import (
    OTHER_SHOP_WARNING,
    blocks_upload,
    download_receipt_marks,
    download_receipt_photo,
    find_duplicate_receipts,
    first_marks_of,
    format_dup_warning,
    get_receipt_dup_policy,
    store_receipt_fingerprint,
    used_in_other_shop,
)
from app.services.approval_rule import (
    is_delayed_purchase,
    limits_from_settings,
    meets_approval_limits,
    rule_from_settings,
)
from app.services.trust_limits import LOW_TRUST_REVIEW_LIMIT, holds_receipt
from app.services.undelivered_orders import record_undelivered
from app.services.users import get_all_settings, get_setting, on
import logging

logger = logging.getLogger(__name__)

MANUAL_REVIEW_NOTE = "بررسی دستی رسید لازم است."
VERIFIER_REJECT_NOTE = "رد توسط سرویس بررسی رسید"


@dataclass(frozen=True, slots=True)
class PhotoCheck:
    """Where the photo of an arriving receipt was seen before."""

    duplicates: list[PaymentReceiptFingerprint]
    counted: list[DepositMatch]
    in_other_shop: bool

    def note(self, matches: list[DepositMatch] | None = None) -> str | None:
        """The reviewer's warning; ``matches`` are all earlier uses of the deposit when they are known."""
        seen = self.counted if matches is None else matches
        shown = {match.record.payment_ref for match in seen if match.record is not None} | {m.payment_id for m in seen}
        others = [row for row in self.duplicates if row.payment_id not in shown]
        lines = [matches_note(seen), format_dup_warning(others), OTHER_SHOP_WARNING if self.in_other_shop else None]
        return "\n\n".join(line for line in lines if line) or None


async def _check_photo(
    session: AsyncSession, payment: Payment, marks: ReceiptMarks, *, shop_id: int | None
) -> PhotoCheck:
    file = {"file_unique_id": marks.file_unique_id, "sha256": marks.sha256, "shop_id": shop_id}
    return PhotoCheck(
        duplicates=await find_duplicate_receipts(session, exclude_payment_id=int(payment.id), **file),
        counted=await counted_matches(session, shop_id, DepositEvidence(photos=(marks,)), payment_id=int(payment.id)),
        in_other_shop=await used_in_other_shop(session, **file),
    )


async def _duplicate_refusal(
    session: AsyncSession, payment: Payment, photo: PhotoCheck, *, shop_id: int | None
) -> str | None:
    """The customer's answer when the shop refuses used photos at upload; None lets the photo through."""
    if not photo.duplicates and not photo.counted:
        return None
    if await get_receipt_dup_policy(session, reseller_id=shop_id) != "block":
        return None
    if not photo.counted and not await blocks_upload(session, photo.duplicates, user_id=int(payment.user_id)):
        return None
    return format_message(
        "⛔ رسید تکراری",
        "این تصویر قبلاً برای پرداخت دیگری ثبت شده و طبق تنظیمات فروشگاه رد شد.\n"
        "اگر اشتباه است با پشتیبانی تماس بگیرید.",
    )


async def shop_of_receipt(session: AsyncSession, payment: Payment) -> int | None:
    """The shop whose rules judge this payment's receipt (None = the platform)."""
    if payment.is_wallet_topup:
        return int(payment.wallet_shop_id) if payment.wallet_shop_id else None
    return await _order_shop(session, payment)


async def submit_receipt(
    session: AsyncSession,
    payment: Payment,
    *,
    bot: Bot,
    file_id: str,
    file_unique_id: str | None = None,
    user_tg_id: int | None = None,
    first_only: bool = False,
) -> str | None:
    """Attach receipt, record fingerprints, then process (auto-approve or notify).

    ``first_only`` is passed to ``attach_receipt``: the payment must not have a receipt yet.

    Duplicate policy (``receipt_dup_policy``):
    - ``warn`` (default): still accept; warn reviewers with earlier payment ids
    - ``block``: reject the upload when the photo was used, or waits, for another payment of this shop
    """
    shop_rid = await shop_of_receipt(session, payment)
    if payment.verifier_destination is None:
        marks, image = await download_receipt_marks(bot, file_id), b""
    else:
        marks, image = await download_receipt_photo(bot, file_id)
    marks = replace(marks, file_unique_id=(file_unique_id or "").strip() or None)
    photo = await _check_photo(session, payment, marks, shop_id=shop_rid)
    refusal = await _duplicate_refusal(session, payment, photo, shop_id=shop_rid)
    if refusal:
        return refusal

    refusal = await _review_room_refusal(session, payment, shop_id=shop_rid)
    if refusal:
        return refusal
    try:
        await attach_receipt(session, payment, file_id, first_only=True)
    except ValueError:
        # Not the first photo. ``first_only`` callers (Mini App, web upload) take one receipt only.
        if first_only:
            raise
        await session.refresh(payment)
        if accepts_extra_receipt(payment, now=datetime.now(timezone.utc)):
            # A later photo of the same purchase joins its review instead of opening a second one.
            return await _add_extra(session, payment, bot=bot, file_id=file_id, marks=marks, note=photo.note())
        # A day later it is a new receipt for the payment, reviewed again as before.
        await attach_receipt(session, payment, file_id)
    payment_id = int(payment.id)
    await forget_held_photo(session, payment_id, file_id)
    try:
        await store_receipt_fingerprint(
            session,
            payment_id=payment_id,
            file_unique_id=file_unique_id,
            sha256=marks.sha256,
            signature=marks.signature,
            commit=True,
        )
    except SQLAlchemyError:
        # Best effort: the receipt is already attached and committed. Roll the failed flush back,
        # or the review below would run on a session that refuses every query.
        logger.warning("receipt fingerprint not stored payment=%s", payment_id, exc_info=True)
        await rollback_quiet(session)
        # The rollback expired the payment; reload the committed row before reviewing it.
        await session.refresh(payment)

    return await _open_review(
        session, payment, photo, bot=bot, shop_rid=shop_rid, user_tg_id=user_tg_id, image=image,
    )


async def submit_text_receipt(
    session: AsyncSession, payment: Payment, *, bot: Bot, user_tg_id: int | None
) -> str | None:
    """Open the review of a receipt whose text is already kept with the payment and that has no photo.

    Raises ``ValueError`` when the payment already has a receipt or is decided.
    """
    shop_rid = await shop_of_receipt(session, payment)
    refusal = await _review_room_refusal(session, payment, shop_id=shop_rid)
    if refusal:
        return refusal
    await attach_receipt(session, payment, TEXT_RECEIPT, first_only=True)
    no_photo = PhotoCheck(duplicates=[], counted=[], in_other_shop=False)
    return await _open_review(session, payment, no_photo, bot=bot, shop_rid=shop_rid, user_tg_id=user_tg_id)


async def hold_photo(
    session: AsyncSession, payment: Payment, *, bot: Bot, file_id: str, file_unique_id: str | None
) -> str | None:
    """Keep a photo whose receipt still misses its text; returns a refusal, or None when it is kept."""
    shop_rid = await shop_of_receipt(session, payment)
    marks = replace(await download_receipt_marks(bot, file_id), file_unique_id=(file_unique_id or "").strip() or None)
    photo = await _check_photo(session, payment, marks, shop_id=shop_rid)
    refusal = await _duplicate_refusal(session, payment, photo, shop_id=shop_rid)
    if refusal:
        return refusal
    answer = await _add_extra(session, payment, bot=bot, file_id=file_id, marks=marks, note=photo.note())
    return answer if answer == EXTRA_LIMIT else None


async def _open_review(
    session: AsyncSession, payment: Payment, photo: PhotoCheck, *, bot: Bot, shop_rid: int | None, user_tg_id: int | None,
    image: bytes = b"",
) -> str | None:
    """Judge a receipt that was just attached, then approve it or hand it to staff."""
    payment_id = int(payment.id)
    reviewer_note, risk = await _judge(session, payment, photo, shop_rid=shop_rid)
    evidence = None
    if payment.verifier_destination is not None and image:
        limits = limits_from_settings(await get_all_settings(session, reseller_id=shop_rid))
        evidence = Evidence(shop_rid, image, bool(photo.duplicates or photo.counted or photo.in_other_shop), risk, limits)
    answer = await process_receipt(
        session,
        payment,
        bot=bot,
        user_tg_id=user_tg_id,
        reviewer_note=reviewer_note,
        risk=risk,
        evidence=evidence,
    )
    # Photos of the same payment that arrived while its review cards were being sent.
    await _forward_extras(session, payment_id, bot=bot)
    return answer


async def _judge(
    session: AsyncSession, payment: Payment, photo: PhotoCheck, *, shop_rid: int | None
) -> tuple[str | None, ReceiptRisk | None]:
    """What the reviewer is told about a receipt, and its risk label."""
    matches = await matches_of_receipt(session, payment, shop_rid)
    risk = await _assess_risk(
        session, payment, shop_id=shop_rid, duplicates=len(photo.duplicates) + len(photo.counted)
    )
    text_note = await staff_text_note(session, payment, shop_rid)
    if text_note:
        await mark_shown_on_card(session, int(payment.id))
    notes = [note for note in (
        text_note, photo.note(matches), risk_note(risk) if risk else None, await _trust_line(session, payment, shop_id=shop_rid),
    ) if note]
    return "\n\n".join(notes) or None, risk


async def review_by_staff(session: AsyncSession, payment: Payment, *, bot: Bot, user_tg_id: int | None) -> bool:
    """Send staff the review card of a delegated receipt the verifier never answered; False when it was not needed."""
    shop_rid = await shop_of_receipt(session, payment)
    photo = await _check_photo(session, payment, await first_marks_of(session, payment), shop_id=shop_rid)
    note, _risk = await _judge(session, payment, photo, shop_rid=shop_rid)
    if not await _ask_staff(session, payment, bot=bot, user_tg_id=user_tg_id, note=note):
        return False
    await _forward_extras(session, int(payment.id), bot=bot)
    return True


async def _ask_staff(
    session: AsyncSession, payment: Payment, *, bot: Bot, user_tg_id: int | None, note: str | None
) -> bool:
    """Send the review card, once per receipt when the payment was delegated to the verifier."""
    if payment.verifier_destination is not None:
        if not await claim_handoff(session, int(payment.id)):
            return False
        note = f"{MANUAL_REVIEW_NOTE}\n{note}" if note else MANUAL_REVIEW_NOTE
    await report_new_order(session, payment, bot=bot, user_tg_id=user_tg_id)
    await notify_pending_approval(bot, session, payment, user_tg_id, extra_note=note)
    return True


async def _reject_by_verifier(session: AsyncSession, payment: Payment, *, bot: Bot) -> None:
    """Close the order, then tell the shop's staff and the customer. The verifier's no is never a penalty."""
    await reject_payment(session, payment, reviewer_tg=0, note=VERIFIER_REJECT_NOTE, bot=bot)
    await notify_verifier_rejected(bot, session, payment)
    await tell_payer_rejected(session, payment, STAFF_CLEANUP, platform_bot=bot)


async def _review_room_refusal(session: AsyncSession, payment: Payment, *, shop_id: int | None) -> str | None:
    """Customer text when this receipt would open one review too many; None lets it through.

    A photo joining a review already open is never refused. Commits after a refusal,
    so the customer's row lock taken by the check is not held while the bot replies.
    """
    if accepts_extra_receipt(payment, now=datetime.now(timezone.utc)):
        return None
    try:
        is_low = await holds_receipt(session, shop_id, int(payment.user_id))
        await assert_review_room(
            session, user_id=int(payment.user_id), shop_id=shop_id, payment_id=int(payment.id),
            limit=LOW_TRUST_REVIEW_LIMIT if is_low else PENDING_REVIEW_LIMIT,
        )
    except PaymentLimitError as exc:
        await session.commit()
        return format_message("⏳ رسید ثبت نشد", str(exc))
    return None


async def _add_extra(
    session: AsyncSession, payment: Payment, *, bot: Bot, file_id: str, marks: ReceiptMarks, note: str | None,
) -> str:
    answer = await add_extra_receipt(session, payment, file_id=file_id, file_unique_id=marks.file_unique_id, note=note)
    if answer != EXTRA_ADDED:
        return answer
    payment_id = int(payment.id)
    try:
        # Later payments are checked against this photo too.
        await store_receipt_fingerprint(
            session, payment_id=payment_id, file_unique_id=marks.file_unique_id, sha256=marks.sha256,
            signature=marks.signature, commit=True,
        )
    except SQLAlchemyError:
        logger.warning("extra receipt fingerprint not stored payment=%s", payment_id, exc_info=True)
        await rollback_quiet(session)
    await _forward_extras(session, payment_id, bot=bot)
    return answer


async def _forward_extras(session: AsyncSession, payment_id: int, *, bot: Bot) -> None:
    try:
        await forward_extra_receipts(session, payment_id, bot=bot)
    except SQLAlchemyError:
        # The photos stay on the payment (web panel); the receipt itself is already accepted.
        logger.warning("extra receipt forward failed payment=%s", payment_id, exc_info=True)
        await rollback_quiet(session)


async def _trust_line(session: AsyncSession, payment: Payment, *, shop_id: int | None) -> str | None:
    """The customer's trust in this shop for the reviewer; a receipt never waits for it."""
    try:
        return trust_note(await trust_of(session, shop_id, int(payment.user_id)))
    except SQLAlchemyError:
        logger.warning("customer trust not read payment=%s", payment.id, exc_info=True)
        await rollback_quiet(session)
        await session.refresh(payment)
        return None


async def _assess_risk(
    session: AsyncSession, payment: Payment, *, shop_id: int | None, duplicates: int
) -> ReceiptRisk | None:
    """The receipt's risk label when the shop shows it.

    A failed check is labelled «بررسی دقیق», so a shop that holds risky receipts holds this one
    too instead of approving a receipt nobody could assess.
    """
    if not on(await get_setting(session, RISK_ENABLED_KEY, "1", reseller_id=shop_id)):
        return None
    try:
        return await assess_receipt(session, payment, shop_id=shop_id, duplicates=duplicates)
    except SQLAlchemyError:
        logger.warning("receipt risk not assessed payment=%s", payment.id, exc_info=True)
        await rollback_quiet(session)
        await session.refresh(payment)
        return ReceiptRisk(level=LEVEL_REVIEW, reasons=(REASON_UNASSESSED,))


async def auto_approve_receipt(
    session: AsyncSession,
    payment: Payment,
    *,
    bot: Bot,
    user_tg_id: int | None,
    reviewer_note: str | None = None,
    reason: str | None = None,
) -> str | None:
    """Approve a receipt without a person, deliver, and tell the staff.

    Returns None when the customer was already served; otherwise the status text to show the
    customer while staff finish it by hand (the approval or the delivery did not complete).
    ``reason`` is shown to staff in the «تأیید خودکار» notice (why this one was automatic).
    """
    order = None
    attempt = DeliveryAttempt()
    try:
        order = await approve_payment(session, payment, reviewer_tg=0, attempt=attempt)
        if user_tg_id:
            # A failed send is queued once by the handler below.
            await send_delivery_to_user(bot, user_tg_id, session, payment, order)
        await notify_auto_approve(bot, session, payment, reason=reason)
        if payment.is_wallet_topup:
            await notify_wallet_topup_ok(bot, session, payment, user_tg_id)
        elif order:
            plan_name = None
            if order.plan_id:
                from app.db.models import Plan

                plan = await session.get(Plan, order.plan_id)
                plan_name = plan.name if plan else None
            await notify_new_subscription(
                bot,
                session,
                order=order,
                user_tg_id=user_tg_id,
                plan_name=plan_name,
                needs_approval=False,
            )
        return None
    except Exception as e:
        # Re-load payment — approve may have committed APPROVED before delivery failed.
        # Never send pending-approval «رد» chrome for an already-approved row.
        try:
            await session.refresh(payment)
        except Exception:
            logger.debug("process_receipt: ignored failure", exc_info=True)

        if payment.status == PaymentStatus.APPROVED.value:
            stuck_order = order
            if stuck_order is None and payment.order_id:
                from app.db.models import Order

                stuck_order = await session.get(Order, payment.order_id)
            if stuck_order is not None:
                await _queue_undelivered(session, stuck_order, payment, error=failure_text(e), attempt=attempt)
            await notify_approved_delivery_stuck(
                bot, session, payment, user_tg_id, error=failure_text(e)
            )
            if stuck_order is None:
                return format_message("⚠️ رسید ثبت شد", PENDING_STAFF_NOTE)
            if is_delivered(stuck_order):
                return format_message(
                    "✅ پرداخت تأیید شد",
                    "سفارش انجام شد ولی ارسال پیام آن ناموفق بود؛ جزئیات را از «سرویس‌های من» ببینید.",
                )
            return format_message("⚠️ رسید ثبت شد", pending_buyer_note(stuck_order, payment))
        logger.warning("receipt auto-approve failed payment=%s", payment.id, exc_info=True)
        if payment.verifier_destination is None or await claim_handoff(session, int(payment.id)):
            await notify_pending_approval(
                bot, session, payment, user_tg_id, extra_note=reviewer_note
            )
        return format_message(
            "⚠️ رسید ثبت شد",
            "تأیید خودکار انجام نشد.\nرسید شما ثبت شده است؛ منتظر تأیید ادمین بمانید.",
        )


async def _queue_undelivered(
    session: AsyncSession, order: Order, payment: Payment, *, error: str, attempt: DeliveryAttempt
) -> None:
    """List an approved, undelivered order for the retry job and staff (unknown outcome stamped)."""
    try:
        await record_undelivered(
            session, order=order, payment=payment, error=error, outcome_unknown=attempt.panel_may_hold_account
        )
    except SQLAlchemyError:
        logger.warning("undelivered receipt order not queued order=%s", order.id, exc_info=True)


async def _waits_for_schedule(session: AsyncSession, payment: Payment, shop_rid: int | None) -> bool:
    """True when the shop approves this receipt after a wait instead of at once (see approval_rule)."""
    order = await session.get(Order, payment.order_id) if payment.order_id else None
    if not is_delayed_purchase(payment, order):
        return False
    return rule_from_settings(await get_all_settings(session, reseller_id=shop_rid)) is not None


async def report_new_order(session: AsyncSession, payment: Payment, *, bot: Bot, user_tg_id: int | None) -> None:
    """«🛒 سفارش جدید» for an order whose receipt now waits for staff; nothing for a wallet top-up.

    The report used to go out when the buyer only picked a plan, so staff saw every abandoned
    checkout. Orders paid without a review are reported by «اشتراک جدید» after delivery.
    """
    order = await session.get(Order, payment.order_id) if payment.order_id and not payment.is_wallet_topup else None
    if order is None:
        return
    plan = await session.get(Plan, order.plan_id) if order.plan_id else None
    plan_name = plan.name if plan is not None else None
    if plan_name and int(order.quantity or 1) > 1:
        plan_name = f"{plan_name} ×{int(order.quantity)}"
    try:
        await notify_new_order(bot, session, order=order, user_tg_id=user_tg_id, plan_name=plan_name)
    except (TelegramAPIError, SQLAlchemyError):  # the receipt is saved; the review notice still follows
        logger.warning("new order report failed order=%s", order.id, exc_info=True)
        await rollback_quiet(session)


async def _risk_holds(session: AsyncSession, risk: ReceiptRisk | None, shop_id: int | None) -> bool:
    """A «بررسی دقیق» receipt waits for a person when the shop asks for it."""
    if risk is None or not risk.needs_review:
        return False
    return on(await get_setting(session, RISK_HOLD_KEY, "0", reseller_id=shop_id))


async def _order_shop(session: AsyncSession, payment: Payment) -> int | None:
    """The shop whose settings decide an order receipt (None = the platform)."""
    order = await session.get(Order, payment.order_id) if payment.order_id else None
    return int(order.reseller_id) if order is not None and order.reseller_id else None


async def _approves_at_once(
    session: AsyncSession, payment: Payment, *, risk: ReceiptRisk | None
) -> bool:
    """Whether this receipt is approved now without a person (the rule is in approval_rule)."""
    if payment.verifier_destination is not None or payment.is_wallet_topup or is_text_receipt(payment):
        # The panel promises a top-up is never approved from a receipt image alone, and a text never by itself.
        return False
    shop_rid = await _order_shop(session, payment)
    if not on(await get_setting(session, "auto_approve_payments", "0", reseller_id=shop_rid)):
        return False
    if await _waits_for_schedule(session, payment, shop_rid):
        return False
    return await _passes_safeguards(session, payment, risk, shop_rid)


async def _passes_safeguards(
    session: AsyncSession, payment: Payment, risk: ReceiptRisk | None, shop_rid: int | None,
) -> bool:
    if await _risk_holds(session, risk, shop_rid) or await holds_receipt(session, shop_rid, int(payment.user_id)):
        return False
    limits = limits_from_settings(await get_all_settings(session, reseller_id=shop_rid))
    if not await meets_approval_limits(session, payment, shop_id=shop_rid, limits=limits):
        return False
    return not await needs_person(session, payment, shop_rid)


async def process_receipt(
    session: AsyncSession,
    payment: Payment,
    *,
    bot: Bot,
    user_tg_id: int | None,
    reviewer_note: str | None = None,
    risk: ReceiptRisk | None = None,
    evidence: Evidence | None = None,
) -> str | None:
    """Approve the receipt and deliver when the shop's rule allows it, otherwise send it to staff.

    Returns None when the customer was already answered; otherwise the status text to show.
    """
    if payment.verifier_destination is not None:
        decision = await verify_photo(session, payment, evidence) if evidence else "review"
        if payment.status != PaymentStatus.PENDING.value:
            return format_message("رسید بررسی شد", "وضعیت پرداخت تغییر کرده است.")
        if decision == "reject":
            await _reject_by_verifier(session, payment, bot=bot)
            return None
        if decision == "approve" and evidence and not evidence.duplicate and await _passes_safeguards(
            session, payment, risk, evidence.shop_id,
        ):
            return await auto_approve_receipt(
                session, payment, bot=bot, user_tg_id=user_tg_id, reviewer_note=reviewer_note,
                reason="تأیید سرویس بررسی رسید",
            )
        # Releases the row lock of an approval the shop's own safeguards refused.
        await session.commit()
    elif await _approves_at_once(session, payment, risk=risk):
        return await auto_approve_receipt(
            session, payment, bot=bot, user_tg_id=user_tg_id, reviewer_note=reviewer_note
        )
    await _ask_staff(session, payment, bot=bot, user_tg_id=user_tg_id, note=reviewer_note)
    return format_message(
        "✅ رسید دریافت شد",
        "رسید شما ثبت شد.\nپس از تأیید ادمین، سرویس/شارژ فعال می‌شود.",
    )
