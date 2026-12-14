"""The customer's service card as a Telegram rich message: a heading, the account line and a table.

It shows the same facts as the text card in ``formatting.service_card`` (status, traffic, expiry,
last online), split into the rows a customer actually looks for: used, left, total, expiry and
time left, with the connection details (``service_connection_info``) folded below. A card that carries a panel error is not drawn rich: the text card explains the error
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
    InputRichMessage,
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
from app.services.bot_text_render import RichPiece, text_rich
from app.services.rich_report import EMPTY_VALUE, CopyItem, copy_button_rows, key_value_table
from app.services.date_display import format_date
from app.services.numbers import to_fa_digits
from app.services.service_connection_info import CLIENT, FIRST_CONNECTED, ONLINE, SUB_UPDATED, connection_rows

TITLE_SIZE = 2
SERVICE_NAME_COPY_LABEL = "نام سرویس"
EXPIRED_LABEL = "منقضی"
UNKNOWN_USAGE = "نامشخص"
STORED_NOTE = "🕒 حجم و انقضا از آخرین اطلاعات ذخیره‌شده ({at}) است و ممکن است به‌روز نباشد."

# The editable label of each connection row in the details block.
DETAIL_LABELS = {
    ONLINE: "service_card_label_last_online",
    SUB_UPDATED: "service_card_label_sub_updated",
    CLIENT: "service_card_label_client",
    FIRST_CONNECTED: "service_card_label_first_connected",
}

Label = str | list[RichPiece]


def build_service_card_rich(
    info: Mapping[str, Any], *, ui: dict[str, str], title: str | None = None
) -> InputRichMessage | None:
    """The rich card for ``info``, or None when the text card must be shown instead.

    The title and row labels are the shop's editable texts (``bot_texts.SERVICE_CARD``); ``title`` replaces the
    title for a card that is not the customer's own service (the admin's PasarGuard user card, an action result).
    """
    if info.get("error_message"):
        return None
    labels = _Labels(ui)
    username = str(info.get("username") or EMPTY_VALUE)
    own_name = str(info.get("display_name") or "").strip()
    blocks: list[Any] = [
        InputRichBlockSectionHeading(text=title or labels("service_card_title"), size=TITLE_SIZE),
        *([InputRichBlockParagraph(text=["📝 ", RichTextBold(text=own_name)])] if own_name else []),
        InputRichBlockParagraph(text=["👤 ", RichTextCode(text=username), "   ", status_label(info.get("status"))]),
        key_value_table(_volume_rows(info, labels) + _expire_rows(info, labels)),
        *copy_button_rows([CopyItem(SERVICE_NAME_COPY_LABEL, username)]),
    ]
    details = [
        InputRichBlockParagraph(text=_followed_by(labels(DETAIL_LABELS[row.key]), f": {row.value}"))
        for row in connection_rows(info)
    ]
    if details:
        blocks.append(InputRichBlockDetails(summary=labels("service_card_details"), blocks=details))
    stored_at = parse_expire(info.get("stored_at"))
    if stored_at is not None:
        at = format_date(stored_at, with_time=True)
        blocks.append(InputRichBlockFooter(text=STORED_NOTE.format(at=to_fa_digits(at))))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)


class _Labels:
    """The card's editable texts as rich pieces, each read once per card."""

    def __init__(self, ui: dict[str, str]) -> None:
        self._ui = ui
        self._cache: dict[str, Label] = {}

    def __call__(self, key: str) -> Label:
        """Plain text when there is no premium emoji, so an unedited card is exactly the old one."""
        if key not in self._cache:
            pieces = text_rich(self._ui, key)
            self._cache[key] = pieces[0] if len(pieces) == 1 and isinstance(pieces[0], str) else pieces
        return self._cache[key]


def _followed_by(label: Label, tail: str) -> Label:
    return f"{label}{tail}" if isinstance(label, str) else [*label, tail]


def _volume_rows(info: Mapping[str, Any], labels: _Labels) -> list[tuple[Label, str]]:
    used = info.get("used_traffic")
    if "data_limit" not in info or used is None:
        return _stored_volume_rows(info, labels)
    limit = info.get("data_limit")
    has_limit = _is_positive(limit)
    rows: list[tuple[Label, str]] = [(labels("service_card_label_used"), format_bytes(used))]
    if has_limit:
        rows.append((labels("service_card_label_left"), format_bytes_left(used, limit)))
    rows.append((labels("service_card_label_total"), format_bytes(limit) if has_limit else UNLIMITED_TRAFFIC_LABEL))
    return rows


def _stored_volume_rows(info: Mapping[str, Any], labels: _Labels) -> list[tuple[Label, str]]:
    """Live usage is unknown; the saved total is still worth showing."""
    limit = info.get("stored_data_limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        return [(labels("service_card_label_volume"), EMPTY_VALUE)]
    total = UNLIMITED_TRAFFIC_LABEL if limit == 0 else format_bytes(limit)
    return [(labels("service_card_label_used"), UNKNOWN_USAGE), (labels("service_card_label_total"), total)]


def _expire_rows(info: Mapping[str, Any], labels: _Labels) -> list[tuple[Label, str]]:
    status = info.get("status")
    expiry_label = labels("service_card_label_expiry")
    if not ("expire" in info or "expire_date" in info or is_on_hold_status(status)):
        return [(expiry_label, EMPTY_VALUE)]
    raw = info.get("expire") if "expire" in info else info.get("expire_date")
    duration = hold_duration_from_info(info)
    expires_at = parse_expire(raw)
    expiry = format_date(expires_at, with_time=True) if expires_at else format_expire(
        raw, status=status, expire_duration=duration
    )
    rows: list[tuple[Label, str]] = [(expiry_label, expiry)]
    left = _time_left(expires_at) if expires_at else _pending_left(raw, status=status, duration=duration)
    if left:
        rows.append((labels("service_card_label_time_left"), left))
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
