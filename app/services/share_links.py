"""Buttons that keep working outside a private chat: screen and plan buttons as links that open the bot.

Telegram drops callback buttons from a forwarded message, and a callback button under a channel post would open
the screen inside the channel, where every member could see it. A shareable button is therefore a
``https://t.me/<bot>?start=go_<target>`` link: the person's own chat with the bot opens on that screen
(``app/bot/share_start.py``). The payload carries only a fixed screen key or a plan id, never callback data, and
the start handler checks the person and the plan again, as a tap in the menu would. A channel post adds its own
token, so a visit from its buttons is counted for that post. Link buttons stay as they are.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.bot_links import bot_deep_link, normalize_bot_username
from app.services.message_buttons import (
    KIND_PLAN,
    KIND_SCREEN,
    KIND_URL,
    SCREENS,
    ButtonSpec,
    ScreenLabels,
    button_extra,
    button_label,
    load_buttons,
    pack_rows,
    sender_rules,
    sender_screen_labels,
)

PAYLOAD_KEY = "go"
PLAN_PREFIX = "p"
SEPARATOR = "_"
TOKEN_BYTES = 5
# Telegram accepts a start parameter of at most 64 characters from ``A-Za-z0-9_-``.
START_PARAM_MAX = 64
PLAN_ID_DIGITS = 9
_TOKEN_RE = re.compile(r"[0-9a-f]{10}")
NO_BOT_USERNAME = "نام کاربری ربات پیدا نشد؛ دکمه‌ها بدون آن ساخته نمی‌شوند"


@dataclass(frozen=True, slots=True)
class ShareTarget:
    """What a shared link opens: one screen key or one plan id, and the post token it came with."""

    screen: str | None = None
    plan_id: int | None = None
    token: str | None = None


def new_post_token() -> str:
    """An unguessable token for one channel post's links."""
    return secrets.token_hex(TOKEN_BYTES)


def is_post_token(raw: str | None) -> bool:
    return bool(raw) and _TOKEN_RE.fullmatch(str(raw)) is not None


def share_payload(spec: ButtonSpec, token: str | None = None) -> str:
    """The start parameter of a screen or plan button; ``ValueError`` for a button that has none."""
    if spec.kind == KIND_SCREEN and spec.target in SCREENS:
        target = spec.target
    elif spec.kind == KIND_PLAN and spec.target.isdigit():
        target = f"{PLAN_PREFIX}{int(spec.target)}"
    else:
        raise ValueError("این دکمه لینک اشتراکی ندارد")
    if token is not None and not is_post_token(token):
        raise ValueError("شناسهٔ پست نامعتبر است")
    payload = SEPARATOR.join([PAYLOAD_KEY, target, *([token] if token else [])])
    if len(payload) > START_PARAM_MAX:
        raise ValueError("لینک دکمه بیش از حد بلند است")
    return payload


def _plan_target(raw: str) -> int | None:
    digits = raw[len(PLAN_PREFIX):]
    if not raw.startswith(PLAN_PREFIX) or not digits.isdigit() or len(digits) > PLAN_ID_DIGITS:
        return None
    plan_id = int(digits)
    return plan_id if plan_id > 0 else None


def parse_share_payload(raw: str | None) -> ShareTarget | None:
    """The target of a ``go_…`` start parameter, or ``None`` for anything this module did not build."""
    parts = str(raw or "").strip().split(SEPARATOR)
    if len(parts) not in (2, 3) or parts[0] != PAYLOAD_KEY:
        return None
    token = parts[2] if len(parts) == 3 else None
    if token is not None and not is_post_token(token):
        return None
    target = parts[1]
    if target in SCREENS:
        return ShareTarget(screen=target, token=token)
    plan_id = _plan_target(target)
    return ShareTarget(plan_id=plan_id, token=token) if plan_id is not None else None


def share_keyboard(
    buttons: list[ButtonSpec], labels: ScreenLabels | None, *, bot_username: str | None, token: str | None = None
) -> list[list[InlineKeyboardButton]]:
    """``buttons`` as link buttons, two to a row, with the same text, colour and premium emoji as in the bot.

    A button that only works for one recipient (renewal of a service) has no shared form and is left out.
    """
    username = normalize_bot_username(bot_username)
    if username is None:
        raise ValueError(NO_BOT_USERNAME)
    keyboard: list[InlineKeyboardButton] = []
    for spec in buttons:
        if spec.kind == KIND_URL:
            url = spec.target
        elif spec.kind in (KIND_SCREEN, KIND_PLAN):
            url = bot_deep_link(username, share_payload(spec, token)) or ""
        else:
            continue
        label = button_label(spec, labels)
        keyboard.append(InlineKeyboardButton(text=label.text, url=url, **button_extra(spec, label)))
    return pack_rows(keyboard)


async def stored_share_keyboard(
    session: AsyncSession, stored: str | None, *, shop_id: int | None, bot_username: str | None, token: str | None = None
) -> list[list[InlineKeyboardButton]]:
    """Stored buttons, checked again for the sender (a withdrawn link or plan is dropped), as shareable links."""
    if not stored:
        return []
    buttons = load_buttons(stored, await sender_rules(session, shop_id))
    if not buttons:
        return []
    return share_keyboard(buttons, await sender_screen_labels(session, shop_id), bot_username=bot_username, token=token)
