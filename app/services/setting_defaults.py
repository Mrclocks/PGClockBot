"""«برگشت به پیش‌فرض» of the settings pages: what one text goes back to, and what a whole page says before it does."""

from __future__ import annotations

from app.services.daily_report import DEFAULT_REPORT_TEMPLATE
from app.services.rich_text import rich_plain_text
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS

# The pages that go back in one step, with the question asked first: it names what is lost and what stays.
RESET_QUESTIONS: dict[str, str] = {
    "messages": "همهٔ متن‌های این صفحه به متن آماده برمی‌گردد و متن‌های شما پاک می‌شود. سوییچ‌ها عوض نمی‌شوند.",
    "buttons": "متن همهٔ دکمه‌ها به متن آماده برمی‌گردد و متن‌های شما پاک می‌شود. رنگ، ترتیب و مبلغ‌های آمادهٔ شارژ عوض نمی‌شوند.",
    "colors": "رنگ همهٔ دکمه‌های این صفحه به رنگ اول برمی‌گردد. متن و ترتیب دکمه‌ها و رنگ دسته‌ها و پلن‌ها عوض نمی‌شوند.",
    "menu": "ترتیب دکمه‌ها، دکمه‌های پنهان و نمایان و چیدمان دوتایی یا تکی به حالت اول برمی‌گردد. متن و رنگ دکمه‌ها عوض نمی‌شوند.",
    "screens": "تیتر و توضیح همهٔ منوها به متن آماده برمی‌گردد و متن‌های شما پاک می‌شود. متن و رنگ دکمه‌ها عوض نمی‌شوند.",
}

# The shop's own facts and connection details, not wording that ships with the bot.
_OWN_DETAILS = frozenset({
    "shop_title", "backup_telegram_chat_ids", "card_auto_provider", "cardpay_base_url",
    "pg_username_prefix", "pg_username_suffix", "pg_username_pattern", "shop_username_prefix", "shop_username_suffix",
})
# An empty value of these sends the shipped text; for any other text empty only means that nothing is written.
_EMPTY_IS_DEFAULT = ("notice_text_", "user_alert_", "first_connect_text", "screen_caption_")

_TEXT_KEYS = frozenset(
    field[0] for fields in SETTING_GROUPS.values() for field in fields
    if (field[2] if len(field) > 2 else "text") in {"text", "textarea"}
) - _OWN_DETAILS


def text_default(key: str) -> str | None:
    """The shipped text of a setting as its field shows it; ``None`` for a setting with no text to go back to."""
    if key not in _TEXT_KEYS:
        return None
    if key == "admin_daily_report_template":
        return DEFAULT_REPORT_TEMPLATE
    shipped = rich_plain_text(str(DEFAULT_SETTINGS.get(key) or ""))
    return shipped if shipped or key.startswith(_EMPTY_IS_DEFAULT) else None
