"""Entry of the action center in the bots, shared by the report hubs and its handler."""

from __future__ import annotations

from app.bot.hub_entries import HubEntry

INBOX_ROOT = "inb"
INBOX_CALLBACK = f"{INBOX_ROOT}:l"
ADMIN_INBOX = HubEntry("btn_adm_inbox", INBOX_CALLBACK, "📥 مرکز اقدام")
SHOP_INBOX = HubEntry("btn_res_inbox", INBOX_CALLBACK, "📥 مرکز اقدام")
