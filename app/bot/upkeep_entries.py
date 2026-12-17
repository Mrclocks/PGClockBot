"""Entries of the upkeep screens (server tools, order purge, trial reset), shared by the hubs and handlers."""

from __future__ import annotations

from app.bot.hub_entries import HubEntry

SERVER_TOOLS_CALLBACK = "srv:h"
ORDER_PURGE_CALLBACK = "opg:h"
TRIAL_RESET_CALLBACK = "trr:h"
ADMIN_SERVER_TOOLS = HubEntry("btn_adm_server_tools", SERVER_TOOLS_CALLBACK, "🛠 سلامت و نگهداری سرور")
ADMIN_ORDER_PURGE = HubEntry("btn_adm_order_purge", ORDER_PURGE_CALLBACK, "🧾 حذف سفارش‌های رهاشده")
SHOP_ORDER_PURGE = HubEntry("btn_res_order_purge", ORDER_PURGE_CALLBACK, "🧾 حذف سفارش‌های رهاشده")
