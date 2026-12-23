"""What a customer sends as the receipt of a card transfer: a photo, a text, or both (one setting per shop).

Only the values and the words live here, so the settings pages, both bots and the Mini App say the same.
"""

from __future__ import annotations

from collections.abc import Mapping

MODE_KEY = "receipt_accepts"
PHOTO, ANY, BOTH = "photo", "any", "both"
MODE_CHOICES: tuple[tuple[str, str], ...] = (
    (ANY, "عکس یا متن"), (PHOTO, "فقط عکس"), (BOTH, "عکس و متن، هر دو لازم"),
)
MODE_DEFAULTS = {MODE_KEY: ANY}
MODE_LABEL = "رسید کارت‌به‌کارت"
WEB_FIELDS: list[tuple[str, str, str, str, list[tuple[str, str]]]] = [
    (
        MODE_KEY, MODE_LABEL, "select",
        "متن یعنی متن رسید یا پیامک بانک که مبلغ یا شمارهٔ پیگیری داشته باشد. رسیدی که فقط متن دارد هیچ‌وقت خودکار "
        "تأیید نمی‌شود و منتظر بررسی شما می‌ماند. در حالت «هر دو لازم» رسید تا کامل نشود برای بررسی فرستاده نمی‌شود.",
        list(MODE_CHOICES),
    ),
]
BOT_FIELDS: list[tuple[str, str, str]] = [(MODE_KEY, MODE_LABEL, "select")]

_ASK = {
    PHOTO: "عکس رسید را بفرستید",
    ANY: "عکس رسید یا متن آن (متن رسید یا پیامک بانک) را بفرستید",
    BOTH: "عکس رسید را همراه متن آن (متن رسید یا پیامک بانک) بفرستید",
}


def normalize_mode(raw: object) -> str:
    """The stored value; anything unknown reads as the default."""
    value = str(raw or "").strip().lower()
    return value if value in _ASK else ANY


def mode_of(ui: Mapping[str, object], method: str | None) -> str:
    """What this payment method takes: only a card transfer has a receipt text."""
    return normalize_mode(ui.get(MODE_KEY)) if method == "card" else PHOTO


def ask_receipt(mode: str) -> str:
    """The request shown to the customer, without a full stop."""
    return _ASK[mode]
