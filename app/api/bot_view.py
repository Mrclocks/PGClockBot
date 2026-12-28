"""What the panel's live view of the bot shows: the welcome message and the main menu, as a customer gets them."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.bot.reply_keyboards import customer_menu_buttons, customer_menu_order
from app.services.menu_rows import parse_layout, setting_key
from app.services.message_variables import DOMAIN_USER, vars_for_domain
from app.services.rich_text import rich_plain_text
from app.services.users import on

MAIN_MENU_SCREEN = "c.main"


def _sample_values() -> dict[str, str]:
    """What each variable of a customer's message is filled with, by the examples of the variable list."""
    return {name: str(var.example) for var in vars_for_domain(DOMAIN_USER) for name in (*var.aliases, var.key)}


def bot_view(values: Mapping[str, Any], *, for_shop: bool, with_child: bool = False) -> dict[str, Any]:
    """The texts and buttons of the view; bot-view.js draws them and follows the page's own fields."""
    ui = {key: str(value or "") for key, value in values.items()}
    rows = parse_layout(ui.get(setting_key(MAIN_MENU_SCREEN)))
    return {
        "welcome": rich_plain_text(ui.get("welcome_text", "")),
        "vars": {**_sample_values(), "shop_title": rich_plain_text(ui.get("shop_title", ""))},
        "menu": {
            "buttons": [
                {"key": key, "text": text, "tone": tone}
                for key, text, tone in customer_menu_buttons(ui, for_shop=for_shop, with_child=with_child)
            ],
            "rows": [list(row) for row in rows] if rows else None,
            "order": ",".join(customer_menu_order(ui)),
            "layout": ui.get("menu_layout") or "compact",
            "footer": ui.get("btn_restart", "").strip(),
            "has_footer": on(ui.get("show_restart_button")),
        },
    }
