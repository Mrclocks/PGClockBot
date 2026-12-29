"""Backups the old bot made of one representative's bot, which do not say whose they are.

Mirza sends each of them as a file of its own, with only ``data/<Telegram id>/<Telegram id>.json`` inside. The
operator says which representative it belongs to; what it held is kept beside the main file until the import.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from app.services.backup_env import write_private_file
from app.services.bot_migration.progress import SHOP_WALLETS_FILE
from app.services.bot_migration.source_data import SourceData

ShopWallets = Mapping[int, Mapping[int, int]]  # representative's Telegram id -> customer's Telegram id -> balance


def missing_shops(data: SourceData) -> list[dict[str, object]]:
    """Representatives whose customers' wallets are not in the export, for the wizard's page."""
    return [
        {"id": tid, "name": f"@{rep.bot_username}" if rep.bot_username else str(tid)}
        for tid, rep in data.representatives.items() if rep.lacks_wallets
    ]


def load_shop_wallets() -> dict[int, dict[int, int]]:
    try:
        saved = json.loads(SHOP_WALLETS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {int(rep): {int(tid): int(amount) for tid, amount in wallets.items()} for rep, wallets in saved.items()}


def save_shop_wallets(representative: int, wallets: Mapping[int, int]) -> None:
    write_private_file(SHOP_WALLETS_FILE, json.dumps({**load_shop_wallets(), representative: dict(wallets)}))


def add_shop_wallets(data: SourceData, saved: ShopWallets) -> None:
    for tid, wallets in saved.items():
        rep = data.representatives.get(tid)
        if rep is not None and rep.lacks_wallets:
            rep.shop_balances, rep.lacks_wallets = dict(wallets), False
