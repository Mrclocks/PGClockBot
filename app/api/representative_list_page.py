"""«نمایندگان» as the owner sees it: one page of representatives and what needs the owner's attention."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
from fastapi import Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ResellerProfile
from app.services.account_hold_actions import may_hold_shops, shop_hold_rows
from app.services.billing import ensure_payg_shop_wallet, is_payg
from app.services.billing_suspend import restore_payg_reseller
from app.services.color_tags import color_tag_meta, color_tags_for_ui
from app.services.db_safe import reload_expired, rollback_quiet
from app.services.list_query import parse_record_id
from app.services.pasarguard import PasarGuardError, get_pg
from app.services.person_tags import representative_tags
from app.services.pg_overview import admin_usage_snapshot
from app.services.platform_identity import is_explicit_owner_staff
from app.services.representative_desk import sub_representative_links
from app.services.representative_list import AdminFigures, parse_filter, representative_page
from app.services.representative_rights import keepers
from app.services.representative_warnings import risky_roles, uncapped_children
from app.services.resellers import FEATURE_PERMS, count_waiting_applications, list_active_reseller_plans
from app.services.shop_identity import list_shop_identity_issues
from app.services.shop_payg_prices import plans_by_price
from app.services.volume_allocation import list_oversold_shop_ids

logger = logging.getLogger(__name__)

# The warning names this many shops; the rest are one tap away, in the filtered list.
OVERSOLD_NAMED = 10
T = TypeVar("T")


@dataclass(slots=True)
class _PanelView:
    """What one read of the panel's admins and roles gives the page; empty while the panel is silent."""

    roles: list[dict[str, Any]] = field(default_factory=list)
    admins: dict[str, dict[str, Any]] = field(default_factory=dict)

    def usage_of(self, profile: ResellerProfile) -> dict[str, Any] | None:
        admin = self.admins.get(str(profile.pg_admin_username or "").strip().lower())
        if admin is None:
            return None
        role = admin.get("role") if isinstance(admin.get("role"), dict) else None
        if role is None:
            role_id = admin.get("role_id") or profile.pg_role_id
            role = next((r for r in self.roles if str(r.get("id")) == str(role_id)), None)
        return admin_usage_snapshot(admin, role)

    def figures(self) -> AdminFigures:
        found = {}
        for name, admin in self.admins.items():
            usage = admin_usage_snapshot(admin)
            found[name] = (int(usage["users_used"] or 0), int(usage["traffic_used"] or 0))
        return found


async def _read_panel() -> _PanelView:
    view = _PanelView()
    pg = get_pg()
    try:
        view.roles = [role for role in await pg.get_admin_roles_with_limits() if isinstance(role, dict)]
    except (PasarGuardError, httpx.HTTPError, TimeoutError):
        logger.warning("roles of representatives unavailable", exc_info=True)
    try:
        admins = await pg.get_admins() or await pg.get_admins_simple()
    except (PasarGuardError, httpx.HTTPError, TimeoutError):
        logger.warning("live usage of representatives unavailable", exc_info=True)
        return view
    view.admins = {
        str(admin["username"]).strip().lower(): admin
        for admin in admins if isinstance(admin, dict) and admin.get("username")
    }
    return view


async def _link_payg_wallets(session: AsyncSession, rows: Sequence[tuple[BotUser, ResellerProfile]]) -> None:
    """Move an old PAYG balance into the shop's wallet once, and lift the suspension that balance pays for."""
    payg = [profile for _user, profile in rows if is_payg(profile)]
    try:
        for profile in payg:
            was_linked = bool(profile.payg_wallet_linked)
            _user, balance = await ensure_payg_shop_wallet(session, profile)
            if not was_linked and balance > 0 and profile.billing_suspended_at is not None:
                await restore_payg_reseller(session, profile, commit=False)
        if payg:
            await session.commit()
    except (SQLAlchemyError, PasarGuardError, httpx.HTTPError, ValueError):
        # The billing job does the same work; the list only shows it sooner.
        logger.warning("payg wallets were not linked from the list", exc_info=True)
        await rollback_quiet(session)
        await reload_expired(session, *(record for row in rows for record in row))


async def _optional(session: AsyncSession, work: Callable[[], Awaitable[T]], fallback: T, what: str) -> T:
    """A warning above the list; the list renders without one that fails.

    A savepoint, because a full rollback would expire the rows this page still renders.
    """
    try:
        async with session.begin_nested():
            return await work()
    except SQLAlchemyError:
        logger.warning("%s unavailable on the representatives page", what, exc_info=True)
        return fallback


async def _names(session: AsyncSession, shop_ids: Sequence[int]) -> list[tuple[int, str]]:
    rows = await session.execute(
        select(BotUser.id, BotUser.full_name, BotUser.username, ResellerProfile.pg_admin_username)
        .join(ResellerProfile, ResellerProfile.user_id == BotUser.id)
        .where(BotUser.id.in_(shop_ids)).order_by(BotUser.id)
    )
    return [(int(row[0]), str(row[1] or row[2] or row[3] or row[0])) for row in rows]


async def owner_list_page(
    request: Request, session: AsyncSession, staff: Mapping[str, Any], *, render: Callable[..., Response]
) -> Response:
    wanted = parse_filter(request.query_params)
    panel = await _read_panel()
    admins = list(panel.admins.values())
    oversold = await _optional(session, lambda: list_oversold_shop_ids(session, admins=admins), [], "oversold shops")
    roles_at_risk = await _optional(session, lambda: risky_roles(session, admins, panel.roles), [], "risky roles")
    figures = panel.figures() if wanted.needs_figures else {}
    listing = await representative_page(session, wanted, figures=figures, oversold=oversold)
    await _link_payg_wallets(session, listing.rows)
    shop_ids = [int(user.id) for user, _profile in listing.rows]
    child_links = await sub_representative_links(session, shop_ids)
    shop_holds = await shop_hold_rows(session, staff, shop_ids)
    usage = {int(profile.user_id): panel.usage_of(profile) for _user, profile in listing.rows}
    plans = await _optional(session, lambda: list_active_reseller_plans(session), [], "plans")
    return render(
        request,
        "resellers.html",
        {
            "staff": staff,
            "rows": listing.rows,
            "pager": listing,
            "wanted": wanted,
            "sort": listing.sort,
            "reseller_usage": usage,
            "oversold_shop_ids": set(oversold),
            "oversold_named": await _names(session, oversold[:OVERSOLD_NAMED]),
            "roles_at_risk": roles_at_risk,
            "uncapped_children": await uncapped_children(session),
            "children_right_keepers": await keepers(session),
            "child_links": child_links,
            "person_tags": await representative_tags(
                session, staff, listing.rows, held=shop_holds,
                switched_off={user_id for user_id, link in child_links.items() if not link.is_on},
            ),
            "identity_issues": await list_shop_identity_issues(session),
            "waiting_applications": await count_waiting_applications(session),
            "feature_perms": FEATURE_PERMS,
            "pg_roles": panel.roles,
            "reseller_plans": plans,
            "own_price_plans": plans_by_price(plans) if is_explicit_owner_staff(staff) else {},
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
            "open_edit": parse_record_id(request.query_params.get("edit")),
            "q": wanted.search,
            "color_filter": wanted.color,
            "color_tags": color_tags_for_ui(),
            "color_tag_meta": color_tag_meta,
            "can_hold_shops": may_hold_shops(staff),
            "shop_holds": shop_holds,
        },
    )
