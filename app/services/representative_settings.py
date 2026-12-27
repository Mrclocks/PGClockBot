"""What the owner sets for every representative: the request button and the panel addresses they are sent.

The request button is one button of the main menu, so its switch here and the menu editor write the same
order: whichever was used last decides, and both show it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.main_menu_items import ORDER_SETTING, order_with_item
from app.services.resellers import default_reseller_panel_base_url, reseller_pg_panel_url
from app.services.users import DEFAULT_SETTINGS, get_setting_values, set_settings_bulk

PANEL_KEY = "reseller_panel_base_url"
PG_PANEL_KEY = "reseller_pg_panel_base_url"
APPLY_KEY = "show_reseller_apply"
APPLY_ITEM = "reseller_apply"
_MENU_DEFAULTS = {ORDER_SETTING: DEFAULT_SETTINGS[ORDER_SETTING], APPLY_KEY: DEFAULT_SETTINGS[APPLY_KEY]}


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
    return [key.strip() for key in stored[ORDER_SETTING].split(",") if key.strip()]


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


async def save_representative_urls(
    session: AsyncSession, *, panel: str, pg_panel: str, show_apply: bool,
    catalog: Sequence[str], show_flags: Callable[[list[str]], dict[str, str]],
) -> None:
    """Save the page; ``catalog`` and ``show_flags`` are the main menu's, as in ``set_menu_item_shown``."""
    values = {PANEL_KEY: panel, PG_PANEL_KEY: pg_panel}
    stored = await get_setting_values(session, _MENU_DEFAULTS)
    if show_apply != _shows_apply(stored):
        order = order_with_item(_menu_order(stored), catalog, key=APPLY_ITEM, shown=show_apply, for_shop=False)
        values |= {ORDER_SETTING: ",".join(order), **show_flags(order)}
    await set_settings_bulk(session, values)
