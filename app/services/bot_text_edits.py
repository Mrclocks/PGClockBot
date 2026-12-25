"""Rules for rewording a fixed bot text (``bot_texts``) from the bot's in-menu editor.

The platform owner edits the platform's copy and a shop owner their own shop's copy; the
setting is always written in the actor's scope, never in one taken from the request. A text
keeps the premium emoji it was sent with. Placeholders other than the text's own are refused,
so a typo such as ``{ordr_id}`` is not shown to customers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from aiogram.types import MessageEntity
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.bot_texts import BUTTON, GROUPS_BY_ID, BotText, BotTextGroup
from app.services.numbers import to_fa_digits
from app.services.screen_editor import EditorActor
from app.services.screen_titles import stored_text
from app.services.users import set_setting

LINE_MAX_LINES = 4
_PLACEHOLDER = re.compile(r"\{([^{}\s]*)\}")

TEXT_UNKNOWN = "این متن دیگر قابل ویرایش نیست؛ دوباره باز کنید."
TEXT_EMPTY = "متن نمی‌تواند خالی باشد؛ برای متن پیش‌فرض، «متن پیش‌فرض» را بزنید."
TEXT_ONE_LINE = "این متن باید یک خط باشد."
TEXT_TOO_MANY_LINES = f"این متن حداکثر {to_fa_digits(LINE_MAX_LINES)} خط است."
TEXT_TOO_LONG = "این متن حداکثر {limit} کاراکتر است."
TEXT_BAD_PLACEHOLDER = "متغیر {name} در این متن پشتیبانی نمی‌شود."


def group_text(group_id: str, index: int) -> tuple[BotTextGroup, BotText]:
    """The group and the text at ``index`` in it; ``ValueError`` when either no longer exists."""
    group = GROUPS_BY_ID.get(group_id)
    if group is None or not 0 <= index < len(group.texts):
        raise ValueError(TEXT_UNKNOWN)
    return group, group.texts[index]


def validate_bot_text(text: BotText, raw: str | None) -> str:
    """The cleaned text to store, or ``ValueError`` with the message for the editor."""
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ValueError(TEXT_EMPTY)
    if text.kind == BUTTON and "\n" in cleaned:
        raise ValueError(TEXT_ONE_LINE)
    if cleaned.count("\n") >= LINE_MAX_LINES:
        raise ValueError(TEXT_TOO_MANY_LINES)
    if len(cleaned) > text.max_length:
        raise ValueError(TEXT_TOO_LONG.format(limit=text.max_length))
    for name in _PLACEHOLDER.findall(cleaned):
        if name not in text.placeholders:
            raise ValueError(TEXT_BAD_PLACEHOLDER.format(name="{" + name + "}"))
    return cleaned


async def save_bot_text(
    session: AsyncSession,
    actor: EditorActor,
    text: BotText,
    *,
    raw: str | None,
    entities: Sequence[MessageEntity] | None,
) -> str:
    """Validate and store the new wording in the actor's own settings, premium emoji included."""
    cleaned = validate_bot_text(text, raw)
    await set_setting(session, text.key, stored_text(cleaned, raw or "", entities), reseller_id=actor.settings_scope)
    return cleaned


async def reset_bot_text(session: AsyncSession, actor: EditorActor, text: BotText) -> None:
    """Put the text back to the bot's built-in wording in the actor's own settings."""
    await set_setting(session, text.key, text.default, reseller_id=actor.settings_scope)
