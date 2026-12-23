"""Removes what must never reach an AI provider: phones, card numbers, links and access tokens.

Names, service names and what the person typed do reach the provider; the settings page says so.
"""

from __future__ import annotations

import re

from app.services.redact import redact

PHONE_MARK = "[شماره]"
CARD_MARK = "[کارت]"
LINK_MARK = "[لینک]"
TOKEN_MARK = "[کلید]"

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_LINK_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.\-]{1,15}://\S+")
_IBAN_RE = re.compile(r"(?i)\bIR[\s-]?(?:\d[\s-]?){24}")
_CARD_RE = re.compile(r"(?<!\d)\d{4}[\s\-_.]?\d{4}[\s\-_.]?\d{4}[\s\-_.]?\d{4}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?98|0098|0)[\s-]?9\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)")
# A long run mixing letters and digits is a key or subscription token, not a word or a service name.
_TOKEN_RE = re.compile(r"(?<![\w-])(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}(?![\w-])")
_REDACT_LIMIT = 20_000


def latin_digits(text: str) -> str:
    return text.translate(_DIGITS)


def without_secrets(text: str) -> str:
    """``text`` with Latin digits and every phone, card, IBAN, link and token replaced by a mark."""
    clean = latin_digits(text)
    for pattern, mark in (
        (_LINK_RE, LINK_MARK), (_IBAN_RE, CARD_MARK), (_CARD_RE, CARD_MARK),
        (_PHONE_RE, PHONE_MARK), (_TOKEN_RE, TOKEN_MARK),
    ):
        clean = pattern.sub(mark, clean)
    return redact(clean, limit=_REDACT_LIMIT)


def payload_without_secrets(value: object) -> object:
    """The same for every string inside a tool result."""
    if isinstance(value, str):
        return without_secrets(value)
    if isinstance(value, dict):
        return {key: payload_without_secrets(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [payload_without_secrets(item) for item in value]
    return value
