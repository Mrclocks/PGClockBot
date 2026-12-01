"""Shared Telegram HTML cards for staff customer views (platform admin + shop bot).

These strings are fixed product copy — not admin-editable settings — so they live
here once and keep the bot screens consistent and readable.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Sequence

from aiogram.types import InputRichMessage

from app.services.formatting import (
    copyable,
    format_message,
    info_block,
    kv_line,
    rtl_text,
)
from app.services.rich_report import RichSection, RichValue, Verbatim, build_rich_report

# Longest text Telegram accepts in one message.
TELEGRAM_TEXT_LIMIT = 4096
# Services that get their own button on a staff list screen (both keyboards use it).
SERVICE_BUTTON_LIMIT = 20


def role_label_fa(role: str | None) -> str:
    """Persian label for a BotUser.role value."""
    key = (role or "").strip()
    return {
        "user": "کاربر",
        "reseller": "نماینده",
        "admin": "مدیر",
        "pg_staff": "ادمین پاسارگارد",
    }.get(key, key or "—")


def format_staff_customer_card(
    *,
    flags: str,
    display_name: str,
    telegram_id: int,
    username: str | None,
    wallet_text: str,
    service_count: int,
    is_blocked: bool,
    wallet_label: str = "کیف پول",
    points_text: str | None = None,
    points_label: str = "امتیاز",
    role: str | None = None,
    risk_tag: str | None = None,
    alert_line: str = "",
    service_summary: Sequence[str] | None = None,
) -> str:
    """Pretty profile card for a customer the staff member may manage."""
    name = html.escape((display_name or "").strip() or "—")
    title = f"{flags} {name}".strip()
    rows = [
        kv_line("🆔", "آیدی تلگرام", copyable(telegram_id)),
        kv_line(
            "👤",
            "یوزرنیم",
            copyable(f"@{username}") if username else "—",
        ),
    ]
    if role is not None:
        rows.append(kv_line("🏷", "نقش", html.escape(role_label_fa(role))))
    if risk_tag is not None:
        rows.append(kv_line("🎯", "تگ ریسک", html.escape(risk_tag)))
    rows.append(kv_line("💰", wallet_label, wallet_text))
    if points_text is not None:
        rows.append(kv_line("⭐", points_label, points_text))
    rows.extend(
        [
            kv_line("📦", "سرویس‌ها", str(int(service_count))),
            kv_line("🚫", "مسدود", "بله" if is_blocked else "خیر"),
        ]
    )
    body_parts = [info_block(rows)]
    if alert_line:
        body_parts.append(alert_line.strip())
    if service_summary:
        body_parts.append("━━━━━━━━━━━━")
        body_parts.append("<b>سرویس‌ها</b>")
        body_parts.append("\n\n".join(service_summary))
    return format_message(title, "\n\n".join(p for p in body_parts if p))


@dataclass(frozen=True, slots=True)
class StaffCustomerFacts:
    """What the platform customer card shows, read once and drawn as text or as a rich message."""

    flags: str
    display_name: str
    telegram_id: int
    username: str | None
    wallet_text: str
    points_text: str
    service_count: int
    is_blocked: bool
    role: str | None
    risk_tag: str
    alert_line: str = ""

    def text(self) -> str:
        return format_staff_customer_card(
            flags=self.flags,
            display_name=self.display_name,
            telegram_id=self.telegram_id,
            username=self.username,
            wallet_text=self.wallet_text,
            points_text=self.points_text,
            service_count=self.service_count,
            is_blocked=self.is_blocked,
            role=self.role,
            risk_tag=self.risk_tag,
            alert_line=self.alert_line,
        )

    def rich(self, *, note: str = "") -> InputRichMessage:
        """One table; the id and username are tap-to-copy and keep their own digits."""
        rows: list[tuple[str, RichValue]] = [
            ("🆔 آیدی تلگرام", Verbatim(str(self.telegram_id), code=True)),
            ("👤 یوزرنیم", Verbatim(f"@{self.username}", code=True) if self.username else "—"),
            ("🏷 نقش", role_label_fa(self.role)),
            ("🎯 تگ ریسک", self.risk_tag),
            ("💰 کیف پول", self.wallet_text),
            ("⭐ امتیاز", self.points_text),
            ("📦 سرویس‌ها", str(int(self.service_count))),
            ("🚫 مسدود", "بله" if self.is_blocked else "خیر"),
        ]
        sections = [RichSection(rows=rows)]
        sections.extend(RichSection(text=line) for line in (self.alert_line.strip(), note.strip()) if line)
        title = f"{self.flags} {(self.display_name or '').strip() or '—'}".strip()
        return build_rich_report(title, sections)


def format_subscription_owner_card(
    *,
    display_name: str,
    username: str | None,
    telegram_id: int,
    wallet_text: str,
    is_blocked: bool,
    service_username: str,
    service_id: int,
    plan_name: str | None,
    status_text: str,
    quota_lines: Sequence[str] | None = None,
) -> str:
    """Result card after staff search by subscription link."""
    name = html.escape(display_name)
    uname = f" (@{html.escape(username)})" if username else ""
    rows = [
        kv_line("👤", "مشتری", f"<b>{name}</b>{uname}"),
        kv_line("🆔", "آیدی تلگرام", copyable(telegram_id)),
        kv_line("💰", "کیف پول", wallet_text),
        kv_line("🚫", "مسدود", "بله" if is_blocked else "خیر"),
        "",
        kv_line("📦", "سرویس", f"{copyable(service_username)} (#{int(service_id)})"),
        kv_line("📋", "پلن", html.escape(plan_name) if plan_name else "—"),
        kv_line("📶", "وضعیت", html.escape(status_text)),
    ]
    for line in quota_lines or ():
        rows.append(line)
    return format_message("🔎 صاحب اشتراک", info_block(rows))


def format_services_list_header(user_id: int, *, subject: str = "مشتری") -> str:
    label = (subject or "مشتری").strip() or "مشتری"
    return rtl_text(f"📦 <b>سرویس‌های {html.escape(label)} #{int(user_id)}</b>")


def _telegram_length(text: str) -> int:
    # Telegram counts UTF-16 code units; markup is counted too, which keeps this on the safe side.
    return len(text.encode("utf-16-le")) // 2


def _more_services_note(with_button: int, without_button: int) -> str:
    lines = []
    if with_button:
        lines.append(f"… و {with_button} سرویس دیگر؛ از دکمه‌های زیر باز کنید.")
    if without_button:
        lines.append(f"… و {without_button} سرویس دیگر که دکمه ندارد؛ با جستجوی نام سرویس پیدا کنید.")
    return "\n\n" + rtl_text("\n".join(lines)) if lines else ""


def format_services_list(header: str, entries: Sequence[str], *, without_button: int = 0) -> str:
    """Service entries under a header, cut before Telegram's message length limit.

    ``entries`` are the services that have a button on the list screen; ``without_button``
    counts the customer's further services that have none. Both are summed up in one
    closing note, each with how to reach them.
    """
    shown: list[str] = []
    for index, entry in enumerate(entries):
        remaining = len(entries) - index - 1
        candidate = "\n\n".join([header, *shown, entry])
        if _telegram_length(candidate + _more_services_note(remaining, without_button)) > TELEGRAM_TEXT_LIMIT:
            return "\n\n".join([header, *shown]) + _more_services_note(len(entries) - index, without_button)
        shown.append(entry)
    return "\n\n".join([header, *shown]) + _more_services_note(0, without_button)


def format_adjust_prompt(service_id: int, *, days: int, gb: float) -> str:
    gb_disp = int(gb) if float(gb) == int(gb) else gb
    body = info_block(
        [
            kv_line("📅", "روز", f"<b>{days}</b>"),
            kv_line("📦", "گیگ", f"<b>{gb_disp}</b>"),
            "",
            "مثبت = افزایش، منفی = کاهش.",
            "برای ورود دستی روی عدد بزنید.",
        ]
    )
    return format_message(f"⏱ تغییر مانده سرویس #{int(service_id)}", body)
