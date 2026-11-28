"""The customer's service card as a Telegram rich message: a heading, the account line and a table.

It shows the same facts as the text card in ``formatting.service_card`` (status, traffic, expiry,
last online), split into the rows a customer actually looks for: used, left, total, expiry and
time left. A card that carries a panel error is not drawn rich: the text card explains the error
and the caller keeps it. Rich blocks are plain text that Telegram does not parse, so panel values
go in unescaped and can never become markup.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from aiogram.types import (
    InputRichBlockDetails,
    InputRichBlockFooter,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichMessage,
    RichBlockTableCell,
    RichTextBold,
    RichTextCode,
)

from app.services.formatting import (
    UNLIMITED_TRAFFIC_LABEL,
    expire_remaining_days,
    format_bytes,
    format_bytes_left,
    format_expire,
    hold_duration_from_info,
    is_on_hold_status,
    parse_expire,
    status_label,
)

TITLE_SIZE = 2
EMPTY_VALUE = "—"
DETAILS_SUMMARY = "جزئیات بیشتر"
EXPIRED_LABEL = "منقضی"
UNKNOWN_USAGE = "نامشخص"
STORED_NOTE = "🕒 حجم و انقضا از آخرین اطلاعات ذخیره‌شده ({at}) است و ممکن است به‌روز نباشد."


def build_service_card_rich(info: Mapping[str, Any], *, title: str) -> InputRichMessage | None:
    """The rich card for ``info``, or None when the text card must be shown instead."""
    if info.get("error_message"):
        return None
    username = str(info.get("username") or EMPTY_VALUE)
    blocks: list[Any] = [
        InputRichBlockSectionHeading(text=title, size=TITLE_SIZE),
        InputRichBlockParagraph(text=["👤 ", RichTextCode(text=username), "   ", status_label(info.get("status"))]),
        _table(_volume_rows(info) + _expire_rows(info)),
    ]
    online = info.get("online_at")
    if online:
        line = InputRichBlockParagraph(text=f"⏱ آخرین آنلاین: {format_expire(online)}")
        blocks.append(InputRichBlockDetails(summary=DETAILS_SUMMARY, blocks=[line]))
    stored_at = parse_expire(info.get("stored_at"))
    if stored_at is not None:
        at = stored_at.astimezone().strftime("%Y/%m/%d %H:%M")
        blocks.append(InputRichBlockFooter(text=STORED_NOTE.format(at=at)))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


def _volume_rows(info: Mapping[str, Any]) -> list[tuple[str, str]]:
    used = info.get("used_traffic")
    if "data_limit" not in info or used is None:
        return _stored_volume_rows(info)
    limit = info.get("data_limit")
    has_limit = _is_positive(limit)
    rows = [("مصرف‌شده", format_bytes(used))]
    if has_limit:
        rows.append(("باقی‌مانده", format_bytes_left(used, limit)))
    rows.append(("حجم کل", format_bytes(limit) if has_limit else UNLIMITED_TRAFFIC_LABEL))
    return rows


def _stored_volume_rows(info: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Live usage is unknown; the saved total is still worth showing."""
    limit = info.get("stored_data_limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        return [("حجم", EMPTY_VALUE)]
    total = UNLIMITED_TRAFFIC_LABEL if limit == 0 else format_bytes(limit)
    return [("مصرف‌شده", UNKNOWN_USAGE), ("حجم کل", total)]


def _expire_rows(info: Mapping[str, Any]) -> list[tuple[str, str]]:
    status = info.get("status")
    if not ("expire" in info or "expire_date" in info or is_on_hold_status(status)):
        return [("انقضا", EMPTY_VALUE)]
    raw = info.get("expire") if "expire" in info else info.get("expire_date")
    duration = hold_duration_from_info(info)
    expires_at = parse_expire(raw)
    expiry = expires_at.astimezone().strftime("%Y/%m/%d %H:%M") if expires_at else format_expire(
        raw, status=status, expire_duration=duration
    )
    rows = [("انقضا", expiry)]
    left = _time_left(expires_at) if expires_at else _pending_left(raw, status=status, duration=duration)
    if left:
        rows.append(("زمان مانده", left))
    return rows


def _time_left(expires_at: datetime) -> str:
    """Days and hours, as the text card counts them, so both cards agree."""
    remaining = expires_at - datetime.now(timezone.utc)
    if remaining.total_seconds() <= 0:
        return EXPIRED_LABEL
    return f"{remaining.days} روز و {remaining.seconds // 3600} ساعت"


def _pending_left(raw: Any, *, status: Any, duration: int | None) -> str | None:
    """A service waiting for its first connection counts its whole duration; unlimited shows none."""
    days = expire_remaining_days(raw, status=status, expire_duration=duration)
    return f"{days} روز" if days else None


def _is_positive(value: Any) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _table(rows: list[tuple[str, str]]) -> InputRichBlockTable:
    cells = [
        [
            RichBlockTableCell(text=label, align="right", valign="middle"),
            RichBlockTableCell(text=RichTextBold(text=value or EMPTY_VALUE), align="left", valign="middle"),
        ]
        for label, value in rows
    ]
    return InputRichBlockTable(cells=cells, is_striped=True, is_compact=True)
