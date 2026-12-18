"""The staff screen that lists one customer's services, a page at a time (admin and shop bots)."""

from __future__ import annotations

from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton, InputRichMessage

from app.bot.list_pages import page_line, pager_row
from app.services.bot_user_admin import SnapshotPage, snapshot_telegram_lines
from app.services.staff_cards import format_services_list, format_services_list_header
from app.services.user_services_rich import user_services_rich


@dataclass(frozen=True, slots=True)
class ServiceListView:
    text: str
    rich: InputRichMessage
    service_ids: list[int]
    pager: list[InlineKeyboardButton]


def service_list_view(page: SnapshotPage, *, user_id: int, subject: str, list_callback: str) -> ServiceListView:
    """Text, rich message, service buttons and pager for one page; ``list_callback`` is page 0's callback."""
    footer = page_line(page)
    text = format_services_list(
        format_services_list_header(user_id, subject=subject),
        [snapshot_telegram_lines(snap, with_link=False) for snap in page.snapshots],
        footer=footer,
    )
    rich = user_services_rich(user_id, page.snapshots, subject=subject, footer=footer.strip() or None)
    return ServiceListView(
        text=text,
        rich=rich,
        service_ids=[int(snap.service.id) for snap in page.snapshots],
        pager=pager_row(page, list_callback),
    )
