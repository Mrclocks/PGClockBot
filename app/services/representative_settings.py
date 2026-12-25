"""What the owner sets for every representative: the request button and the panel addresses they are sent."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.resellers import default_reseller_panel_base_url, reseller_pg_panel_url
from app.services.users import get_setting_values, set_setting

PANEL_KEY = "reseller_panel_base_url"
PG_PANEL_KEY = "reseller_pg_panel_base_url"
APPLY_KEY = "show_reseller_apply"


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


async def representative_urls(session: AsyncSession) -> RepresentativeUrls:
    stored = await get_setting_values(session, {PANEL_KEY: "", PG_PANEL_KEY: "", APPLY_KEY: "1"})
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
        show_apply=stored[APPLY_KEY].lower() in {"1", "true", "yes", "on"},
    )


async def save_representative_urls(session: AsyncSession, *, panel: str, pg_panel: str, show_apply: bool) -> None:
    await set_setting(session, PANEL_KEY, panel)
    await set_setting(session, PG_PANEL_KEY, pg_panel)
    await set_setting(session, APPLY_KEY, "1" if show_apply else "0")
