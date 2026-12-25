"""What the owner sets for every representative: the request button and the panel addresses they are sent."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings, normalize_pg_base_url
from app.services.resellers import get_reseller_panel_base_url, get_reseller_pg_panel_base_url
from app.services.setup_wizard import default_panel_base_url
from app.services.users import get_setting, set_setting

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
    return RepresentativeUrls(
        panel=await get_reseller_panel_base_url(session),
        custom_panel=(await get_setting(session, PANEL_KEY) or "").strip(),
        default_panel=default_panel_base_url(),
        pg_panel=await get_reseller_pg_panel_base_url(session),
        custom_pg_panel=(await get_setting(session, PG_PANEL_KEY) or "").strip(),
        default_pg_panel=normalize_pg_base_url(get_settings().pg_base_url or ""),
        show_apply=str(await get_setting(session, APPLY_KEY, "1")).lower() in {"1", "true", "yes", "on"},
    )


async def save_representative_urls(session: AsyncSession, *, panel: str, pg_panel: str, show_apply: bool) -> None:
    await set_setting(session, PANEL_KEY, panel)
    await set_setting(session, PG_PANEL_KEY, pg_panel)
    await set_setting(session, APPLY_KEY, "1" if show_apply else "0")
