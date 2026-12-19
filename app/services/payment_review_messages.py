"""Keep all Telegram copies of a reviewed payment in sync with the database.

Once a payment is decided each copy shows the outcome with a red «🗑 حذف پیام», or, when the
sending bot has «حذف خودکار رسیدهای بررسی‌شده» on, is deleted from the staff chat.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InputRichBlockParagraph, InputRichBlockSectionHeading, InputRichMessage, Message
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services.chat_cleanup_config import is_reviewed_receipt_cleanup_on
from app.db.models import BotUser, Order, Payment, PaymentReviewMessage, PaymentStatus
from app.services.formatting import format_message, format_user_label
from app.services.notice_cleanup import with_delete_button
from app.services.notice_links import notice_markup
from app.services.notifications import PENDING_REVIEW_HINT, PENDING_REVIEW_TITLE, customer_markup
from app.services.rich_text import visible_text
from app.services.sender_settings import sending_bot_settings
from app.services.staff_notice_card import note_paragraph, rich_from_json, rich_to_json
from app.services.outbound_proxy import telegram_session

logger = logging.getLogger(__name__)


def _shows_rich(message: Message) -> bool:
    """True for a message sent as a rich message: it has neither HTML text nor a photo caption."""
    if getattr(message, "rich_message", None) is not None:
        return True
    return not getattr(message, "photo", None) and not getattr(message, "html_text", None)


async def remember_review_message(
    session: AsyncSession,
    payment_id: int,
    bot: Bot,
    message: Message,
    *,
    rich: InputRichMessage | None = None,
    text: str | None = None,
) -> None:
    """Stage a message reference; callers commit before review can proceed.

    ``rich`` and ``text`` are the card as it was sent: a rich card keeps both, so the decision edits
    it as rich and falls back to the text where Telegram refuses the rich edit.
    """
    if not isinstance(bot.id, int) or not isinstance(message.message_id, int):
        return
    is_rich = rich is not None and _shows_rich(message)
    is_photo = not is_rich and bool(getattr(message, "photo", None))
    shown = (text or "") if is_rich else getattr(message, "html_caption" if is_photo else "html_text", "") or ""
    # Fan-out and the first callback can register the same message concurrently.
    # Keep the original pending card and avoid poisoning either transaction.
    await session.execute(
        pg_insert(PaymentReviewMessage).values(
            bot_id=bot.id, chat_id=message.chat.id, message_id=message.message_id,
            payment_id=payment_id,
            text=shown,
            is_photo=is_photo,
            rich=rich_to_json(rich) if is_rich and rich is not None else None,
        ).on_conflict_do_nothing(index_elements=["bot_id", "chat_id", "message_id"])
    )


def _outcome(status: str) -> tuple[str, str]:
    """The reviewed card's title and outcome line."""
    if status == PaymentStatus.APPROVED.value:
        return "✅ پرداخت تأیید شد", "✅ تأیید شد"
    return "❌ پرداخت رد شد", "❌ رد شد"


def _reviewed_text(message: PaymentReviewMessage, status: str, actor: str, note: str | None = None) -> str:
    approved = status == PaymentStatus.APPROVED.value
    title, outcome = _outcome(status)
    text = "\n".join(
        line for line in message.text.splitlines()
        if PENDING_REVIEW_HINT not in line
    ).rstrip().replace(PENDING_REVIEW_TITLE, title)
    text = f"{text}\n\n{outcome} توسط {actor}"
    if not approved and note and note.strip():
        text += f"\n📝 <b>یادداشت بررسی:</b> {html.escape(note.strip()[:300])}"
    limit = 1024 if message.is_photo else 4096
    # Never truncate HTML mid-tag when the original card fills a photo caption.
    if len(text) > limit:
        text = format_message(
            title, f"پرداخت #{message.payment_id}\n{outcome} توسط {actor}"
        )
    return text


def _reviewed_rich(message: PaymentReviewMessage, status: str, actor: str, note: str | None = None) -> InputRichMessage | None:
    """The stored rich card with the decision: the title says it, the hint is gone, the reviewer is added."""
    rich = rich_from_json(message.rich)
    if rich is None or not rich.blocks:
        return None
    title, outcome = _outcome(status)
    blocks = [block for block in rich.blocks if not _is_review_hint(block)]
    if isinstance(blocks[0], InputRichBlockSectionHeading):
        blocks[0] = InputRichBlockSectionHeading(text=title, size=blocks[0].size)
    blocks.append(note_paragraph(f"{outcome} توسط {actor}"))
    if status != PaymentStatus.APPROVED.value and note and note.strip():
        blocks.append(note_paragraph(f"📝 یادداشت بررسی: {html.escape(note.strip()[:300])}"))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


def _is_review_hint(block: object) -> bool:
    return isinstance(block, InputRichBlockParagraph) and PENDING_REVIEW_HINT in visible_text(str(block.text))


async def append_to_rich_review_card(
    session: AsyncSession, bot: Bot, *, chat_id: int, message_id: int, note_html: str
) -> bool:
    """Add ``note_html`` under a stored rich review card and drop its buttons; False when it is not one."""
    stored = await session.get(PaymentReviewMessage, (int(bot.id), int(chat_id), int(message_id)))
    rich = rich_from_json(stored.rich) if stored is not None else None
    if rich is None:
        return False
    blocks = [*(rich.blocks or []), note_paragraph(note_html)]
    try:
        await bot.edit_message_text(
            rich_message=InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True),
            chat_id=chat_id, message_id=message_id, reply_markup=None,
        )
    except TelegramBadRequest:
        logger.warning("rich review card edit failed chat=%s message=%s", chat_id, message_id, exc_info=True)
    return True


async def _edit_reviewed(
    send_bot: Bot,
    message: PaymentReviewMessage,
    text: str,
    rich: InputRichMessage | None,
    markup: InlineKeyboardMarkup | None,
) -> None:
    """Edit one copy: a rich card as rich, falling back to the text where Telegram refuses the rich edit."""
    target = dict(chat_id=message.chat_id, message_id=message.message_id, reply_markup=markup)
    if rich is not None:
        try:
            await send_bot.edit_message_text(rich_message=rich, **target)
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            logger.warning("rich review edit refused chat=%s; editing as text", message.chat_id, exc_info=True)
    if message.is_photo:
        await send_bot.edit_message_caption(caption=text, parse_mode="HTML", **target)
    else:
        await send_bot.edit_message_text(text=text, parse_mode="HTML", **target)


async def sync_review_messages(
    session: AsyncSession, payment_id: int, *, bot: Bot | None = None
) -> int:
    """Edit all known copies using the committed reviewer, never the last clicker.

    Telegram failures are isolated per recipient and cannot undo a payment.
    Bot IDs prevent editing unrelated messages through another shop's bot.
    """
    messages = list((await session.execute(
        select(PaymentReviewMessage).where(PaymentReviewMessage.payment_id == payment_id)
    )).scalars().all())
    if not messages:
        return 0
    state = (await session.execute(
        select(Payment.status, Payment.reviewed_by, Payment.order_id, Payment.user_id, Payment.review_note,
               Payment.wallet_shop_id)
        .where(Payment.id == payment_id)
    )).one_or_none()
    if state is None or state.status not in {
        PaymentStatus.APPROVED.value, PaymentStatus.REJECTED.value,
    }:
        return 0
    reviewer = None
    if state.reviewed_by:
        reviewer = (await session.execute(
            select(BotUser).where(BotUser.telegram_id == state.reviewed_by)
        )).scalar_one_or_none()
    actor = format_user_label(reviewer, telegram_id=state.reviewed_by) if state.reviewed_by else "مدیریت"

    order_row = (await session.execute(
        select(Order.reseller_id, Order.service_id).where(Order.id == state.order_id)
    )).one_or_none() if state.order_id else None
    rid = (order_row.reseller_id if order_row else None) or state.wallet_shop_id
    # The reviewed card keeps the way to the customer and service, so staff can follow up in one tap.
    follow_up = notice_markup(customer_markup(
        user_id=state.user_id, service_id=order_row.service_id if order_row else None,
        shop_id=int(rid) if rid else None,
    ))

    send_bot = bot
    should_close = False
    if send_bot is None or not any(m.bot_id == send_bot.id for m in messages):
        if rid:
            from app.services.reseller_bots import open_notify_bot_for_reseller

            send_bot, should_close = await open_notify_bot_for_reseller(session, int(rid))
        else:
            token = get_settings().bot_token
            if not token:
                return 0
            send_bot, should_close = Bot(token=token, session=telegram_session()), True
    if send_bot is None:
        return 0
    # The bot's own switches; a bot without settings (the notification bot) answers no taps.
    ui = await sending_bot_settings(int(send_bot.id))
    cleanup = is_reviewed_receipt_cleanup_on(ui)
    markup = with_delete_button(follow_up) if ui is not None else follow_up
    updated = 0
    try:
        for message in messages:
            if message.bot_id != send_bot.id:
                continue
            if cleanup and await _delete_copy(send_bot, message):
                updated += 1
                continue
            text = _reviewed_text(message, state.status, actor, state.review_note)
            rich = _reviewed_rich(message, state.status, actor, state.review_note) if message.rich else None
            try:
                await _edit_reviewed(send_bot, message, text, rich, markup)
                updated += 1
            except Exception as exc:
                if "message is not modified" in str(exc).lower():
                    updated += 1
                else:
                    logger.warning(
                        "payment review edit failed payment=%s chat=%s message=%s",
                        payment_id, message.chat_id, message.message_id, exc_info=True,
                    )
    finally:
        if should_close:
            await send_bot.session.close()
    return updated


async def _delete_copy(send_bot: Bot, message: PaymentReviewMessage) -> bool:
    """Delete one decided copy; False when Telegram keeps it (older than 48 hours), so it is edited instead."""
    try:
        await send_bot.delete_message(chat_id=message.chat_id, message_id=message.message_id)
    except TelegramBadRequest as exc:
        # A second sync (or staff tapping «🗑 حذف پیام») already removed it.
        if "message to delete not found" in str(exc).lower():
            return True
        logger.info("reviewed receipt kept chat=%s message=%s", message.chat_id, message.message_id, exc_info=True)
        return False
    except TelegramAPIError:
        logger.warning("reviewed receipt delete failed chat=%s message=%s", message.chat_id, message.message_id, exc_info=True)
        return False
    return True
