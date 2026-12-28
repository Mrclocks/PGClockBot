"""What the owner sets for every representative: the request button and the panel addresses they are sent.

The request button is one button of the main menu, so its switch here and the menu editor write the same
order: whichever was used last decides, and both show it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.main_menu_items import ORDER_SETTING, SHOW_SHOP_SETTING, order_with_item, with_shop_item
from app.services.representative_addresses import PANEL_KEY, PG_PANEL_KEY, clean_panel_address, clean_pg_panel_address
from app.services.resellers import default_reseller_panel_base_url, reseller_pg_panel_url
from app.services.users import DEFAULT_SETTINGS, get_setting_values, set_settings_bulk

APPLY_KEY = "show_reseller_apply"
APPLY_ITEM = "reseller_apply"
_MENU_DEFAULTS = {key: DEFAULT_SETTINGS[key] for key in (ORDER_SETTING, APPLY_KEY, SHOW_SHOP_SETTING)}

SETTINGS_PATH = "/resellers/settings"


@dataclass(frozen=True, slots=True)
class SettingsSection:
    """One page of «تنظیمات نمایندگی»; ``tab`` is the settings tab whose groups it shows, if any."""

    key: str
    label: str
    icon: str
    description: str
    tab: str = ""

    @property
    def href(self) -> str:
        return f"{SETTINGS_PATH}?section={self.key}"


SECTIONS: tuple[SettingsSection, ...] = (
    SettingsSection("request", "درخواست و ساخت", "applications", "دکمه و قوانین درخواست، نام کاربری و نقش", "reseller_request"),
    SettingsSection("plans", "پلن و تمدید", "plans", "تغییر پلن وسط دوره، دورهٔ بعد و هشدار ظرفیت", "reseller_plans"),
    SettingsSection("payg", "قوانین پلن مصرفی", "payg", "فعال‌سازی، هشدار، سقف مصرف و اعتبار", "billing"),
    SettingsSection("shops", "فروشگاه و نشانی‌ها", "shop", "مینی‌اپ و نشانی پنل‌ها"),
)


def settings_section(key: str) -> SettingsSection | None:
    return next((section for section in SECTIONS if section.key == key), None)


@dataclass(frozen=True, slots=True)
class RepresentativeUrls:
    """Each address as it is sent now, what the owner typed for it (empty: nothing) and what stands in for that."""

    panel: str
    custom_panel: str
    default_panel: str
    pg_panel: str
    custom_pg_panel: str
    default_pg_panel: str
    show_apply: bool


def _menu_order(stored: dict[str, str]) -> list[str]:
    order = [key.strip() for key in stored[ORDER_SETTING].split(",") if key.strip()]
    return with_shop_item(order, stored[SHOW_SHOP_SETTING])


def _shows_apply(stored: dict[str, str]) -> bool:
    """The bot shows the button only while the menu lists it and its older flag is on."""
    return stored[APPLY_KEY].lower() in {"1", "true", "yes", "on"} and APPLY_ITEM in _menu_order(stored)


async def representative_urls(session: AsyncSession) -> RepresentativeUrls:
    stored = await get_setting_values(session, {PANEL_KEY: "", PG_PANEL_KEY: "", **_MENU_DEFAULTS})
    custom_panel = stored[PANEL_KEY].strip()
    custom_pg_panel = stored[PG_PANEL_KEY].strip()
    default_panel = await default_reseller_panel_base_url()
    return RepresentativeUrls(
        panel=custom_panel.rstrip("/") or default_panel,
        custom_panel=custom_panel,
        default_panel=default_panel,
        pg_panel=reseller_pg_panel_url(custom_pg_panel),
        custom_pg_panel=custom_pg_panel,
        default_pg_panel=reseller_pg_panel_url(""),
        show_apply=_shows_apply(stored),
    )


async def save_representative_urls(session: AsyncSession, *, panel: str, pg_panel: str) -> None:
    """Save both addresses; ``ValueError`` when one of them is not an address (nothing is saved then)."""
    await set_settings_bulk(session, {PANEL_KEY: clean_panel_address(panel), PG_PANEL_KEY: clean_pg_panel_address(pg_panel)})


async def save_apply_switch(
    session: AsyncSession, *, shown: bool, catalog: Sequence[str], show_flags: Callable[[list[str]], dict[str, str]],
) -> None:
    """Offer or hide the button; ``catalog`` and ``show_flags`` are the main menu's, as in ``set_menu_item_shown``."""
    stored = await get_setting_values(session, _MENU_DEFAULTS)
    if shown == _shows_apply(stored):
        return
    order = order_with_item(_menu_order(stored), catalog, key=APPLY_ITEM, shown=shown, for_shop=False)
    await set_settings_bulk(session, {ORDER_SETTING: ",".join(order), **show_flags(order)})


async def apply_is_shown(session: AsyncSession) -> bool:
    return _shows_apply(await get_setting_values(session, _MENU_DEFAULTS))
