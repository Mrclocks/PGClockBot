"""What a customer may report on: their active services' categories and the configs those reach.

A config is a PasarGuard host, because its name (the host remark) is what the customer sees in
their app. The configs of a service are the hosts of the inbounds of its panel user's groups.
Only services that are in use count: an ended, frozen, staff-held or cancelled service, or a trial, gives no
right to report. The panel is read three times per form (users in one batch, groups and hosts from
the short read cache), never once per service.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan, PlanCategory, UserService
from app.services.pasarguard import PasarGuardError, as_list, get_pg, user_group_ids
from app.services.service_freeze import frozen_service_ids
from app.services.service_hold_guard import held_service_ids
from app.services.service_list_status import ServiceListState, is_inactive, service_list_state
from app.services.service_scope import list_customer_services

logger = logging.getLogger(__name__)

# A customer with more services than this reports on the newest ones; it bounds the panel read.
MAX_SERVICES = 20
# Keeps the bot keyboard and the form state small.
MAX_CONFIGS = 40
NAME_MAX = 48
HOSTS_CACHE_SECONDS = 60.0
NO_CATEGORY_NAME = "سایر سرویس‌ها"
NOT_A_BUYER = "گزارش قطعی فقط برای مشتریانی است که سرویس فعال دارند."
PANEL_UNAVAILABLE = "فهرست کانفیگ‌ها الان در دسترس نیست؛ چند دقیقه بعد دوباره تلاش کنید."
NO_CONFIGS = "برای سرویس‌های شما کانفیگی پیدا نشد؛ از «تیکت جدید» به پشتیبانی پیام دهید."
_PLACEHOLDER = re.compile(r"\{[^{}]*\}")
_SPACES = re.compile(r"\s+")


class OutageOptionsError(ValueError):
    """Why the customer cannot report now (Persian, safe to show)."""


class PanelReader(Protocol):
    async def list_users_by_ids(self, ids: list[int]) -> Any: ...
    async def get_groups(self) -> Any: ...
    async def get_hosts(self, *, cache_max_age: float | None = None, last_good_ok: bool = False) -> list[dict]: ...


@dataclass(frozen=True, slots=True)
class ConfigOption:
    """One name the customer sees; several hosts may share it, a report covers all of them."""

    name: str
    host_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class CategoryOption:
    name: str
    config_indexes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class OutageOptions:
    categories: tuple[CategoryOption, ...]
    configs: tuple[ConfigOption, ...]

    def configs_of(self, category_indexes: Iterable[int]) -> list[int]:
        """Config indexes of the chosen categories, in config order, without repeats."""
        chosen: set[int] = set()
        for index in category_indexes:
            if 0 <= index < len(self.categories):
                chosen.update(self.categories[index].config_indexes)
        return sorted(chosen)


def config_display_name(remark: Any, host_id: int) -> str:
    """The host remark without panel placeholders such as ``{USERNAME}``, on one line."""
    text = _SPACES.sub(" ", _PLACEHOLDER.sub(" ", str(remark or ""))).strip(" -|·")
    return (text or f"کانفیگ {host_id}")[:NAME_MAX]


async def _usable_services(session: AsyncSession, user_id: int, shop_id: int | None) -> list[UserService]:
    services = await list_customer_services(session, user_id, shop_id, listed_only=True, limit=MAX_SERVICES * 2)
    frozen = await frozen_service_ids(session, [int(s.id) for s in services])
    held = await held_service_ids(session, [int(s.id) for s in services])
    now = datetime.now(timezone.utc)
    usable = []
    for service in services:
        state = service_list_state(service, now=now, frozen_ids=frozen, held_ids=held)
        if service.pg_user_id and not is_inactive(state) and state is not ServiceListState.FROZEN:
            usable.append(service)
    return usable[:MAX_SERVICES]


@dataclass(slots=True)
class _Category:
    name: str
    pg_user_ids: set[int] = field(default_factory=set)


async def _categories(session: AsyncSession, services: Sequence[UserService]) -> dict[int, _Category]:
    """Bought (not trial) services by category id; 0 holds services without a category."""
    plan_ids = {int(s.plan_id) for s in services if s.plan_id}
    plans: dict[int, tuple[bool, int, str]] = {}
    if plan_ids:
        rows = await session.execute(
            select(Plan.id, Plan.is_trial, PlanCategory.id, PlanCategory.name)
            .outerjoin(PlanCategory, PlanCategory.id == Plan.category_id)
            .where(Plan.id.in_(plan_ids))
        )
        plans = {int(pid): (bool(trial), int(cid or 0), str(cname or "")) for pid, trial, cid, cname in rows}
    grouped: dict[int, _Category] = {}
    for service in services:
        is_trial, category_id, category_name = plans.get(int(service.plan_id or 0), (False, 0, ""))
        if is_trial:
            continue
        name = category_name.strip() if category_id else NO_CATEGORY_NAME
        grouped.setdefault(category_id, _Category(name or NO_CATEGORY_NAME)).pg_user_ids.add(int(service.pg_user_id))
    return grouped


async def _panel_maps(pg: PanelReader, pg_user_ids: list[int]) -> tuple[dict[int, set[int]], dict[int, set[str]], list[dict]]:
    """(panel user -> group ids, group id -> inbound tags, enabled hosts); one batch of reads."""
    users = as_list(await pg.list_users_by_ids(pg_user_ids), "users")
    user_groups = {int(u["id"]): set(user_group_ids(u)) for u in users if str(u.get("id", "")).isdigit()}
    group_tags: dict[int, set[str]] = {}
    for group in as_list(await pg.get_groups(), "groups"):
        if str(group.get("id", "")).isdigit() and not group.get("is_disabled"):
            group_tags[int(group["id"])] = {str(tag) for tag in group.get("inbound_tags") or []}
    hosts = [
        h for h in as_list(await pg.get_hosts(cache_max_age=HOSTS_CACHE_SECONDS), "hosts")
        if str(h.get("id", "")).isdigit() and not h.get("is_disabled") and h.get("inbound_tag")
    ]
    return user_groups, group_tags, hosts


def _category_tags(category: _Category, user_groups: dict[int, set[int]], group_tags: dict[int, set[str]]) -> set[str]:
    return {tag for uid in category.pg_user_ids for gid in user_groups.get(uid, ()) for tag in group_tags.get(gid, ())}


def _build(
    categories: dict[int, _Category],
    user_groups: dict[int, set[int]],
    group_tags: dict[int, set[str]],
    hosts: list[dict],
) -> OutageOptions:
    ordered = sorted(categories.items(), key=lambda item: (item[0] == 0, item[1].name))
    tags_by_category = [(category.name, _category_tags(category, user_groups, group_tags)) for _cid, category in ordered]
    reachable = set().union(*(tags for _name, tags in tags_by_category))
    names: dict[str, list[tuple[int, str]]] = {}
    for host in hosts:
        if str(host["inbound_tag"]) in reachable:
            name = config_display_name(host.get("remark"), int(host["id"]))
            names.setdefault(name, []).append((int(host["id"]), str(host["inbound_tag"])))
    entries = list(names.items())[:MAX_CONFIGS]
    configs = tuple(ConfigOption(name, tuple(host_id for host_id, _tag in pairs)) for name, pairs in entries)
    category_options = []
    for name, tags in tags_by_category:
        indexes = tuple(i for i, (_name, pairs) in enumerate(entries) if any(tag in tags for _hid, tag in pairs))
        if indexes:
            category_options.append(CategoryOption(name, indexes))
    return OutageOptions(tuple(category_options), configs)


async def customer_outage_options(
    session: AsyncSession, user_id: int, shop_id: int | None, *, pg: PanelReader | None = None
) -> OutageOptions:
    """The categories and configs this customer may report on; ``OutageOptionsError`` says why not."""
    services = await _usable_services(session, user_id, shop_id)
    categories = await _categories(session, services)
    if not categories:
        raise OutageOptionsError(NOT_A_BUYER)
    pg_user_ids = sorted({uid for category in categories.values() for uid in category.pg_user_ids})
    try:
        user_groups, group_tags, hosts = await _panel_maps(pg or get_pg(), pg_user_ids)
    except (PasarGuardError, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        logger.warning("outage options: panel read failed user=%s", user_id, exc_info=True)
        raise OutageOptionsError(PANEL_UNAVAILABLE) from None
    options = _build(categories, user_groups, group_tags, hosts)
    if not options.configs:
        raise OutageOptionsError(NO_CONFIGS)
    return options
