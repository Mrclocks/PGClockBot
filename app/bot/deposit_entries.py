"""Entries of the deposit screens, shared by the hubs, the review cards and their handlers."""

from __future__ import annotations

from app.bot.hub_entries import HubEntry

DEPOSIT_ROOT = "dep"
DEPOSIT_LIST_CALLBACK = f"{DEPOSIT_ROOT}:l:all:1"
ADMIN_DEPOSITS = HubEntry("btn_adm_deposits", DEPOSIT_LIST_CALLBACK, "🏦 واریزها")
SHOP_DEPOSITS = HubEntry("btn_res_deposits", DEPOSIT_LIST_CALLBACK, "🏦 واریزها")
