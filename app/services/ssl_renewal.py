"""Keep the panel's Let's Encrypt certificate valid without anyone touching the server.

The panel serves a copy of the certificate from ``data/certs``. certbot's own timer cannot renew
that lineage (the HTTP-01 helper on port 80 runs only while the panel issues a certificate), and a
lineage renewed some other way is never copied back. This module renews through the panel's own
issue path when the copy is close to expiry, first picking up a lineage that was already renewed,
and records each attempt so the panel and the expiry alert can show it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.ssl_certs import (
    certificate_expiry,
    claim_job,
    enable_https,
    is_valid_domain,
    issue_or_renew,
    normalize_domain,
    read_meta,
    refresh_live_copy,
    release_job,
    separate_miniapp_domain,
    write_meta,
)

logger = logging.getLogger(__name__)

RENEW_BEFORE = timedelta(days=30)
# A lineage counts as renewed elsewhere when it expires at least this much later than our copy.
NEWER_LINEAGE_MARGIN = timedelta(days=1)
MANAGED_MODE = "letsencrypt"

SKIPPED = "skipped"
REFRESHED = "refreshed"
RENEWED = "renewed"
FAILED = "failed"


@dataclass(frozen=True, slots=True)
class RenewalOutcome:
    status: str
    expires_at: datetime | None = None
    error: str = ""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_expiry(raw: Any) -> datetime | None:
    """A stored ISO expiry as an aware datetime; None when missing or unreadable."""
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def days_left(expires_at: datetime | None, now: datetime) -> int | None:
    if expires_at is None:
        return None
    return (expires_at - now).days


def managed_domain(meta: dict[str, Any]) -> str:
    """The domain of a Let's Encrypt certificate this panel renews itself, or empty."""
    if meta.get("self_signed") or (meta.get("mode") or "").strip().lower() != MANAGED_MODE:
        return ""
    if not meta.get("ssl_enabled") or "@" not in str(meta.get("email") or ""):
        return ""
    domain = normalize_domain(meta.get("domain") or meta.get("host") or "")
    return domain if is_valid_domain(domain) else ""


def renewal_due(expires_at: datetime | None, now: datetime) -> bool:
    """Renew when the expiry is unknown or within ``RENEW_BEFORE``."""
    return expires_at is None or expires_at - now <= RENEW_BEFORE


def _record(*, expires_at: datetime | None, error: str, renewed_at: datetime | None, now: datetime) -> None:
    meta = read_meta()
    meta["renew_checked_at"] = now.isoformat()
    meta["renew_error"] = error or None
    if expires_at is not None:
        meta["expires_at"] = expires_at.isoformat()
    if renewed_at is not None:
        meta["renewed_at"] = renewed_at.isoformat()
    write_meta(meta)


def _pick_up_newer_lineage(domain: str, current: datetime | None) -> datetime | None:
    """Copy a lineage renewed outside the panel; its expiry when it is newer than ours."""
    if not refresh_live_copy(domain):
        return None
    copied = certificate_expiry()
    if copied is None or (current is not None and copied < current + NEWER_LINEAGE_MARGIN):
        return None
    return copied


def _renew(domain: str, meta: dict[str, Any], current: datetime | None, now: datetime) -> RenewalOutcome:
    newer = _pick_up_newer_lineage(domain, current)
    if newer is not None:
        enabled = enable_https(restart=True)
        _record(expires_at=newer, error="" if enabled.get("ok") else str(enabled.get("error") or ""),
                renewed_at=now, now=now)
        return RenewalOutcome(REFRESHED, newer)
    result = issue_or_renew(
        domain=domain, email=str(meta.get("email") or ""), enable=True, restart=True,
        miniapp_domain=separate_miniapp_domain(meta),
    )
    if result.get("ok"):
        renewed = certificate_expiry()
        _record(expires_at=renewed, error="", renewed_at=now, now=now)
        return RenewalOutcome(RENEWED, renewed)
    # The certbot output stays in meta.last_error for the panel; the alert gets a short reason.
    error = "تمدید خودکار گواهی ناموفق بود؛ پورت ۸۰ و DNS دامنه را بررسی کنید."
    _record(expires_at=current, error=error, renewed_at=None, now=now)
    return RenewalOutcome(FAILED, current, error)


def renew_if_due(*, now: datetime | None = None) -> RenewalOutcome:
    """Renew the panel certificate when it is close to expiry. Blocking: run it in a thread."""
    now = now or _utcnow()
    meta = read_meta()
    domain = managed_domain(meta)
    if not domain:
        return RenewalOutcome(SKIPPED)
    current = certificate_expiry() or parse_expiry(meta.get("expires_at"))
    if not renewal_due(current, now):
        if current is not None and parse_expiry(meta.get("expires_at")) != current:
            _record(expires_at=current, error="", renewed_at=None, now=now)
        return RenewalOutcome(SKIPPED, current)
    if not claim_job():
        return RenewalOutcome(SKIPPED, current)
    try:
        return _renew(domain, meta, current, now)
    except Exception as exc:  # noqa: BLE001 - recorded for the alert; the next run tries again
        logger.warning("certificate renewal failed", exc_info=True)
        _record(expires_at=current, error="تمدید خودکار گواهی با خطا متوقف شد.", renewed_at=None, now=now)
        return RenewalOutcome(FAILED, current, str(type(exc).__name__))
    finally:
        release_job()
