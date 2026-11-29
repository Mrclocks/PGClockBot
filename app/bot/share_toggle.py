"""The «buttons survive a forward» switch on the bot's group-message confirm card (owner and shop).

With it on, the message's screen and plan buttons go out as links that open the bot (``share_links``), so they
stay under the message when someone forwards it to a channel or a group. The card shows the switch only when the
message has buttons; each tap flips the value kept in the flow's state.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

SHARE_ON = "🔁 قابل فوروارد: روشن ✅"
SHARE_OFF = "🔁 قابل فوروارد: خاموش"
SHARE_HINT = (
    "«قابل فوروارد» را روشن کنید تا اگر کسی پیام را در کانال یا گروه فوروارد کرد، دکمه‌ها هم بیایند؛ "
    "با لمس، گفتگوی خود او با ربات روی همان بخش باز می‌شود."
)
SHARE_ON_TOAST = "دکمه‌ها لینک ربات می‌شوند و با فوروارد می‌مانند"
SHARE_OFF_TOAST = "دکمه‌ها مثل همیشه زیر پیام ربات باز می‌شوند"


def share_toggle_button(share: bool, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=SHARE_ON if share else SHARE_OFF, callback_data=callback_data)


def share_toast(share: bool) -> str:
    return SHARE_ON_TOAST if share else SHARE_OFF_TOAST
