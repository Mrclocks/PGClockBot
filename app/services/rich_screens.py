"""Which customer screens the desk shows as a rich (table) message instead of plain text.

Each screen keeps its text version: a switch turned off, an old client or a rich message Telegram
refuses shows the text. ``users`` reads these to build the settings tabs, so this module imports
nothing from the app.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SERVICE_CARD = "rich_service_card"
WALLET_HISTORY = "rich_wallet_history"
ORDER_CARD = "rich_order_card"
TICKET_THREAD = "rich_ticket_thread"
CLUB = "rich_club"

GROUP_TITLE = "نمایش جدولی پیام‌ها"
RICH_SCREEN_DEFAULTS: dict[str, str] = {SERVICE_CARD: "1", WALLET_HISTORY: "1", ORDER_CARD: "1", TICKET_THREAD: "0", CLUB: "1"}
WEB_FIELDS: list[tuple[str, str, str, str]] = [
    (SERVICE_CARD, "کارت سرویس", "toggle", "حجم و زمان سرویس در یک جدول مرتب؛ خاموش: همان متن ساده."),
    (WALLET_HISTORY, "تاریخچهٔ کیف پول", "toggle", "تاریخ، مبلغ و شرح تراکنش‌ها در جدول."),
    (ORDER_CARD, "جزئیات سفارش", "toggle", "شماره، پلن، مبلغ، وضعیت و زمان سفارش در جدول، با راهنمای قدم بعد."),
    (TICKET_THREAD, "گفتگوی تیکت", "toggle", "پیام‌های تیکت مرتب در یک فهرست، با دکمهٔ «✍️ پاسخ»؛ خاموش: متن ساده که خودش جای پاسخ است."),
    (CLUB, "باشگاه مشتریان", "toggle",
     "خلاصهٔ باشگاه، جوایز، تخفیف‌های من (کد با یک لمس کپی می‌شود)، تاریخچهٔ امتیاز و آمار دعوت در جدول."),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(key, label, kind) for key, label, kind, _help in WEB_FIELDS]


def shows_rich(ui: Mapping[str, Any], screen: str) -> bool:
    """The desk's switch for this screen, else the screen's default (the ticket thread starts off)."""
    return str(ui.get(screen, RICH_SCREEN_DEFAULTS.get(screen, "1"))).strip() != "0"
