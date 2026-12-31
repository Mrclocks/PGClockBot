"""What the coloured state card at the top of a page says: one word for how things are, and why (DESIGN_SYSTEM.md §6-4)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.connection_monitor_views import MonitorAdminPage
from app.services.connection_status_texts import REASON_LABELS
from app.services.connection_status_types import ConnectionStatus
from app.services.jalali_date import tehran_time
from app.services.numbers import to_fa_digits
from app.services.system_health import BACKUP_STALE, CERT_WARN, ERR, NEUTRAL, OK, WARN, HealthGroup, HealthItem
from app.services.webhook_watch import DELIVERY_ERROR, RESTART_NEEDED, WebhookHealth

# Beside the tones of a health line: something is running or waiting (BUSY), and something is switched off (OFF).
BUSY, OFF = "brand", "off"
NAMED_ITEMS = 2


@dataclass(frozen=True, slots=True)
class StateCard:
    tone: str
    caption: str
    value: str
    note: str = ""


def _fa(value: object) -> str:
    return to_fa_digits(str(value))


def _named(names: Sequence[str]) -> str:
    more = len(names) - NAMED_ITEMS
    return "، ".join(names[:NAMED_ITEMS]) + (f" و {_fa(more)} مورد دیگر" if more > 0 else "")


def parse_moment(raw: object) -> datetime | None:
    """An ISO time as aware UTC, or None for anything else."""
    try:
        moment = datetime.fromisoformat(str(raw or ""))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def ago(moment: datetime, now: datetime) -> str:
    minutes = max(0, int((now - moment).total_seconds() // 60))
    if minutes < 1:
        return "همین الان"
    if minutes < 60:
        return f"{_fa(minutes)} دقیقه پیش"
    if minutes < 48 * 60:
        return f"{_fa(minutes // 60)} ساعت پیش"
    return f"{_fa(minutes // (24 * 60))} روز پیش"


def health_troubles(groups: Iterable[HealthGroup]) -> list[HealthItem]:
    """The lines that need a hand, the broken ones first."""
    items = [item for group in groups for item in group.items if item.tone in (ERR, WARN)]
    return sorted(items, key=lambda item: item.tone != ERR)


def health_card(groups: Sequence[HealthGroup]) -> StateCard:
    caption = "وضعیت پنل"
    troubles = health_troubles(groups)
    if troubles:
        return StateCard(troubles[0].tone, caption, f"{_fa(len(troubles))} مورد نیاز به رسیدگی", _named([item.label for item in troubles]))
    unknown = [item.label for group in groups for item in group.items if item.tone == NEUTRAL]
    if unknown:
        return StateCard(OK, caption, "مشکلی دیده نشد", f"بدون داده: {_named(unknown)}")
    return StateCard(OK, caption, "همه چیز سالم است", "بررسی همین الان")


def backup_card(backups: Sequence[Mapping[str, Any]], *, nightly: datetime | None, now: datetime) -> StateCard:
    """``nightly`` is the time of the nightly backup, None while it is off; the reader sees it on their own clock."""
    plan = "بکاپ خودکار خاموش" if nightly is None else f"خودکار، هر روز {_fa(f'{tehran_time(nightly):%H:%M}')}"
    newest = parse_moment(backups[0].get("created_at")) if backups else None
    if newest is None:
        return StateCard(WARN, "بکاپ", "هنوز بکاپی نیست", plan)
    tone = WARN if now - newest > BACKUP_STALE else OK
    return StateCard(tone, "آخرین بکاپ", ago(newest, now), f"{_fa(backups[0].get('size_human') or '')} · {plan}")


def restore_review_card(review: Mapping[str, Any]) -> StateCard:
    """After a restore: is the bot comparing, does it wait for the owner, or can it not see the panel?"""
    caption, held = "بعد از بازیابی", "تا پایان بررسی، فروش و کارهای خودکار متوقف است"
    questions = review.get("questions") or []
    if any(question.get("kind") == "panel" for question in questions):
        return StateCard(ERR, caption, "پنل قبلی نیست", held)
    if questions:
        return StateCard(WARN, caption, f"{_fa(len(questions))} مورد منتظر شماست", held)
    if review.get("panel_down"):
        return StateCard(ERR, caption, "پاسارگارد جواب نمی‌دهد", "اتصال که درست شود، بررسی خودش ادامه پیدا می‌کند")
    return StateCard(BUSY, caption, "در حال مقایسه با پنل", held)


def certificate_card(status: Mapping[str, Any], now: datetime) -> StateCard:
    caption, domain = "گواهی HTTPS", str(status.get("domain") or "")
    if status.get("running"):
        return StateCard(BUSY, caption, "در حال دریافت", domain)
    if not status.get("has_cert"):
        return StateCard(OFF, caption, "گرفته نشده", "دامنه را بنویسید و گواهی بگیرید")
    expires = parse_moment(status.get("expires_at"))
    left = expires - now if expires else None
    if status.get("expired") or (left is not None and left <= timedelta(0)):
        return StateCard(ERR, caption, "منقضی شده", domain)
    if not status.get("ssl_enabled"):
        return StateCard(WARN, caption, "منتظر فعال‌سازی", domain)
    if left is None:
        return StateCard(WARN, caption, "تاریخ پایان معلوم نیست", domain)
    if status.get("self_signed"):
        note = "موقت؛ مرورگر به آن هشدار می‌دهد"
    elif status.get("renew_error"):
        note = "تمدید خودکار انجام نشد"
    elif status.get("auto_renew"):
        note = "خودش تمدید می‌شود"
    else:
        note = "خودکار تمدید نمی‌شود"
    tone = WARN if left < CERT_WARN or status.get("renew_error") or status.get("self_signed") else OK
    days = f"{_fa(left.days)} روز مانده" if left.days else "کمتر از یک روز مانده"
    return StateCard(tone, caption, days, f"{domain} · {note}" if domain else note)


def bot_link_card(bot: Mapping[str, Any], panel: HealthItem, delivery: WebhookHealth | None = None) -> StateCard:
    """The bot's connection to Telegram, the messages Telegram delivers, and the panel's connection to PasarGuard."""
    caption = "ربات و پاسارگارد"
    username = str(bot.get("username") or "")
    name = f"@{username}" if username else ""
    if not bot.get("ok"):
        if panel.tone == ERR:
            return StateCard(ERR, caption, "هر دو قطع‌اند", panel.summary)
        return StateCard(ERR, caption, "ربات قطع است", str(bot.get("error") or ""))
    if panel.tone == ERR:
        return StateCard(ERR, caption, "پاسارگارد قطع است", panel.summary)
    if delivery and delivery.result in (DELIVERY_ERROR, RESTART_NEEDED):
        tone = ERR if delivery.result == DELIVERY_ERROR else WARN
        waiting = f" {delivery.pending_text} پیام در صف تلگرام است." if delivery.pending_updates else ""
        return StateCard(tone, caption, "پیام‌ها نمی‌رسند", delivery.text + waiting)
    if panel.tone == OK:
        return StateCard(OK, caption, "هر دو وصل‌اند", name)
    note = f"پاسارگارد: {panel.summary}"
    return StateCard(WARN if panel.tone == WARN else OK, caption, "ربات وصل است", f"{name} · {note}" if name else note)


def monitor_card(page: MonitorAdminPage, *, binary_configured: bool, now: datetime) -> StateCard:
    caption = "تست اتصال"
    if not binary_configured:
        return StateCard(WARN, caption, "هنوز آماده نیست", "هستهٔ Xray روی سرور نصب نشده")
    if not page.settings.enabled:
        return StateCard(OFF, caption, "خاموش", "" if page.settings.has_account else "اول کاربر تست را ثبت کنید")
    if page.stop_reason:
        return StateCard(WARN, caption, "متوقف شده", REASON_LABELS.get(page.stop_reason, ""))
    tested = [target for target in page.targets if target.test_enabled]
    known = [t for t in tested if t.health.status in (ConnectionStatus.HEALTHY, ConnectionStatus.DEGRADED, ConnectionStatus.DOWN)]
    if not known:
        return StateCard(BUSY, caption, "منتظر اولین نتیجه" if tested else "کانفیگی انتخاب نشده")
    times = [target.health.checked_at for target in known if target.health.checked_at]
    checked = ago(max(times), now) if times else ""
    troubled = [target for target in known if target.health.status != ConnectionStatus.HEALTHY]
    if not troubled:
        return StateCard(OK, caption, "همه سالم‌اند", " · ".join(part for part in (f"{_fa(len(known))} کانفیگ", checked) if part))
    tone = ERR if all(target.health.status == ConnectionStatus.DOWN for target in known) else WARN
    value = "همه قطع‌اند" if tone == ERR else f"{_fa(len(known) - len(troubled))} از {_fa(len(known))} سالم"
    return StateCard(tone, caption, value, " · ".join(part for part in (_named([t.public_name or t.config_name for t in troubled]), checked) if part))
