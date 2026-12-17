"""Inline buttons of the service, account and shop hold screens, and staff service-list entries.

Labels and colours come from this bot's settings, so staff edit them like every other button.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

from app.bot.screen_settings import screen_settings
from app.services.service_list_status import HELD_STYLE_ID
from app.services.users import DEFAULT_SETTINGS

# Callback prefix of the account hold screens (``app/bot/handlers/account_hold_bot.py``).
ACCOUNT_HOLD_PREFIX = "ahb"
# Callback prefix of the single-service hold screen (``app/bot/handlers/service_hold_bot.py``).
SERVICE_HOLD_PREFIX = "shb"


def _hold_button(label_key: str, style_id: str, callback_data: str, ui: dict | None) -> InlineKeyboardButton:
    """A hold button with this bot's label, colour and icon (the update's settings when ``ui`` is None)."""
    from app.bot import keyboards as kb  # keyboards re-exports this module

    ui = ui if ui is not None else screen_settings()
    label = kb._label_or(ui, label_key, DEFAULT_SETTINGS[label_key])
    return kb._ikb(label, callback_data=callback_data, ui=ui, label_key=label_key, style_id=style_id)


def customer_hold_button(user_id: int, ui: dict | None = None) -> InlineKeyboardButton:
    """Opens the customer's disable / enable screen; the handler re-checks who may act."""
    return _hold_button("btn_customer_hold_open", "hold_open", f"{ACCOUNT_HOLD_PREFIX}:c:{int(user_id)}", ui)


def service_hold_button(service_id: int, ui: dict | None = None) -> InlineKeyboardButton:
    """Opens one service's disable / enable screen; the handler re-checks who may act."""
    return _hold_button("btn_svc_hold_open", "hold_open", f"{SERVICE_HOLD_PREFIX}:{int(service_id)}", ui)


def shop_hold_button(shop_id: int, ui: dict | None = None) -> InlineKeyboardButton:
    """Opens the shop's full disable / enable screen; the handler re-checks who may act."""
    return _hold_button("btn_shop_hold_open", "hold_open", f"{ACCOUNT_HOLD_PREFIX}:s:{int(shop_id)}", ui)


def hold_apply_button(callback_data: str, ui: dict | None = None) -> InlineKeyboardButton:
    """«غیرفعال کن» on the service and account hold screens."""
    return _hold_button("btn_hold_apply", "hold_apply", callback_data, ui)


def hold_release_button(callback_data: str, ui: dict | None = None) -> InlineKeyboardButton:
    """«فعال‌سازی دوباره» on the service and account hold screens."""
    return _hold_button("btn_hold_release", "hold_release", callback_data, ui)


def staff_service_button(sid: int, callback_data: str, *, held: bool) -> InlineKeyboardButton:
    """One service in a staff list; a service staff turned off is marked and takes the held colour (red)."""
    if not held:
        return InlineKeyboardButton(text=f"سرویس #{sid}", callback_data=callback_data)
    from app.bot import keyboards as kb  # keyboards re-exports this module

    return kb._ikb(f"⛔ سرویس #{sid}", callback_data=callback_data, style_id=HELD_STYLE_ID)
