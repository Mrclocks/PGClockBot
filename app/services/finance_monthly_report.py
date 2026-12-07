"""On the first day of each month, last month's finance workbook to the desk's report recipients.

A desk (the platform or a shop) turns it on with ``finance_monthly_report_enabled``; it goes out at the
daily report hour, to the same recipients as the daily report. The month is claimed with one
conditional upsert of a settings row before anything is built or sent, so a second run (or a second
process) never sends it twice; a send that fails after the claim is logged, not repeated.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import ResellerProfile, ResellerSetting, Setting
from app.services.daily_report import is_report_due, shop_daily_report_chat_ids
from app.services.db_safe import rollback_quiet
from app.services.finance_export import (
    DATASETS,
    DISPLAY_ZONE,
    excel_available,
    export_rows,
    parse_export_request,
    typed_row,
    xlsx_book,
)
from app.services.reseller_bots import open_notify_bot_for_reseller
from app.services.resellers import has_bot_perm
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

ENABLED_KEY = "finance_monthly_report_enabled"
SENT_KEY = "finance_monthly_report_sent"
SHOP_PAGE_SIZE = 200
SEND_PAUSE_SECONDS = 0.2


@dataclass(frozen=True, slots=True)
class ReportMonth:
    key: str  # YYYY-MM of the month reported
    first: date
    last: date


def month_to_report(now: datetime) -> ReportMonth | None:
    """The previous month, on the first Tehran day of a month; None on any other day."""
    today = now.astimezone(DISPLAY_ZONE).date()
    if today.day != 1:
        return None
    last = today - timedelta(days=1)
    return ReportMonth(last.strftime("%Y-%m"), last.replace(day=1), last)


async def claim_month(session: AsyncSession, shop_id: int | None, month: str) -> bool:
    """Mark the month sent for this desk; True only for the one run that changed the marker."""
    if shop_id is None:
        statement = insert(Setting).values(key=SENT_KEY, value=month).on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": month}, where=Setting.value.is_distinct_from(month),
        )
    else:
        statement = insert(ResellerSetting).values(reseller_user_id=int(shop_id), key=SENT_KEY, value=month)
        statement = statement.on_conflict_do_update(
            index_elements=[ResellerSetting.reseller_user_id, ResellerSetting.key], set_={"value": month},
            where=ResellerSetting.value.is_distinct_from(month),
        )
    result = await session.execute(statement)
    await session.commit()
    return result.rowcount == 1


async def build_workbook(session: AsyncSession, shop_id: int | None, month: ReportMonth) -> tuple[bytes, int]:
    """Orders, payments and wallet transactions of the desk for the month, one sheet each."""
    sheets, total = [], 0
    for dataset in DATASETS.values():
        request = parse_export_request(dataset=dataset.key, start=month.first.isoformat(), end=month.last.isoformat(),
                                       file_format="xlsx", shop_id=shop_id)
        rows = [typed_row(dataset.columns, row) async for row in export_rows(session, request)]
        sheets.append((dataset.title, dataset.columns, rows))
        total += len(rows)
    return await asyncio.to_thread(xlsx_book, sheets), total


async def _send(bot: Bot, chat_ids: list[int], content: bytes, month: ReportMonth, rows: int) -> None:
    for chat_id in chat_ids:
        try:
            await bot.send_document(chat_id, BufferedInputFile(content, filename=f"finance-{month.key}.xlsx"),
                                    caption=f"📊 گزارش مالی ماه {month.key} · {rows} ردیف")
        except TelegramAPIError:
            logger.warning("monthly finance report not delivered chat=%s", chat_id, exc_info=True)
        await asyncio.sleep(SEND_PAUSE_SECONDS)


async def _platform(session: AsyncSession, bot: Bot, month: ReportMonth, now: datetime) -> None:
    ui = await get_all_settings(session)
    if str(ui.get(ENABLED_KEY, "0")) != "1" or not is_report_due(now, ui.get("admin_daily_report_hour")):
        return
    if not await claim_month(session, None, month.key):
        return
    content, rows = await build_workbook(session, None, month)
    await _send(bot, list(get_settings().admin_ids or []), content, month, rows)


async def _shop(session: AsyncSession, profile: ResellerProfile, month: ReportMonth, now: datetime) -> None:
    shop_id = int(profile.user_id)
    ui = await get_all_settings(session, reseller_id=shop_id)
    if (str(ui.get(ENABLED_KEY, "0")) != "1" or not has_bot_perm(profile, "finance_export")
            or not is_report_due(now, ui.get("admin_daily_report_hour"))):
        return
    shop_bot, should_close = await open_notify_bot_for_reseller(session, shop_id)
    if shop_bot is None:
        return  # nothing claimed: a later run sends it once the shop's bot is back
    try:
        if not await claim_month(session, shop_id, month.key):
            return
        content, rows = await build_workbook(session, shop_id, month)
        await _send(shop_bot, await shop_daily_report_chat_ids(session, shop_id), content, month, rows)
    finally:
        if should_close:
            await shop_bot.session.close()


async def deliver_monthly_reports(session: AsyncSession, bot: Bot, *, now: datetime) -> None:
    """One run: the platform's report, then every active shop's; one failure never stops the others."""
    month = month_to_report(now)
    if month is None:
        return
    if not excel_available():
        # Nothing is claimed, so the report goes out on a later run once the package is installed.
        logger.warning("monthly finance report waits: the Excel package is not installed")
        return
    try:
        await _platform(session, bot, month, now)
    except Exception:  # noqa: BLE001 - a background job isolates each desk; logged with the traceback
        logger.exception("monthly finance report failed for the platform")
        await rollback_quiet(session)
    last_id = 0
    while True:
        ids = list(await session.scalars(
            select(ResellerProfile.id).where(ResellerProfile.is_active.is_(True), ResellerProfile.bot_token.is_not(None),
                                             ResellerProfile.id > last_id)
            .order_by(ResellerProfile.id).limit(SHOP_PAGE_SIZE)
        ))
        if not ids:
            return
        last_id = int(ids[-1])
        for profile_id in ids:
            try:
                profile = await session.get(ResellerProfile, int(profile_id))
                if profile is not None:
                    await _shop(session, profile, month, now)
            except Exception:  # noqa: BLE001 - one shop's failure must not stop the other shops
                logger.exception("monthly finance report failed for shop profile=%s", profile_id)
                await rollback_quiet(session)
