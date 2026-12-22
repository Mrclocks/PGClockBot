"""Owner Telegram alerts when a PasarGuard node goes down or comes back.

Every check compares the panel's node list with the saved state. A node has to stay down, and later
stay connected, for a confirmation window before a message goes out, so a node restart is silent.
A node an admin disabled or deleted is not an outage and is forgotten. While the panel itself does
not answer nothing is judged: the link alert covers that. The claim is committed before sending.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypedDict

import httpx
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Setting
from app.services.date_display import format_date
from app.services.formatting import format_number, node_status_fa
from app.services.node_status import node_status_kind
from app.services.pasarguard import PasarGuardError, as_list, get_pg
from app.services.pg_link_alerts import send_to_owners
from app.services.staff_notice_buttons import nodes_markup
from app.services.staff_notice_card import NoticeCard, NoticeRow
from app.services.users import clear_settings_cache, get_setting

logger = logging.getLogger(__name__)

SETTING_KEY = "pg_node_alerts_enabled"
SETTING_DEFAULT = "1"
STATE_KEY = "pg_node_alert_state"
DOWN_CONFIRM_SEC = 120
UP_CONFIRM_SEC = 60
THROTTLE_SEC = 30 * 60
NODES_TIMEOUT = httpx.Timeout(10.0, connect=3.0)
# One message names at most this many nodes; the rest are counted.
NAMED_NODES_LIMIT = 15
# The panel stops a node at its traffic cap, which cuts its customers off like any other outage.
LIMITED_STATUS = "limited"


class NodeEntry(TypedDict, total=False):
    """What is remembered about one node; moments are ISO strings in UTC."""

    down_since: str
    up_since: str
    last_sent: str
    notified: bool


@dataclass(slots=True, frozen=True)
class NodeChange:
    name: str
    status: str
    down_since: datetime


@dataclass(slots=True)
class NodeChanges:
    """The next state, and the nodes to announce."""

    state: dict[str, NodeEntry] = field(default_factory=dict)
    down: list[NodeChange] = field(default_factory=list)
    up: list[NodeChange] = field(default_factory=list)


def _truthy(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _moment(raw: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _waited(since: str | None, now: datetime, seconds: int) -> bool:
    moment = _moment(since)
    return moment is not None and (now - moment).total_seconds() >= seconds


def _node_status(node: dict[str, Any]) -> str:
    return str(node.get("status") or node.get("connection_status") or "").strip().lower()


def node_is_down(status: str) -> bool | None:
    """True down, False connected, None when the status says neither (disabled by an admin, unknown)."""
    if status == LIMITED_STATUS:
        return True
    return {"ok": False, "warn": True, "err": True}.get(node_status_kind(status))


def _advance_down(entry: NodeEntry, now: datetime) -> bool:
    """Move a down node's entry forward; True when its outage must be announced now."""
    entry.pop("up_since", None)
    if _moment(entry.get("down_since")) is None:
        entry["down_since"] = now.isoformat()
    if entry.get("notified") or not _waited(entry["down_since"], now, DOWN_CONFIRM_SEC):
        return False
    if entry.get("last_sent") and not _waited(entry["last_sent"], now, THROTTLE_SEC):
        return False
    entry["notified"] = True
    entry["last_sent"] = now.isoformat()
    return True


def _advance_up(entry: NodeEntry, now: datetime) -> bool:
    """Move a connected node's entry forward; True when its recovery must be announced now."""
    if entry.get("notified"):
        entry.setdefault("up_since", now.isoformat())
        if not _waited(entry["up_since"], now, UP_CONFIRM_SEC):
            return False
        entry["notified"] = False
        return True
    return False


def advance(state: dict[str, NodeEntry], nodes: Iterable[dict[str, Any]], now: datetime) -> NodeChanges:
    """Compare the panel's nodes with the saved state. Nodes that left the list or were disabled are dropped."""
    changes = NodeChanges()
    for node in nodes:
        if node.get("id") is None:
            continue
        node_id, status = str(node["id"]), _node_status(node)
        entry: NodeEntry = {**state.get(node_id, {})}
        is_down = node_is_down(status)
        if is_down is None:
            continue
        announce = _advance_down(entry, now) if is_down else _advance_up(entry, now)
        change = NodeChange(str(node.get("name") or f"#{node_id}"), status, _moment(entry.get("down_since")) or now)
        if announce:
            (changes.down if is_down else changes.up).append(change)
        if not is_down and not entry.get("notified"):
            # Connected for good: only the time of the last alert is still needed, to hold back a flapping node.
            if not entry.get("last_sent") or _waited(entry["last_sent"], now, THROTTLE_SEC):
                continue
            entry = {"last_sent": entry["last_sent"]}
        changes.state[node_id] = entry
    return changes


def _status_text(status: str) -> str:
    return "محدود (سقف حجم نود)" if status == LIMITED_STATUS else node_status_fa(status)


def compose_card(changes: list[NodeChange], *, is_down: bool, connected: int, active: int, now: datetime) -> NoticeCard:
    """The nodes that changed, then how many active nodes are connected; no address and no panel error text."""
    many = len(changes) > 1
    if is_down:
        title = "⚠️ نودهای پاسارگارد قطع شدند" if many else "⚠️ نود پاسارگارد قطع شد"
    else:
        title = "✅ نودهای پاسارگارد دوباره وصل شدند" if many else "✅ نود پاسارگارد دوباره وصل شد"
    rows: list[NoticeRow] = []
    for change in changes[:NAMED_NODES_LIMIT]:
        rows.append(NoticeRow("🖥", "نود", change.name, verbatim=True))
        if is_down:
            rows.append(NoticeRow("📛", "وضعیت", _status_text(change.status)))
        rows.append(NoticeRow("🕒", "قطع از", format_date(change.down_since, with_time=True)))
    if len(changes) > NAMED_NODES_LIMIT:
        rows.append(NoticeRow("➕", "نودهای دیگر", format_number(len(changes) - NAMED_NODES_LIMIT)))
    rows.append(NoticeRow("🔗", "نودهای وصل", f"{format_number(connected)} از {format_number(active)}"))
    if not is_down:
        rows.append(NoticeRow("✅", "زمان وصل", format_date(now, with_time=True)))
    return NoticeCard(title, rows)


async def _read_nodes() -> list[dict[str, Any]] | None:
    """The panel's live node list, or None when it cannot be read."""
    try:
        data = await get_pg().request("GET", "/api/nodes", use_cache=False, timeout=NODES_TIMEOUT)
    except (PasarGuardError, httpx.HTTPError, TimeoutError):
        logger.debug("PasarGuard nodes unreadable; node alerts skipped", exc_info=True)
        return None
    nodes = as_list(data, "nodes")
    return [node for node in nodes if isinstance(node, dict)]


def _load_state(raw: str | None) -> dict[str, NodeEntry]:
    try:
        state = json.loads(raw or "{}")
    except ValueError:
        return {}
    if not isinstance(state, dict):
        return {}
    return {str(key): entry for key, entry in state.items() if isinstance(entry, dict)}


async def _forget_state(session: AsyncSession) -> None:
    """Switched off: start fresh when it is switched on again, with no late «connected» message."""
    if _load_state(await get_setting(session, STATE_KEY, "")):
        await session.execute(update(Setting).where(Setting.key == STATE_KEY).values(value="{}"))
        await session.commit()
        clear_settings_cache(0)


async def _claim_changes(session: AsyncSession, nodes: list[dict[str, Any]], now: datetime) -> NodeChanges:
    """Advance the saved state under a row lock and commit, so one change is announced once."""
    await session.rollback()
    await session.execute(
        insert(Setting).values(key=STATE_KEY, value="{}").on_conflict_do_nothing(index_elements=["key"])
    )
    raw = await session.scalar(select(Setting.value).where(Setting.key == STATE_KEY).with_for_update())
    state = _load_state(raw)
    changes = advance(state, nodes, now)
    if changes.state != state:
        value = json.dumps(changes.state, separators=(",", ":"), sort_keys=True)
        await session.execute(update(Setting).where(Setting.key == STATE_KEY).values(value=value))
    await session.commit()
    clear_settings_cache(0)
    return changes


async def check_nodes(session: AsyncSession, *, now: datetime | None = None) -> NodeChanges | None:
    """One check: read the nodes, claim what changed, then tell the owners. None when nothing was checked."""
    if not _truthy(await get_setting(session, SETTING_KEY, SETTING_DEFAULT)):
        await _forget_state(session)
        return None
    # End the read transaction: nothing stays open on the database while the panel answers.
    await session.rollback()
    nodes = await _read_nodes()
    if nodes is None:
        return None
    moment = now or datetime.now(timezone.utc)
    changes = await _claim_changes(session, nodes, moment)
    health = [node_is_down(_node_status(node)) for node in nodes]
    connected, active = health.count(False), len(health) - health.count(None)
    for changed, is_down in ((changes.down, True), (changes.up, False)):
        if changed:
            card = compose_card(changed, is_down=is_down, connected=connected, active=active, now=moment)
            await send_to_owners(card.text(), rich=card.rich(), markup=nodes_markup())
    return changes
