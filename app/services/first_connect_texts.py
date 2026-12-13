"""Texts of the «تبریک! متصل شدی» notice, shared by the watch that queues it and the sender."""
from __future__ import annotations

from app.services.message_variables import DOMAIN_USAGE_ALERT, render_message_template
from app.services.rich_text import rich_plain_text, rich_setting_html

ACTION = "first_connect"
ENABLED_KEY = "first_connect_notice_enabled"
TEXT_KEY = "first_connect_text"
# ``{name}`` is filled with the escaped service name, like the other built-in customer notices.
DEFAULT_TEXT = "🎉 تبریک! متصل شدی\nسرویس <b>{name}</b> وصل شد و زمان آن از همین حالا شروع شده است."


def custom_text(ui: dict[str, str], *, service_name: str) -> str | None:
    """The shop's own text with every value escaped for Telegram HTML, or None to keep the built-in one."""
    template = rich_setting_html(ui.get(TEXT_KEY)).strip()
    if not template:
        return None
    return render_message_template(
        template,
        domain=DOMAIN_USAGE_ALERT,
        service_name=service_name,
        shop_title=rich_plain_text(ui.get("shop_title")),
    )
