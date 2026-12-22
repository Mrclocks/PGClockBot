"""Entries of the customer trust screens, shared by the hubs, the customer cards and their handler."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

from app.bot.hub_entries import HubEntry

TRUST_ROOT = "trs"
TRUST_LIST_CALLBACK = f"{TRUST_ROOT}:l:all:1"
ADMIN_TRUST = HubEntry("btn_adm_trust", TRUST_LIST_CALLBACK, "🛡 اعتماد مشتریان")
SHOP_TRUST = HubEntry("btn_res_trust", TRUST_LIST_CALLBACK, "🛡 اعتماد مشتریان")


def customer_trust_button(user_id: int) -> InlineKeyboardButton:
    """Opens one customer's trust from their card."""
    return InlineKeyboardButton(text="🛡 اعتماد مشتری", callback_data=f"{TRUST_ROOT}:v:{int(user_id)}")
