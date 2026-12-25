"""«وضعیت اتصال» for the platform admin in the Mini App: the panel's nodes and connecting one again."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app import py_compat
from app.services.action_reasons import log_reasoned_action_as
from app.services.miniapp_staff import NO_PERMISSION, MiniStaff, StaffDenied
from app.services.miniapp_staff_actor import desk_staff
from app.services.node_status import node_status_kind, summarize_node_kinds
from app.services.pasarguard import PasarGuardError, get_pg
from app.services.pg_read_cache import NODE_LIST_MAX_AGE_SEC
from app.services.staff_audit import actor_from_staff

logger = logging.getLogger(__name__)

PANEL_SECONDS = 10
PANEL_SILENT = "پاسارگارد پاسخ نداد؛ وضعیت نودها معلوم نیست"
NODES_SHOWN = 100
# The usual state is not written in a list; the window says it.
_WORDS = {"ok": "وصل", "warn": "در حال اتصال", "err": "قطع", "disabled": "خاموش", "neutral": "نامشخص"}
_TONES = {"warn": "warn", "err": "danger"}
_ORDER = {"err": 0, "warn": 1, "neutral": 2, "ok": 3, "disabled": 4}


class PanelSilent(ValueError):
    """The panel did not answer; the text is safe to show."""


def _require_admin(who: MiniStaff) -> None:
    if not who.is_admin:
        raise StaffDenied(NO_PERMISSION)


def _item(node: dict[str, Any]) -> dict[str, Any]:
    kind = node_status_kind(node.get("status"))
    return {
        "id": int(node.get("id") or 0), "name": str(node.get("name") or node.get("address") or "—")[:64],
        "address": str(node.get("address") or "")[:128], "core": str(node.get("xray_version") or "")[:32],
        "state": _WORDS[kind], "tone": _TONES.get(kind, ""), "kind": kind,
    }


async def nodes_page(who: MiniStaff) -> dict[str, Any]:
    """The nodes, those in trouble first; ``PanelSilent`` when the panel does not answer in time."""
    _require_admin(who)
    try:
        async with py_compat.timeout(PANEL_SECONDS):
            nodes = await get_pg().get_nodes(cache_max_age=NODE_LIST_MAX_AGE_SEC, last_good_ok=True)
    except (PasarGuardError, httpx.HTTPError, TimeoutError, asyncio.TimeoutError):
        logger.warning("mini app could not read the nodes", exc_info=True)
        raise PanelSilent(PANEL_SILENT) from None
    items = [_item(node) for node in nodes if isinstance(node, dict)]
    health = summarize_node_kinds(item["kind"] for item in items)
    items.sort(key=lambda item: _ORDER[item["kind"]])
    return {"items": items[:NODES_SHOWN], "down": health.err, "waiting": health.warn, "total": health.total}


async def reconnect_node(session: AsyncSession, who: MiniStaff, node_id: int) -> None:
    """Ask the panel to connect the node again; asking twice does no harm."""
    _require_admin(who)
    actor = actor_from_staff(await desk_staff(session, who), shop_id=None)
    await get_pg().reconnect_node(int(node_id))
    await log_reasoned_action_as(session, actor, action="node_reconnect", target_type="node", target_id=int(node_id), reason="")
