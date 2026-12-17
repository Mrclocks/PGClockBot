"""«متن دکمه‌ها» screens shared by the owner settings (``adm``) and the shop settings (``res``).

The section first asks whose menu (customer, admin panel, reseller panel); each audience then lists
its button groups, and a group opens the usual field list. Callback data:
``<prefix>:st:sec:labels`` audiences, ``<prefix>:st:lab:<audience>`` groups,
``<prefix>:st:sub:labels:<group>`` fields. The colors sit one tap away: «🎨 رنگ دکمه‌ها» on the
first screen, and the navigation group links straight to the color of «منوی اصلی» and «بازگشت».
"""

from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.bot.handlers.button_colors import entry_button as colors_entry_button
from app.bot.handlers.button_colors import group_entry_button
from app.bot.payment_list_entries import list_callback
from app.services.settings_button_labels import (
    ADMIN_NAV_SUB,
    LABEL_AUDIENCES,
    RESELLER_NAV_SUB,
    label_audience,
    label_subs_for,
)

LABELS_SECTION = "labels"
NAV_SUBS = frozenset({"btn_nav", ADMIN_NAV_SUB, RESELLER_NAV_SUB})
NAV_COLORS_TEXT = "🎨 رنگ دکمه‌های ناوبری"
# «منوی اصلی» and «بازگشت» share one color group.
NAV_COLOR_STYLE = "back"
_TITLE_PREFIXES = ("دکمه‌های ادمین — ", "دکمه‌های ")
HOME_TEXT = "🔤 <b>متن دکمه‌ها</b>\nدکمه‌های کدام منو را می‌خواهید عوض کنید؟"
AUDIENCE_TEXT = "🔤 <b>{audience}</b>\nیک گروه را انتخاب کنید."

Panel = tuple[str, InlineKeyboardMarkup]
Sub = tuple[str, str, Any]


def short_title(title: str) -> str:
    """«دکمه‌های ادمین — پلن‌ها» → «پلن‌ها»: the audience is already on screen."""
    for prefix in _TITLE_PREFIXES:
        if title.startswith(prefix):
            return title[len(prefix):]
    return title


def labels_home_panel(prefix: str, subs: list[Sub], *, back: str | None = None) -> Panel:
    rows = [
        [InlineKeyboardButton(text=name, callback_data=f"{prefix}:st:lab:{audience}")]
        for audience, name in LABEL_AUDIENCES
        if label_subs_for(audience, subs)
    ]
    rows.append([colors_entry_button(for_reseller=prefix == "res")])
    rows.append([kb.back_button(None, back or f"{prefix}:st:hub")])
    return HOME_TEXT, InlineKeyboardMarkup(inline_keyboard=rows)


def label_color_rows(sec_id: str, sub_id: str, *, for_reseller: bool) -> list[list[InlineKeyboardButton]]:
    """Under the navigation group's labels: a link to the color of the same buttons."""
    if sec_id != LABELS_SECTION or sub_id not in NAV_SUBS:
        return []
    button = group_entry_button(NAV_COLOR_STYLE, for_reseller=for_reseller, text=NAV_COLORS_TEXT)
    return [[button]] if button is not None else []


def labels_audience_panel(prefix: str, audience: str, subs: list[Sub]) -> Panel | None:
    groups = label_subs_for(audience, subs)
    if not groups:
        return None
    buttons = [
        InlineKeyboardButton(text=short_title(title), callback_data=f"{prefix}:st:sub:{LABELS_SECTION}:{sub_id}")
        for sub_id, title, _fields in groups
    ]
    rows = kb.pack_long_list(buttons)
    rows.append([kb.back_button(None, f"{prefix}:st:sec:{LABELS_SECTION}")])
    name = dict(LABEL_AUDIENCES).get(audience, "")
    return AUDIENCE_TEXT.format(audience=name), InlineKeyboardMarkup(inline_keyboard=rows)


def sub_back(prefix: str, sec_id: str, sub_id: str) -> str:
    """Back from a field list: a label group returns to its audience, a payment list's settings to
    that list, others to their section."""
    if sec_id == LABELS_SECTION:
        return f"{prefix}:st:lab:{label_audience(sub_id)}"
    return list_callback(prefix, sec_id, sub_id) or f"{prefix}:st:sec:{sec_id}"


def resolve_sub(sections: dict[str, dict], sec_id: str, sub_id: str) -> tuple[str, Sub] | None:
    """The section and group a sub id lives in now.

    Buttons on older messages still carry where a group used to be (for example
    ``shop:btn_main``); they open its new place.
    """
    order = [sec_id, *(other for other in sections if other != sec_id)]
    for section in order:
        sub = next((s for s in (sections.get(section) or {}).get("subs") or [] if s[0] == sub_id), None)
        if sub is not None:
            return section, sub
    return None


SUPPORT_SECTION = "support"


def support_sub_rows(prefix: str) -> list[list[InlineKeyboardButton]]:
    """The support section's text, ticket rules, canned replies and categories, under its contacts list as on the web."""
    return [
        [
            InlineKeyboardButton(text="📝 متن پشتیبانی", callback_data=f"{prefix}:st:sub:{SUPPORT_SECTION}:suptext"),
            InlineKeyboardButton(text="📏 قوانین تیکت", callback_data=f"{prefix}:st:sub:{SUPPORT_SECTION}:tkrules"),
        ],
        [
            InlineKeyboardButton(text="📋 پاسخ‌های آماده", callback_data="cnd:l"),
            InlineKeyboardButton(text="🗂 دسته‌های تیکت", callback_data="tcat:l"),
        ],
    ]
