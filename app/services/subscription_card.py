"""What the status card of «اشتراک من» says: one headline, its colour, and the capacity bars.

The same card serves a representative (its package) and a sub-representative (its share). It only
reads what the page already loaded; prices and rules stay in ``reseller_package``.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.services.billing import GB
from app.services.date_display import format_date
from app.services.formatting import format_number
from app.services.hand_added import shown_total
from app.services.pg_admin_subscription import STATUS_ACTIVE, WARN_DAYS_BEFORE
from app.services.pg_overview import traffic_meter, users_meter
from app.services.representative_desk import OwnShare
from app.services.representative_shares import Share, total_of
from app.services.reseller_package import PackageOverview
from app.services.users_ops import days_until
from app.services.web_numbers import persian_display

_persian_number = persian_display(format_number)

_VOLUME = "حجم"
_BADGE_TONES = {"ok": "ok", "warn": "warn", "pending": "warn"}


@dataclass(frozen=True, slots=True)
class SubscriptionCard:
    # ``tone`` is a colour of the status card (docs/DESIGN_SYSTEM.md §6-4): ok, warn or err.
    tone: str
    caption: str
    headline: str
    status: str
    expires_at_iso: str | None = None
    # Label and meter of each bar; empty when the live usage is unknown.
    meters: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    # The capacity itself, shown in place of the bars while the panel does not answer.
    total: Share | None = None


def _period(overview: PackageOverview, now: datetime) -> tuple[str, str, str, str]:
    """Tone, caption, headline and status word of the package's time."""
    sub = overview.sub
    expires = datetime.fromisoformat(overview.expires_at_iso) if overview.expires_at_iso else None
    left = days_until(expires, now=now)
    if left == 0 or (sub is not None and sub.access_status != STATUS_ACTIVE):
        return "err", "وضعیت اشتراک", "تمام شده", "برای باز شدن فروش تمدید کنید"
    if left is None:
        return "ok", "مدت اشتراک", "بدون انقضا", "فعال"
    tone, status = ("warn", "رو به پایان") if left <= WARN_DAYS_BEFORE else ("ok", "فعال")
    return tone, "تا پایان اشتراک", f"{_persian_number(left)} روز", status


def package_card(overview: PackageOverview, now: datetime) -> SubscriptionCard:
    """The card of a representative that buys its own package."""
    tone, caption, headline, status = _period(overview, now)
    usage = overview.usage
    # The live use is the admin's own, so it is measured against the admin's own limit.
    total = shown_total(total_of(overview.sub), usage.limits if usage is not None else None)
    meters = [
        (_VOLUME, traffic_meter(usage.used_bytes, total.gb * GB)), ("کاربران", users_meter(usage.users, total.users)),
    ] if usage is not None else []
    return SubscriptionCard(tone, caption, headline, status, overview.expires_at_iso, meters, total)


def volume_left(card: SubscriptionCard) -> str:
    """The volume still in the package, as text; ``""`` while the panel has not said how much is used."""
    meter = next((meter for label, meter in card.meters if label == _VOLUME), None)
    if meter is None:
        return ""
    return f"{persian_display(str)(meter['remain_text'])} مانده" if meter["has_limit"] else "حجم نامحدود"


def share_card(share: OwnShare) -> SubscriptionCard:
    """The card of a sub-representative: how much of its share is still to sell."""
    card = share.card
    badge, status = card.status
    if card.share.gb:
        caption, headline = "مانده برای فروش", f"{_persian_number(card.unsold_gb)} گیگ"
    else:
        caption, headline = "حجم شما", "به‌اندازهٔ مصرف" if card.is_payg else "تعیین نشده"
    return SubscriptionCard(
        tone=_BADGE_TONES.get(badge, "err"), caption=caption, headline=headline, status=status,
        expires_at_iso=share.expires_at.isoformat() if share.expires_at else None,
        meters=[("حجم فروخته‌شده", traffic_meter(card.sold_gb * GB, card.share.gb * GB))] if card.share.gb else [],
    )


def share_lines(share: OwnShare) -> list[str]:
    """The same share as text, for the bot."""
    card = share.card
    users = f"{format_number(card.share.users)} نفر" if card.share.users else "نامحدود"
    lines = [
        f"وضعیت: <b>{card.status[1]}</b>",
        f"حجم شما: <b>{format_number(card.share.gb)} گیگ</b> · مانده برای فروش: <b>{format_number(card.unsold_gb)} گیگ</b>",
        f"سقف کاربر: <b>{users}</b>",
        f"پایان اشتراک: <b>{format_date(share.expires_at) if share.expires_at else 'بدون انقضا'}</b>",
    ]
    return lines + ([f"⚠️ {html.escape(card.refusal)}"] if card.refusal else [])
