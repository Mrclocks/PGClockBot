"""Bot screens whose button texts and colors can be edited, and how to build them.

Each screen names the real keyboard builder it shows. ``screen_buttons`` builds
that keyboard while recording button sources and returns every button in
display order with the settings behind its text and color, so an editor based
on this list edits exactly the menu the user was looking at.

Screens that are a step inside an input flow (amount entry, payment method
pick, confirmations) are deliberately absent: opening an editor there would
drop the flow's state.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup

from app.bot import admin_menu
from app.bot import keyboards as kb
from app.bot import nav_inline as hubs
from app.bot import pg_hub
from app.bot import reply_keyboards as rk
from app.bot.admin_menu_entries import SupportExtras
from app.bot.button_sources import recording_button_sources
from app.bot.edit_mode import without_editor
from app.bot.reseller_hub_groups import RESELLER_GROUPS
from app.bot.row_layout import MenuBody, recording_menu_bodies
from app.db.models import Role
from app.py_compat import StrEnum
from app.bot.settings_groups import GROUPS as SETTINGS_GROUPS
from app.services.button_styles import CATALOG_IDS, setting_key
from app.services.lucky_wheel import parse_submenu_order
from app.services.shop_menu_order import CHILD_ITEM
from app.services.menu_rows import EXTERNAL_ORDER_SETTINGS
from app.services.users import DEFAULT_SETTINGS
from app.services.screen_titles import SCREEN_TITLE_DEFAULTS

Markup = InlineKeyboardMarkup | ReplyKeyboardMarkup

# Screen ids travel in callback data (64-byte limit), so keep them short.
SCREEN_ID_MAX_LENGTH = 24
# The «⚙️ بیشتر» editor shows every optional action, though no single service has them all.
EVERY_MORE_OPTION = hubs.ServiceCardOptions(
    wireguard=True, telegram_proxy=True, emergency=True, link_reset=True, freeze="pause", transfer="start", cancel=True, reserve=True
)


class Audience(StrEnum):
    """Who sees the screen; decides which editor permissions apply later."""

    CUSTOMER = "customer"
    RESELLER = "reseller"
    ADMIN = "admin"


@dataclass(frozen=True, slots=True)
class ScreenContext:
    """What a screen builder needs: the viewer's settings and, for shop panels, the shop."""

    ui: dict[str, str]
    profile: Any = None
    # The shop's category rows, so the shop menu is built as customers see it (None = sample).
    categories: list[Any] | None = None


@dataclass(frozen=True, slots=True)
class ScreenSpec:
    """``reopen_callback`` is the existing callback that shows this menu again."""

    id: str
    title: str
    audience: Audience
    build: Callable[[ScreenContext], Markup]
    reopen_callback: str


@dataclass(frozen=True, slots=True)
class ScreenButton:
    """One button as shown, with the settings that control it (None = fixed in code)."""

    row: int
    column: int
    text: str
    label_key: str | None
    style_id: str | None
    # The button's key in the menu's own rows (``row_layout``); None for «بازگشت» and other fixed rows.
    order_key: str | None = None

    @property
    def style_setting_key(self) -> str | None:
        return setting_key(self.style_id) if self.style_id else None

    @property
    def is_editable(self) -> bool:
        return self.label_key is not None or self.style_id is not None


def _child_sample(ui: dict[str, str]) -> str | None:
    """The panel button of a shop that has it in its menu, so the editor can rename, colour and move it."""
    return CHILD_ITEM if CHILD_ITEM in kb._menu_order(ui) else None


def _customer_screens() -> list[ScreenSpec]:
    def customer(
        screen_id: str, title: str, build: Callable[[ScreenContext], Markup], reopen: str
    ) -> ScreenSpec:
        return ScreenSpec(screen_id, title, Audience.CUSTOMER, build, reopen_callback=reopen)

    # Buttons that show only for some customers (a trial, the FAQ) are built in, so the editor
    # can rename them and the row layout knows where they sit.
    return [
        customer(
            "c.main",
            "منوی اصلی",
            lambda ctx: rk.main_reply_keyboard("user", has_services=True, ui=ctx.ui, show_trial=True, child_action=_child_sample(ctx.ui)),
            "menu:home",
        ),
        customer("c.wallet", "کیف پول", lambda ctx: hubs.wallet_hub_keyboard(ctx.ui), "nv:w:home"),
        customer("c.support", "پشتیبانی", lambda ctx: hubs.support_hub_keyboard(ctx.ui, show_faq=True), "nv:s:home"),
        customer("c.loyalty", "باشگاه مشتریان", lambda ctx: hubs.loyalty_hub_keyboard(ctx.ui), "nv:loy:home"),
        customer(
            "c.services",
            "سرویس‌های من",
            lambda ctx: hubs.services_list_keyboard([], ctx.ui, allow_import=True),
            "svc:list",
        ),
        # The card belongs to one service; the editor returns to the service list.
        customer("c.service", "کارت سرویس", lambda ctx: hubs.service_card_keyboard(0, ctx.ui), "svc:list"),
        # Every optional action on, so each one can be renamed, recolored and placed.
        customer("c.service_more", "بیشتر سرویس", lambda ctx: hubs.service_more_keyboard(0, ctx.ui, options=EVERY_MORE_OPTION), "svc:list"),
        # The shop's first step with every entry on, so each one can be renamed and recolored, and with
        # the shop's own categories when the editor loaded them.
        customer(
            "c.shop",
            "فروشگاه",
            lambda ctx: kb.shop_kind_keyboard(
                ctx.ui, fixed_on=True, trial_on=True, custom_on=True, wholesale_on=True, categories=ctx.categories
            ),
            "shop:list",
        ),
        # Plan lists belong to a category or kind; the editor lists the shop's own plans of that list
        # itself (catalog_order), so the sample has no plans and no «هنوز پلنی ساخته نشده».
        customer("c.shop.plans", "لیست پلن‌ها", lambda ctx: kb.plans_keyboard([], ctx.ui, empty_row=False), "shop:list"),
        customer("c.shop.wholesale", "پلن‌های عمده", lambda ctx: kb.wholesale_plans_keyboard([], ctx.ui, empty_row=False), "shop:list"),
    ]


def _admin_screens() -> list[ScreenSpec]:
    def admin(
        screen_id: str, title: str, build: Callable[[ScreenContext], Markup], reopen: str
    ) -> ScreenSpec:
        return ScreenSpec(screen_id, title, Audience.ADMIN, build, reopen_callback=reopen)

    return [
        # The owner's own main menu: the customer buttons plus «پنل ادمین», built as the admin sees it.
        admin(
            "a.main",
            "منوی اصلی ادمین",
            lambda ctx: rk.main_reply_keyboard(Role.ADMIN.value, has_services=True, ui=ctx.ui),
            "menu:home",
        ),
        admin("a.home", "پنل ادمین", lambda ctx: admin_menu.admin_home_keyboard(ctx.ui), "nv:adm:home"),
        admin(
            "a.marketing", "تخفیف و جوایز", lambda ctx: hubs.admin_marketing_hub_keyboard(ctx.ui), "nv:adm:marketing"
        ),
        admin("a.reports", "گزارش‌ها", lambda ctx: admin_menu.admin_reports_hub_keyboard(ctx.ui), "nv:adm:reports"),
        admin(
            "a.pg",
            "پاسارگارد",
            lambda ctx: pg_hub.pg_hub_keyboard(ctx.ui, pg_hub.FULL_ACCESS, is_owner=True),
            "nv:adm:pg",
        ),
        # The outage board on, so the editor can rename and place it.
        admin(
            "a.support",
            "پشتیبانی",
            lambda ctx: admin_menu.admin_support_hub_keyboard(ctx.ui, extras=SupportExtras(show_outages=True)),
            "nv:adm:support",
        ),
        admin(
            "a.loyalty", "مدیریت باشگاه", lambda ctx: hubs.admin_loyalty_manage_hub_keyboard(ctx.ui), "nv:adm:loy"
        ),
        admin("a.users", "کاربران", lambda ctx: hubs.admin_users_hub_keyboard(ctx.ui), "nv:adm:users"),
        admin("a.resellers", "نمایندگان", lambda ctx: hubs.admin_resellers_hub_keyboard(ctx.ui), "nv:adm:resellers"),
        admin("a.settings", "تنظیمات", lambda ctx: hubs.admin_settings_hub_keyboard(ctx.ui), "nv:adm:settings"),
        *(
            admin(
                group.screen_id,
                f"تنظیمات: {group.label.split(' ', 1)[-1]}",
                lambda ctx, group=group: hubs.admin_settings_group_keyboard(group, ctx.ui),
                group.callback,
            )
            for group in SETTINGS_GROUPS
        ),
        admin("a.look", "ظاهر و دکمه‌ها", lambda ctx: admin_menu.admin_appearance_keyboard(ctx.ui), "adm:st:look"),
        admin("a.backup", "بکاپ", lambda ctx: hubs.admin_backup_hub_keyboard(ctx.ui), "nv:adm:backup"),
        admin(
            "a.broadcast", "پیام همگانی", lambda ctx: hubs.admin_broadcast_hub_keyboard(ctx.ui), "nv:adm:broadcast"
        ),
        admin(
            "a.broadcast.new",
            "پیام جدید",
            lambda ctx: hubs.admin_broadcast_audience_keyboard(ctx.ui),
            "nv:adm:bc:new",
        ),
        admin("a.plans", "فروش و پلن‌ها", lambda ctx: hubs.admin_plans_audience_hub_keyboard(ctx.ui), "nv:adm:plans"),
        admin(
            "a.plans.users",
            "پلن‌های کاربران",
            lambda ctx: hubs.admin_plans_audience_keyboard("users", ctx.ui),
            "nv:adm:plans:aud:users",
        ),
        admin(
            "a.plans.resellers",
            "پلن‌های نمایندگان",
            lambda ctx: hubs.admin_plans_audience_keyboard("resellers", ctx.ui),
            "nv:adm:plans:aud:resellers",
        ),
    ]


def _reseller_screens() -> list[ScreenSpec]:
    def reseller(
        screen_id: str, title: str, build: Callable[[ScreenContext], Markup], reopen: str
    ) -> ScreenSpec:
        return ScreenSpec(screen_id, title, Audience.RESELLER, build, reopen_callback=reopen)

    return [
        reseller(
            "r.home", "پنل نماینده", lambda ctx: hubs.reseller_manage_hub_keyboard(ctx.profile, ctx.ui), "nv:res:home"
        ),
        reseller(
            "r.settings", "تنظیمات فروشگاه", lambda ctx: hubs.reseller_settings_hub_keyboard(ctx.ui), "res:st:hub"
        ),
        reseller("r.plans", "پلن‌های فروش", lambda ctx: hubs.reseller_plans_hub_keyboard(ctx.ui), "res:plans"),
        reseller(
            "r.broadcast",
            "پیام گروهی",
            lambda ctx: hubs.shop_broadcast_hub_keyboard(ctx.ui),
            "shp:bc:hub",
        ),
        *(
            reseller(
                group.screen_id,
                SCREEN_TITLE_DEFAULTS[group.screen_id].split(" ", 1)[-1],
                lambda ctx, group_id=group.id: hubs.reseller_group_hub_keyboard(group_id, ctx.profile, ctx.ui),
                group.callback,
            )
            for group in RESELLER_GROUPS
        ),
    ]


SCREENS: dict[str, ScreenSpec] = {
    spec.id: spec for spec in [*_customer_screens(), *_admin_screens(), *_reseller_screens()]
}


def _rows(markup: Markup) -> list[list[Any]]:
    if isinstance(markup, InlineKeyboardMarkup):
        return markup.inline_keyboard
    return markup.keyboard


def _catalog_style_id(style_id: str | None) -> str | None:
    # A color id outside the catalog has no default or settings row, so it is not offered.
    return style_id if style_id in CATALOG_IDS else None


def screen_buttons(screen_id: str, ctx: ScreenContext) -> list[ScreenButton]:
    """Every button of the screen in display order, with the settings behind it."""
    return screen_view(screen_id, ctx)[0]


def screen_body(screen_id: str, ctx: ScreenContext) -> MenuBody | None:
    """The menu's own buttons as its row layout sees them; None when its rows cannot be edited."""
    return screen_view(screen_id, ctx)[1]


def screen_view(screen_id: str, ctx: ScreenContext) -> tuple[list[ScreenButton], MenuBody | None]:
    """Build the real menu once: every button in display order, and the menu's own rows."""
    spec = SCREENS.get(screen_id)
    if spec is None:
        raise ValueError(f"unknown screen {screen_id!r}")
    with without_editor(), recording_button_sources() as log, recording_menu_bodies() as bodies:
        markup = spec.build(ctx)
    own = [body for body in bodies if body.screen_id == screen_id]
    # A menu built from more than one packer has no single row order to edit.
    body = own[0] if len(own) == 1 and own[0].is_editable else None
    order_keys = body.buttons if body else {}
    buttons: list[ScreenButton] = []
    for row_index, row in enumerate(_rows(markup)):
        for column_index, button in enumerate(row):
            source = log.source_of(button)
            buttons.append(
                ScreenButton(
                    row=row_index,
                    column=column_index,
                    text=button.text,
                    label_key=source.label_key if source else None,
                    style_id=_catalog_style_id(source.style_id if source else None),
                    order_key=order_keys.get(id(button)),
                )
            )
    return buttons, body


def external_order(screen_id: str, ui: dict[str, str]) -> tuple[str, ...] | None:
    """The web setting's order list for menus whose order lives there (None for the others)."""
    setting = EXTERNAL_ORDER_SETTINGS.get(screen_id)
    if setting == "menu_order":
        return tuple(kb._menu_order(ui))
    if setting == "loyalty_submenu_order":
        return tuple(parse_submenu_order(ui.get(setting), fill_missing=False))
    return None


def shipped_external_order(screen_id: str) -> tuple[str, ...]:
    """The order the web setting ships with, for «↺ ترتیب پیش‌فرض»."""
    setting = EXTERNAL_ORDER_SETTINGS.get(screen_id)
    if setting is None:
        return ()
    return tuple(item.strip() for item in DEFAULT_SETTINGS.get(setting, "").split(",") if item.strip())
