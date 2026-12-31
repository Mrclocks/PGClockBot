"""Plans whose PasarGuard group or template is not what it was, and how they are linked again.

A plan stores ids, and a panel that was installed anew gives the same ids to other groups. The bot therefore
remembers the names (in a setting, so a backup holds them) and the review after a restore compares with them.
Every write names the value it replaces: running an answer twice, or after someone corrected a plan, changes
nothing more.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import httpx
from sqlalchemy import null, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPackage, Plan, PlanCategory, PlanCategorySales, ResellerPlan, ResellerSetting, Setting
from app.services.panel_match import PanelUnreadable, signs_in_as_owner
from app.services.pasarguard import PasarGuardError, parse_group_ids
from app.services.pg_read_cache import uncached_reads
from app.services.users import clear_settings_cache, get_setting, on, set_setting

logger = logging.getLogger(__name__)

NAMES_KEY = "panel_link_names"
GROUPS, TEMPLATES = "groups", "templates"
CUSTOM_PLAN = "پلن دلخواه"
CUSTOM_ENABLED = "custom_plan_enabled"
CUSTOM_KEYS = {TEMPLATES: "custom_plan_template_id", GROUPS: "custom_plan_group_ids"}
SETTINGS_PLACE = "settings"
FORBIDDEN = 403
READ_TIMEOUT_SECONDS = 20.0
PLACE_LIMIT = 5000

Names = dict[int, str]


class Trust(Enum):
    """How much an id alone says about the panel the bot is connected to."""

    # A service proved the panel: an id is the same group, even when it was renamed.
    IDS = "ids"
    # Nothing proves or denies it: only a name that is known to differ counts.
    NAMES_IF_KNOWN = "names_if_known"
    # The owner said it is another panel: an id without its old name means nothing.
    NAMES = "names"


@dataclass(frozen=True, slots=True)
class PanelNames:
    """The panel's groups and templates by id; None for a kind this login may not read."""

    groups: Names | None = None
    templates: Names | None = None
    # False when the login is limited: groups of shops may be hidden from it, which is not the same as missing.
    is_complete: bool = True

    def of(self, kind: str) -> Names | None:
        return self.groups if kind == GROUPS else self.templates


@dataclass(frozen=True, slots=True)
class _Table:
    """Where one kind of plan keeps its link, and the column that takes it off sale."""

    model: Any
    row_id: Any
    on_sale: Any
    columns: Mapping[str, Any]


TABLES: dict[str, _Table] = {
    "plans": _Table(Plan, Plan.id, Plan.is_active, {TEMPLATES: Plan.pg_template_id, GROUPS: Plan.pg_group_ids}),
    "categories": _Table(
        PlanCategorySales, PlanCategorySales.category_id, PlanCategorySales.custom_enabled,
        {TEMPLATES: PlanCategorySales.custom_template_id, GROUPS: PlanCategorySales.custom_group_ids},
    ),
    "packages": _Table(ResellerPlan, ResellerPlan.id, ResellerPlan.is_active, {GROUPS: ResellerPlan.pg_group_ids}),
    "child_packages": _Table(ChildPackage, ChildPackage.id, ChildPackage.is_active, {GROUPS: ChildPackage.pg_group_ids}),
}


@dataclass(frozen=True, slots=True)
class Link:
    """One stored link: ``row_id`` is the row, or the shop (0: the main bot) for the custom-plan settings."""

    place: str
    row_id: int
    name: str
    kind: str
    value: str


@dataclass(slots=True)
class BrokenLinks:
    """What the review asks about. A row is place, row id, kind, stored value, and the value to put (or "")."""

    names: list[str] = field(default_factory=list)
    rows: list[tuple[str, int, str, str, str]] = field(default_factory=list)

    @property
    def fixable(self) -> int:
        return sum(1 for row in self.rows if row[4])


async def _names_of(read: Any) -> Names | None:
    try:
        rows = await read()
    except PasarGuardError as exc:
        if exc.status_code == FORBIDDEN:
            return None
        raise
    return {int(row["id"]): str(row.get("name") or "").strip() for row in rows if row.get("id") is not None}


async def read_panel_names(pg: Any) -> PanelNames:
    """Both lists fresh from the panel; ``PanelUnreadable`` when it does not answer."""
    try:
        with uncached_reads():
            groups, templates, is_owner = await asyncio.wait_for(
                asyncio.gather(
                    _names_of(pg.get_groups_simple), _names_of(pg.get_user_templates_simple), signs_in_as_owner(pg),
                ),
                READ_TIMEOUT_SECONDS,
            )
    except (PasarGuardError, httpx.HTTPError, asyncio.TimeoutError, OSError) as exc:
        raise PanelUnreadable from exc
    return PanelNames(groups, templates, is_complete=is_owner)


def _encoded(names: PanelNames, before: Mapping[str, Names]) -> str:
    """The current names; what a limited login cannot see keeps the name seen last."""
    kinds = {
        kind: (names.of(kind) or {}) if names.is_complete and names.of(kind) is not None
        else {**before[kind], **(names.of(kind) or {})}
        for kind in (GROUPS, TEMPLATES)
    }
    return json.dumps(kinds, ensure_ascii=False, sort_keys=True)


async def stored_names(session: AsyncSession) -> dict[str, Names]:
    """The names as last seen; empty before the first look or when the setting is damaged."""
    try:
        data = json.loads(await get_setting(session, NAMES_KEY) or "{}")
        return {kind: {int(key): str(name) for key, name in (data.get(kind) or {}).items()} for kind in (GROUPS, TEMPLATES)}
    except (ValueError, AttributeError):
        logger.warning("the remembered panel names are unreadable", exc_info=True)
        return {GROUPS: {}, TEMPLATES: {}}


async def remember_names(session: AsyncSession, pg: Any) -> None:
    """Store the panel's current names; writes only when something changed."""
    names = await read_panel_names(pg)
    before = await stored_names(session)
    value = _encoded(names, before)
    if value != _encoded(PanelNames(), before):
        await set_setting(session, NAMES_KEY, value)


def _link(place: str, row_id: int, name: str, template: object, groups: object) -> Link | None:
    """A template wins over groups, as when a plan is sold."""
    if str(template or "").strip() not in ("", "0"):
        return Link(place, row_id, name, TEMPLATES, str(template).strip())
    if parse_group_ids(str(groups or "")):
        return Link(place, row_id, name, GROUPS, str(groups))
    return None


async def _custom_plan_links(session: AsyncSession, *, platform_only: bool) -> list[Link]:
    keys = [CUSTOM_ENABLED, *CUSTOM_KEYS.values()]
    shops: dict[int, dict[str, str]] = {}
    for key, value in await session.execute(select(Setting.key, Setting.value).where(Setting.key.in_(keys))):
        shops.setdefault(0, {})[key] = value
    if not platform_only:
        rows = await session.execute(
            select(ResellerSetting.reseller_user_id, ResellerSetting.key, ResellerSetting.value)
            .where(ResellerSetting.key.in_(keys)).limit(PLACE_LIMIT)
        )
        for shop_id, key, value in rows:
            shops.setdefault(int(shop_id), {})[key] = value
    links = [
        _link(SETTINGS_PLACE, shop_id, CUSTOM_PLAN, values.get(CUSTOM_KEYS[TEMPLATES]), values.get(CUSTOM_KEYS[GROUPS]))
        for shop_id, values in shops.items() if on(values.get(CUSTOM_ENABLED))
    ]
    return [link for link in links if link]


def _plan_sources(*, platform_only: bool) -> dict[str, Any]:
    """Id, name, template and groups of every row on sale, by table."""
    plans = select(Plan.id, Plan.name, Plan.pg_template_id, Plan.pg_group_ids).where(
        # Groups the panel picks itself are not looked up by id.
        Plan.is_active.is_(True), or_(Plan.pg_template_id.is_not(None), Plan.pg_panel_groups.is_(False)),
    )
    categories = select(
        PlanCategorySales.category_id, PlanCategory.name, PlanCategorySales.custom_template_id,
        PlanCategorySales.custom_group_ids,
    ).join(PlanCategory, PlanCategory.id == PlanCategorySales.category_id).where(PlanCategorySales.custom_enabled.is_(True))
    if platform_only:
        return {
            "plans": plans.where(Plan.owner_reseller_id.is_(None)),
            "categories": categories.where(PlanCategory.owner_reseller_id.is_(None)),
        }
    return {
        "plans": plans,
        "categories": categories,
        # Only a package that limits its representatives to its groups uses them.
        "packages": select(ResellerPlan.id, ResellerPlan.name, null(), ResellerPlan.pg_group_ids)
        .where(ResellerPlan.is_active.is_(True), ResellerPlan.limit_to_groups.is_(True)),
        "child_packages": select(ChildPackage.id, ChildPackage.name, null(), ChildPackage.pg_group_ids)
        .where(ChildPackage.is_active.is_(True)),
    }


async def _links(session: AsyncSession, *, platform_only: bool) -> list[Link]:
    """Every link that is on sale, of the main bot and, unless ``platform_only``, of every shop."""
    found: list[Link | None] = []
    for place, query in _plan_sources(platform_only=platform_only).items():
        rows = await session.execute(query.order_by(TABLES[place].row_id).limit(PLACE_LIMIT))
        found += [_link(place, int(row_id), str(name), template, groups) for row_id, name, template, groups in rows]
    return [*(link for link in found if link), *await _custom_plan_links(session, platform_only=platform_only)]


def _is_sound(item: int, current: Names, remembered: Names, trust: Trust) -> bool:
    """Whether this id still means the group or template the plan was made for."""
    if item not in current:
        return False
    if trust is Trust.IDS:
        return True
    name = remembered.get(item)
    return trust is Trust.NAMES_IF_KNOWN if not name else current[item] == name


def _new_value(ids: Sequence[int], current: Names, remembered: Names, trust: Trust) -> str:
    """The same names as ids of this panel; empty when one of them is unknown or not unique."""
    by_name: dict[str, list[int]] = {}
    for item, name in current.items():
        by_name.setdefault(name, []).append(item)
    new: list[int] = []
    for item in ids:
        if _is_sound(item, current, remembered, trust):
            new.append(item)
            continue
        name = remembered.get(item)
        same_name = by_name.get(name, []) if name else []
        if len(same_name) != 1:
            return ""
        new.append(same_name[0])
    return ",".join(str(item) for item in dict.fromkeys(new))


async def find_broken_links(session: AsyncSession, pg: Any, trust: Trust) -> BrokenLinks:
    """Links on sale whose group or template the panel lacks, or has under another name as far as ``trust`` asks."""
    names = await read_panel_names(pg)
    remembered = await stored_names(session)
    broken = BrokenLinks()
    for link in await _links(session, platform_only=not names.is_complete):
        current = names.of(link.kind)
        if current is None:
            continue
        ids, known = parse_group_ids(link.value), remembered[link.kind]
        if all(_is_sound(item, current, known, trust) for item in ids):
            continue
        broken.names.append(link.name)
        broken.rows.append((link.place, link.row_id, link.kind, link.value, _new_value(ids, current, known, trust)))
    await session.commit()
    return broken


async def _write_custom_plan(session: AsyncSession, shop_id: int, kind: str, old: str, new: str) -> None:
    model = ResellerSetting if shop_id else Setting
    scope = [ResellerSetting.reseller_user_id == shop_id] if shop_id else []
    stored = await session.scalar(select(model.value).where(model.key == CUSTOM_KEYS[kind], *scope).with_for_update())
    if stored != old:
        return
    key, value = (CUSTOM_KEYS[kind], new) if new else (CUSTOM_ENABLED, "0")
    await session.execute(
        update(model).where(model.key == key, *scope).values(value=value), execution_options={"synchronize_session": False},
    )


async def _write(session: AsyncSession, row: Sequence[Any], *, relink: bool) -> None:
    place, row_id, kind, old, new = row
    if place == SETTINGS_PLACE:
        await _write_custom_plan(session, int(row_id), kind, old, new if relink else "")
        return
    table = TABLES[place]
    column = table.columns[kind]
    is_number = kind == TEMPLATES
    change = {column: int(new) if is_number else new} if relink and new else {table.on_sale: False}
    await session.execute(
        update(table.model).where(table.row_id == row_id, column == (int(old) if is_number else old)).values(change),
        execution_options={"synchronize_session": False},
    )


async def _save(session: AsyncSession, rows: Iterable[Sequence[Any]], *, relink: bool) -> None:
    for row in rows:
        await _write(session, row, relink=relink)


async def switch_off_links(session: AsyncSession, rows: Iterable[Sequence[Any]]) -> None:
    """Take these plans off sale; their links stay for the owner to correct."""
    await _save(session, rows, relink=False)
    await session.commit()
    clear_settings_cache()


async def relink_by_name(session: AsyncSession, pg: Any, rows: Iterable[Sequence[Any]]) -> None:
    """Link each plan to the groups of the same name, and take off sale the ones that have none.

    The remembered names change in the same transaction: from now on the stored ids mean this panel's groups.
    """
    names = await read_panel_names(pg)
    value = _encoded(names, await stored_names(session))
    await _save(session, rows, relink=True)
    # Commits together with the links.
    await set_setting(session, NAMES_KEY, value)
    clear_settings_cache()
