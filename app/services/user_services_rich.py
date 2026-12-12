"""A customer's services on the staff screens (admin and shop) as Telegram rich messages.

They show the same facts as ``snapshot_telegram_lines``: username, plan, status, volume and
expiry, and the panel error when the live read failed. The list puts every service under its own
heading in one table, so the columns line up; the single service adds its subscription link, and
its username and link get the (blue) copy buttons. The HTML text stays the fallback for a client
that refuses the rich message.
"""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InputRichMessage

from app.services.bot_user_admin import ServiceSnapshot, snapshot_plan_name
from app.services.numbers import to_fa_digits
from app.services.rich_report import EMPTY_VALUE, RichSection, RichValue, Verbatim, build_rich_report

LIST_TITLE = "📦 سرویس‌های {subject} #{user_id}"
SERVICE_TITLE = "📦 سرویس #{service_id}"
MORE_WITHOUT_BUTTON = "… و {count} سرویس دیگر که دکمه ندارد؛ با جستجوی نام سرویس پیدا کنید."


def _service_rows(snap: ServiceSnapshot, *, copyable: bool, with_link: bool) -> list[tuple[str, RichValue]]:
    username = (snap.service.pg_username or "").strip()
    rows: list[tuple[str, RichValue]] = [
        ("👤 نام‌کاربری", Verbatim(username or EMPTY_VALUE, code=copyable and bool(username), ltr=True)),
        ("📋 پلن", Verbatim(snapshot_plan_name(snap.service) or EMPTY_VALUE)),
        ("📶 وضعیت", str(snap.status_fa)),
        ("📦 حجم", f"{snap.volume_text} · مانده {snap.remain_gb_text}"),
        ("📅 انقضا", f"{snap.expire_text} · مانده {snap.time_label}"),
    ]
    if with_link:
        rows.extend(
            (f"{row.emoji} {row.label}", Verbatim(row.value, ltr=True) if row.verbatim else row.value)
            for row in snap.connection
        )
    if with_link and snap.subscription_url:
        rows.append(("🔗 لینک", Verbatim(snap.subscription_url, code=copyable, ltr=True)))
    if snap.error:
        rows.append(("⚠️ خطا", Verbatim(str(snap.error))))
    return rows


def user_services_rich(
    user_id: int, snaps: Sequence[ServiceSnapshot], *, subject: str, without_button: int = 0
) -> InputRichMessage:
    """Every service in ``snaps`` under its own heading; ``without_button`` counts those left off the list.

    The list has no copy buttons: one per service would bury the service buttons under it, and each
    service's own screen copies its username and link.
    """
    sections = [
        RichSection(
            heading=SERVICE_TITLE.format(service_id=to_fa_digits(int(snap.service.id))),
            rows=_service_rows(snap, copyable=False, with_link=False),
        )
        for snap in snaps
    ]
    footer = MORE_WITHOUT_BUTTON.format(count=to_fa_digits(without_button)) if without_button > 0 else None
    title = LIST_TITLE.format(subject=subject, user_id=to_fa_digits(int(user_id)))
    return build_rich_report(title, sections, footer=footer)


def service_snapshot_rich(snap: ServiceSnapshot, *, notice: str | None = None) -> InputRichMessage:
    """One service with its link; ``notice`` (an action result such as «✅ تمدید انجام شد») leads the card."""
    rows = _service_rows(snap, copyable=True, with_link=True)
    title = SERVICE_TITLE.format(service_id=to_fa_digits(int(snap.service.id)))
    return build_rich_report(title, [RichSection(text=notice, rows=rows)])
