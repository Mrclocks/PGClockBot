"""Rich Telegram text for settings: staff HTML, formatting applied in Telegram and premium emoji.

Web edits store plain/HTML strings. Bot edits may pack text+entities as JSON. Both are sent as HTML:
``rich_setting_html`` turns either form into the HTML Telegram accepts.

Button labels (``btn_*``) pack custom-emoji entities so keyboards can set Bot API
``icon_custom_emoji_id`` (premium icon before the button text).
"""

from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Sequence

from aiogram.types import MessageEntity, RichTextCustomEmoji, User

from app.services.bot_texts import BOT_TEXT_KEYS
from app.services.customer_notice_texts import NOTICE_TEXT_KEYS
from app.services.message_html import entities_html, formatting_entities, html_visible_text
from app.services.telegram_html import normalize_telegram_html, sendable_html

logger = logging.getLogger(__name__)

_PACK_VERSION = 1
_RICH_PREFIX = "\x1eRICH1:"  # unlikely in normal settings HTML


def entities_to_json(entities: Sequence[MessageEntity] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in entities or []:
        typ = e.type
        typ_s = typ.value if hasattr(typ, "value") else str(typ)
        row: dict[str, Any] = {
            "type": typ_s,
            "offset": int(e.offset),
            "length": int(e.length),
        }
        if e.url:
            row["url"] = e.url
        if e.user and getattr(e.user, "id", None) is not None:
            row["user"] = {"id": int(e.user.id)}
        if e.language:
            row["language"] = e.language
        if e.custom_emoji_id:
            row["custom_emoji_id"] = str(e.custom_emoji_id)
        if e.unix_time is not None:
            row["unix_time"] = int(e.unix_time.timestamp() if isinstance(e.unix_time, datetime) else e.unix_time)
            row["date_time_format"] = e.date_time_format
        out.append(row)
    return out


def json_to_entities(rows: list[dict[str, Any]] | None) -> list[MessageEntity]:
    out: list[MessageEntity] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            kwargs: dict[str, Any] = {
                "type": str(row.get("type") or "italic"),
                "offset": int(row["offset"]),
                "length": int(row["length"]),
            }
            if row.get("url"):
                kwargs["url"] = str(row["url"])
            if row.get("language"):
                kwargs["language"] = str(row["language"])
            if row.get("custom_emoji_id"):
                kwargs["custom_emoji_id"] = str(row["custom_emoji_id"])
            if row.get("unix_time") is not None:
                kwargs.update(unix_time=int(row["unix_time"]), date_time_format=row.get("date_time_format"))
            if isinstance(row.get("user"), dict):
                # Only the id is stored; the link to the person needs nothing else.
                kwargs["user"] = User(id=int(row["user"]["id"]), is_bot=False, first_name="")
            out.append(MessageEntity(**kwargs))
        except Exception:
            logger.debug("skip bad entity row %r", row, exc_info=True)
    return out


def pack_rich_text(text: str, entities: Sequence[MessageEntity] | None = None) -> str:
    """Serialize text + entities for Setting.value. No entities → plain text."""
    body = text or ""
    ent = entities_to_json(entities)
    if not ent:
        return body
    payload = json.dumps(
        {"v": _PACK_VERSION, "text": body, "entities": ent},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return _RICH_PREFIX + payload


def unpack_rich_text(raw: str | None) -> tuple[str, list[MessageEntity] | None]:
    """Return (text, entities_or_None). Plain/HTML strings → entities None."""
    s = raw if raw is not None else ""
    if not s.startswith(_RICH_PREFIX):
        return s, None
    try:
        data = json.loads(s[len(_RICH_PREFIX) :])
        if not isinstance(data, dict) or int(data.get("v") or 0) != _PACK_VERSION:
            return s, None
        text = str(data.get("text") or "")
        ents = json_to_entities(data.get("entities") or [])
        return text, ents or None
    except Exception:
        logger.debug("rich unpack failed", exc_info=True)
        return s, None


def rich_plain_text(raw: str | None) -> str:
    """Display/edit surface for web textarea (entities stripped to plain text)."""
    text, _ = unpack_rich_text(raw)
    return text


def visible_text(raw: str | None) -> str:
    """What a setting text looks like on screen, as plain text for non-Telegram clients."""
    return html_visible_text(rich_setting_html(raw)).strip()


class _RichPieces(HTMLParser):
    """Splits a Telegram-HTML template into plain text and premium emoji; every other tag is dropped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pieces: list[str | RichTextCustomEmoji] = []
        self._emoji_id: str | None = None
        self._emoji_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self._add("\n")
        elif tag == "tg-emoji":
            self._emoji_id = dict(attrs).get("emoji-id") or None
            self._emoji_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag != "tg-emoji" or self._emoji_id is None:
            return
        fallback = "".join(self._emoji_text)
        if self._emoji_id.isdigit() and fallback:
            self.pieces.append(RichTextCustomEmoji(custom_emoji_id=self._emoji_id, alternative_text=fallback))
        else:
            self._add(fallback)
        self._emoji_id = None

    def handle_data(self, data: str) -> None:
        if self._emoji_id is not None:
            self._emoji_text.append(data)
        else:
            self._add(data)

    def _add(self, text: str) -> None:
        if self.pieces and isinstance(self.pieces[-1], str):
            self.pieces[-1] += text
        elif text:
            self.pieces.append(text)


def html_rich_pieces(template: str) -> list[str | RichTextCustomEmoji]:
    """A Telegram-HTML template as rich-message pieces: its text (tags dropped) and its premium emoji.

    Placeholders stay in the text pieces, so the caller fills them with plain values afterwards and a
    value can never become a tag.
    """
    parser = _RichPieces()
    parser.feed(template or "")
    parser.close()
    pieces = parser.pieces
    if pieces and isinstance(pieces[0], str):
        pieces[0] = pieces[0].lstrip()
    if pieces and isinstance(pieces[-1], str):
        pieces[-1] = pieces[-1].rstrip()
    return [piece for piece in pieces if piece != ""]


def content_fingerprint(raw: str | None) -> str:
    """Stable hash of visible rules text (ignores entity packing wrapper)."""
    import hashlib

    text, _ = unpack_rich_text(raw)
    normalized = (text or "").replace("\r\n", "\n").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def utf16_len(s: str) -> int:
    """Telegram entity offsets are UTF-16 code units."""
    return len((s or "").encode("utf-16-le")) // 2


def clone_entity(e: MessageEntity, *, offset: int | None = None) -> MessageEntity:
    return MessageEntity(
        type=e.type,
        offset=int(e.offset if offset is None else offset),
        length=int(e.length),
        url=e.url,
        user=e.user,
        language=e.language,
        custom_emoji_id=e.custom_emoji_id,
    )


def _utf16_slice(text: str, start: int, end: int) -> str:
    """Slice ``text`` by UTF-16 code-unit offsets (Telegram entity space)."""
    if not text or start >= end:
        return ""
    buf = (text or "").encode("utf-16-le")
    return buf[start * 2 : end * 2].decode("utf-16-le", errors="ignore")


def _entity_type_str(e: MessageEntity) -> str:
    typ = e.type
    return typ.value if hasattr(typ, "value") else str(typ)


def first_custom_emoji_id(entities: Sequence[MessageEntity] | None) -> str | None:
    for e in entities or []:
        if _entity_type_str(e) == "custom_emoji" and e.custom_emoji_id:
            return str(e.custom_emoji_id)
    return None


def custom_emoji_html(
    text: str, entities: Sequence[MessageEntity] | None, *, start: int = 0, end: int | None = None
) -> str:
    """HTML for ``text`` between UTF-16 offsets ``start`` and ``end``: escaped, premium emoji as ``<tg-emoji>``.

    Only custom emoji are kept; other entities (bold, links, …) become plain text.
    """
    body = text or ""
    total = utf16_len(body)
    end = total if end is None else max(start, min(end, total))
    spans = sorted(
        (int(e.offset), int(e.offset) + int(e.length), str(e.custom_emoji_id))
        for e in entities or []
        if _entity_type_str(e) == "custom_emoji" and e.custom_emoji_id and int(e.length) > 0
    )
    parts: list[str] = []
    cursor = start
    for span_start, span_end, emoji_id in spans:
        if span_start < cursor or span_end > end:
            continue
        parts.append(html.escape(_utf16_slice(body, cursor, span_start), quote=False))
        glyph = html.escape(_utf16_slice(body, span_start, span_end), quote=False)
        parts.append(f'<tg-emoji emoji-id="{html.escape(emoji_id)}">{glyph}</tg-emoji>')
        cursor = span_end
    parts.append(html.escape(_utf16_slice(body, cursor, end), quote=False))
    return "".join(parts)


# A leading run of emoji/symbols stays outside <b>, as menu headings and invoice rows always rendered it.
_ICON_PREFIX_RE = re.compile(r"^([^\w\s]+(?:\s+[^\w\s]+)*)\s+(\S.*)$", re.S)


def icon_heading_html(raw: str | None, *, suffix: str = "") -> str:
    """A one-line setting as «🛠 <b>words</b>»: escaped, premium emoji as ``<tg-emoji>``.

    ``suffix`` is HTML the caller already escaped, added at the end of the bold words (such as «:»).
    """
    text, entities = unpack_rich_text(raw)
    lead = utf16_len(text[: len(text) - len(text.lstrip())])
    stripped = text.strip()
    end = lead + utf16_len(stripped)
    match = _ICON_PREFIX_RE.match(stripped)
    if match is None:
        return f"<b>{custom_emoji_html(text, entities, start=lead, end=end)}{suffix}</b>"
    icon_end = lead + utf16_len(stripped[: match.end(1)])
    words_start = lead + utf16_len(stripped[: match.start(2)])
    icon = custom_emoji_html(text, entities, start=lead, end=icon_end)
    words = custom_emoji_html(text, entities, start=words_start, end=end)
    return f"{icon} <b>{words}{suffix}</b>"


def rich_setting_html(raw: str | None) -> str:
    """A stored text as HTML Telegram accepts: its formatting, premium emoji and typed tags included.

    These settings are the staff's own HTML templates, filled later by ``render_message_template``, which
    escapes values. Filling after the conversion keeps a value inside the formatting around its placeholder.
    """
    text, entities = unpack_rich_text(raw)
    return sendable_html(entities_html(text, entities))


def append_rich_setting(text: str, raw: str | None, *, separator: str = "\n\n") -> str:
    """An outbound HTML message followed by a stored text; unchanged when that text is blank."""
    extra = rich_setting_html(raw).strip()
    return f"{text}{separator}{extra}" if extra else text


def premium_text_from_message(
    text: str | None, entities: Sequence[MessageEntity] | None, *, limit: int | None = None
) -> tuple[str, str | None]:
    """A bot message's text as stored (stripped, cut to ``limit`` characters) and its packed premium emoji.

    The second value is None when no premium emoji survives the strip and cut. Other entities
    (bold, links, ...) are not kept: the text is shown inside the bot's own HTML.
    """
    raw = text or ""
    plain = raw.strip()
    if limit is not None:
        plain = plain[:limit].rstrip()
    lead = utf16_len(raw) - utf16_len(raw.lstrip())
    size = utf16_len(plain)
    kept = [
        clone_entity(e, offset=int(e.offset) - lead)
        for e in entities or []
        if _entity_type_str(e) == "custom_emoji" and e.custom_emoji_id
        and int(e.offset) >= lead and int(e.offset) - lead + int(e.length) <= size
    ]
    return plain, (pack_rich_text(plain, kept) if kept else None)


def premium_text_html(plain: str | None, packed: str | None, *, end: int | None = None) -> str:
    """HTML of ``plain`` with the premium emoji of ``packed`` while its text is still ``plain``.

    ``end`` cuts the text at that many characters. Without a matching ``packed`` the text is escaped.
    """
    body = plain or ""
    shown = body if end is None else body[:end]
    if packed:
        text, entities = unpack_rich_text(packed)
        if entities and text == body:
            return custom_emoji_html(text, entities, end=utf16_len(shown))
    return html.escape(shown, quote=False)


def strip_custom_emoji_spans(
    text: str, entities: Sequence[MessageEntity] | None
) -> str:
    """Remove custom-emoji glyphs so the icon is not duplicated in button text."""
    body = text or ""
    spans = [
        (int(e.offset), int(e.offset) + int(e.length))
        for e in entities or []
        if _entity_type_str(e) == "custom_emoji" and int(e.length) > 0
    ]
    if not spans:
        return body
    spans.sort()
    parts: list[str] = []
    cursor = 0
    total = utf16_len(body)
    for start, end in spans:
        start = max(0, min(start, total))
        end = max(start, min(end, total))
        if start > cursor:
            parts.append(_utf16_slice(body, cursor, start))
        cursor = max(cursor, end)
    if cursor < total:
        parts.append(_utf16_slice(body, cursor, total))
    # Collapse leftover double spaces from removed leading icons.
    return " ".join("".join(parts).split())


def is_button_label_key(key: str | None) -> bool:
    """Editable keyboard label settings (not btn_style_* color overrides)."""
    k = str(key or "")
    return k.startswith("btn_") and not k.startswith("btn_style_")


# Reply-action → btn_* setting key (icons look up via the same labels).
_ACTION_TO_BTN_KEY: dict[str, str] = {
    "home": "btn_menu_home",
    "referral": "btn_referral",
    "loy_referral": "btn_referral",
    "topup_card": "btn_pay_card",
    "topup_gateway": "btn_pay_gateway",
    "topup_psp": "btn_pay_psp",
    "topup_bbc": "btn_pay_bbc",
    "topup_cardpay": "btn_pay_cardpay",
    "topup_crypto": "btn_pay_crypto",
    "svc_renew": "btn_renew",
    "svc_link": "btn_sub_link",
    "svc_guide": "btn_guides",
    "res_preview": "btn_adm_preview",
}


def btn_setting_key_for_action(action: str | None) -> str | None:
    a = (action or "").strip()
    if not a:
        return None
    return _ACTION_TO_BTN_KEY.get(a) or f"btn_{a}"


def button_icon_custom_emoji_id(raw: str | None) -> str | None:
    """First packed custom_emoji id for Bot API icon_custom_emoji_id."""
    _, ents = unpack_rich_text(raw)
    return first_custom_emoji_id(ents)


def button_display_text(raw: str | None) -> str:
    """Plain button label: unpack + strip custom-emoji glyphs used as the icon."""
    text, ents = unpack_rich_text(raw)
    if ents and first_custom_emoji_id(ents):
        text = strip_custom_emoji_spans(text, ents)
    return text or ""


def button_icon_from_ui(
    ui: dict | None, *, label_key: str | None = None, action: str | None = None
) -> str | None:
    if not ui:
        return None
    key = label_key or btn_setting_key_for_action(action)
    if not key:
        return None
    return button_icon_custom_emoji_id(ui.get(key))


# Terms gates (kept as a named subset for existing tests / call sites).
TERMS_RICH_KEYS = frozenset(
    {
        "terms_entry_text",
        "terms_buy_user_text",
        "terms_buy_reseller_text",
        "terms_entry_btn",
        "terms_buy_user_btn",
        "terms_buy_reseller_btn",
    }
)

# Connection status texts: rendered by connection_status_ui.monitor_text, premium emoji included.
CONNECTION_STATUS_RICH_KEYS = frozenset(
    {
        "connection_status_title",
        "connection_status_empty",
        "connection_status_error",
        "connection_status_admin_title",
        "connection_status_account_prompt",
        "connection_status_name_prompt",
        "connection_status_order_prompt",
    }
)

# HTML message templates (placeholders filled by message_variables) whose bot edit keeps premium
# emoji as <tg-emoji> tags in the stored HTML instead of a packed value.
HTML_TEMPLATE_EMOJI_KEYS = frozenset(
    {"user_alert_time_text", "user_alert_traffic_text", "first_connect_text", *NOTICE_TEXT_KEYS}
)

# Message bodies packed with their entities when edited in the bot. Button labels use icon_custom_emoji_id
# separately (see is_button_label_key) — do not put btn_* here except legacy terms btns.
MESSAGE_RICH_KEYS = frozenset(
    {
        "welcome_text",
        "shop_title",
        "guide_text",
        "faq_text",
        "empty_services_text",
        "shop_empty_text",
        "purchase_success_text",
        "delivery_title",
        "wallet_success_title",
        "wallet_success_text",
        "payment_ok_title",
        "support_text",
        "referral_text",
        "referral_required_text",
        "entry_approval_phone_text",
        "entry_approval_pending_text",
        "entry_approval_approved_text",
        "entry_approval_rejected_text",
        "force_join_msg",
        "qr_caption",
        "payment_reject_text",
        "card_pay_text",
        "gateway_pay_text",
        "crypto_pay_text",
        "psp_pay_text",
        "bbc_pay_text",
        "cardpay_pay_text",
        "card_auto_hint_text",
        "shop_maintenance_text",
        "admin_daily_report_template",
        "stars_title",
        "stars_description",
        *TERMS_RICH_KEYS,
        *CONNECTION_STATUS_RICH_KEYS,
        *BOT_TEXT_KEYS,
    }
)


# Settings whose text is the staff's own Telegram HTML, sent as a message of its own: bold, links and
# quotes work in them. Titles, button labels and the fixed bot texts stay plain words.
HTML_TEXT_KEYS = frozenset(
    {
        *HTML_TEMPLATE_EMOJI_KEYS,
        *(key for key in CONNECTION_STATUS_RICH_KEYS if not key.endswith("_title")),
        "welcome_text",
        "guide_text",
        "faq_text",
        "empty_services_text",
        "shop_empty_text",
        "purchase_success_text",
        "wallet_success_text",
        "support_text",
        "referral_text",
        "referral_required_text",
        "entry_approval_phone_text",
        "entry_approval_pending_text",
        "entry_approval_approved_text",
        "entry_approval_rejected_text",
        "force_join_msg",
        "qr_caption",
        "payment_reject_text",
        "card_pay_text",
        "gateway_pay_text",
        "crypto_pay_text",
        "psp_pay_text",
        "bbc_pay_text",
        "cardpay_pay_text",
        "card_auto_hint_text",
        "shop_maintenance_text",
        "admin_daily_report_template",
        "terms_entry_text",
        "terms_buy_user_text",
        "terms_buy_reseller_text",
    }
)


def check_html_text(raw: str | None) -> None:
    """Refuse a stored form whose tags Telegram would reject; ``ValueError`` says what to correct."""
    text, entities = unpack_rich_text(raw)
    normalize_telegram_html(entities_html(text, entities, strict=True))


def is_message_rich_key(key: str | None) -> bool:
    return bool(key) and str(key) in MESSAGE_RICH_KEYS


def keeps_premium_emoji(key: str | None) -> bool:
    """Whether a bot edit of this setting keeps the premium emoji of the message (for the edit hint)."""
    return is_message_rich_key(key) or str(key or "") in HTML_TEMPLATE_EMOJI_KEYS


def pack_setting_from_message(key: str, message: Any) -> str:
    """The stored form of a setting edited in the bot; its formatting and premium emoji are kept.

    ``ValueError`` carries the message to show when a message text holds tags Telegram would refuse.
    """
    text = getattr(message, "text", None) or ""
    entities = getattr(message, "entities", None)
    if key in HTML_TEMPLATE_EMOJI_KEYS:
        return normalize_telegram_html(entities_html(text, entities, strict=True)).strip()
    if is_message_rich_key(key):
        packed = pack_rich_text(text, formatting_entities(entities))
        if key in HTML_TEXT_KEYS:
            check_html_text(packed)
        return packed
    if is_button_label_key(key) and first_custom_emoji_id(entities):
        return pack_rich_text(text, entities)
    return (text or "").strip()


# Menu titles and captions edited in the bot may carry premium emoji too (see screen_titles).
SCREEN_TEXT_KEY_PREFIXES = ("screen_title_", "screen_caption_")


def _is_web_rich_key(key: str) -> bool:
    return is_button_label_key(key) or str(key or "").startswith(SCREEN_TEXT_KEY_PREFIXES)


def _iter_rich_web_keys(values: dict) -> list[str]:
    keys = set(MESSAGE_RICH_KEYS)
    for k in values:
        if _is_web_rich_key(k):
            keys.add(k)
    return sorted(keys)


def web_setting_text(key: str, raw: str | None) -> str:
    """What the web form shows for a stored text.

    A message text formatted in the bot is shown with its tags, so changing a word there keeps the bold words
    and premium emoji around it; titles, button labels and fixed bot texts take no tags and are shown as words.
    """
    if key in HTML_TEXT_KEYS and unpack_rich_text(raw)[1]:
        return rich_setting_html(raw)
    return rich_plain_text(raw)


def is_same_web_text(key: str, raw: str | None, submitted: str | None) -> bool:
    """Whether a submitted form still holds what it showed (a browser sends CRLF line ends)."""
    return _form_lines(web_setting_text(key, raw)).strip() == _form_lines(submitted).strip()


def _form_lines(value: str | None) -> str:
    return (value or "").replace("\r\n", "\n")


def prepare_settings_values_for_web(values: dict) -> dict:
    """The stored rich texts as the web form shows them, see ``web_setting_text``."""
    out = dict(values)
    for key in _iter_rich_web_keys(out):
        if key in out:
            out[key] = web_setting_text(key, out.get(key))
    return out


def merge_rich_settings_on_save(existing: dict, payload: dict) -> dict:
    """Keep the stored form, with its formatting and premium emoji, of every text the form did not change."""
    keys = set(MESSAGE_RICH_KEYS)
    for k in list(payload.keys()) + list(existing.keys()):
        if _is_web_rich_key(k):
            keys.add(k)
    for key in keys:
        if key not in payload:
            continue
        old_raw = existing.get(key)
        if old_raw is not None and is_same_web_text(key, old_raw, payload[key]):
            payload[key] = old_raw
        else:
            payload[key] = _form_lines(payload[key])
    return payload


def outbound_setting_text(
    raw: str | None,
    *,
    title: str | None = None,
    title_raw: str | None = None,
    domain: str | None = None,
    append: str | None = None,
    **template_kwargs: Any,
) -> tuple[str, dict[str, Any]]:
    """The Telegram HTML of a stored text under its title, and the send arguments it needs.

    ``title_raw`` is a stored title (e.g. ``shop_title``) whose premium emoji stay; ``title`` and ``append``
    are HTML from the caller. Placeholder values are escaped. The text is always HTML, the parse mode every
    bot of the project uses by default, so the arguments are empty.
    """
    # Lazy imports: message_variables and formatting import this module's constants through users.
    from app.services.formatting import format_message

    text = rich_setting_html(raw)
    if domain:
        from app.services.message_variables import render_message_template

        text = render_message_template(text, domain=domain, html=True, **template_kwargs)
    heading = rich_setting_html(title if title_raw is None else title_raw).strip()
    body = text.strip()
    out = format_message(heading, body) if heading else body
    if append:
        out += append if append.startswith("\n") else f"\n{append}"
    return out, {}
