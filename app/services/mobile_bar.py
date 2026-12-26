"""The phone bottom bar's page order and size, chosen by the owner in System settings → «ظاهر و برند».

The setting holds up to ``DOCK_SLOTS`` page keys from the sidebar registry. Each viewer still sees only
pages their sidebar offers: a chosen page they may not open is skipped and the default order fills its
place (``panel_nav.build_dock``). «تنظیمات» always closes the bar. The size is one for everybody: icons with their
names, or the icons alone.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.db_safe import rollback_quiet
from app.services.panel_nav import DOCK_SLOTS, LEGACY_DOCK_KEYS, DockChoice, dock_choices
from app.services.users import get_setting_values, set_settings_bulk

logger = logging.getLogger(__name__)

SETTING_KEY = "panel_mobile_bar"
SIZE_KEY = "panel_mobile_bar_size"
SIZE_FULL = "full"
SIZE_COMPACT = "compact"
SIZES = (SIZE_FULL, SIZE_COMPACT)
AUTO = ""
# The bar is drawn on every panel page; the saved look is read from the database at most this often.
_CACHE_TTL_SEC = 30.0

UNKNOWN_PAGE = "یکی از صفحه‌های انتخاب‌شده معتبر نیست."
DUPLICATE_PAGE = "هر صفحه را فقط یک بار انتخاب کنید."
UNKNOWN_SIZE = "مدل نوار معتبر نیست."


@dataclass(frozen=True, slots=True)
class BarLook:
    """How the bar is drawn: the owner's page order (empty for the default one) and whether it shows icons alone."""

    order: tuple[str, ...] = ()
    compact: bool = False


DEFAULT_LOOK = BarLook()
_cache: tuple[float, BarLook] | None = None


@dataclass(frozen=True, slots=True)
class MobileBarForm:
    """What the settings box shows: the saved slots (``AUTO`` for empty ones) and the pages to choose from,
    grouped by sidebar section in sidebar order, and the size in use."""

    slots: tuple[str, ...]
    groups: tuple[tuple[str, tuple[DockChoice, ...]], ...]
    compact: bool = False


def _grouped(choices: Iterable[DockChoice]) -> tuple[tuple[str, tuple[DockChoice, ...]], ...]:
    groups: dict[str, list[DockChoice]] = {}
    for choice in choices:
        groups.setdefault(choice.section, []).append(choice)
    return tuple((section, tuple(items)) for section, items in groups.items())


def _choice_keys() -> frozenset[str]:
    return frozenset(choice.key for choice in dock_choices())


def parse_bar_order(raw: str | None) -> tuple[str, ...]:
    """Saved keys in order; unknown, repeated or extra keys (an older release, a hand edit) are left out."""
    known = _choice_keys()
    order: list[str] = []
    for part in str(raw or "").split(","):
        key = LEGACY_DOCK_KEYS.get(part.strip(), part.strip())
        if key in known and key not in order:
            order.append(key)
    return tuple(order[:DOCK_SLOTS])


def clean_bar_slots(values: Iterable[object]) -> tuple[str, ...]:
    """The chosen pages in slot order, empty slots dropped; raises ``ValueError`` for an unknown or repeated page."""
    known = _choice_keys()
    chosen: list[str] = []
    for value in list(values)[:DOCK_SLOTS]:
        key = str(value or "").strip()
        if key == AUTO:
            continue
        if key not in known:
            raise ValueError(UNKNOWN_PAGE)
        if key in chosen:
            raise ValueError(DUPLICATE_PAGE)
        chosen.append(key)
    return tuple(chosen)


def invalidate_bar_cache() -> None:
    global _cache
    _cache = None


async def _read_look(session: AsyncSession) -> BarLook:
    saved = await get_setting_values(session, {SETTING_KEY: "", SIZE_KEY: SIZE_FULL})
    return BarLook(order=parse_bar_order(saved[SETTING_KEY]), compact=saved[SIZE_KEY] == SIZE_COMPACT)


async def load_bar_look(session: AsyncSession) -> BarLook:
    """The owner's look of the bar, cached briefly; the default look on any failure."""
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < _CACHE_TTL_SEC:
        return _cache[1]
    try:
        look = await _read_look(session)
    except Exception:
        # Display only: the page keeps working with the default bar.
        logger.warning("mobile bar look load failed; using the default bar", exc_info=True)
        await rollback_quiet(session)
        return DEFAULT_LOOK
    _cache = (now, look)
    return look


async def load_bar_form(session: AsyncSession) -> MobileBarForm:
    look = await _read_look(session)
    slots = look.order + (AUTO,) * (DOCK_SLOTS - len(look.order))
    return MobileBarForm(slots=slots, groups=_grouped(dock_choices()), compact=look.compact)


def clean_bar_size(value: object) -> str:
    size = str(value or "").strip()
    if size not in SIZES:
        raise ValueError(UNKNOWN_SIZE)
    return size


async def save_bar(session: AsyncSession, values: Iterable[object], *, size: object = None) -> tuple[str, ...]:
    """Validate and store the chosen slots (empty means the default order), and the size when one is given; returns
    the stored order."""
    order = clean_bar_slots(values)
    changes = {SETTING_KEY: ",".join(order)}
    if size is not None:
        changes[SIZE_KEY] = clean_bar_size(size)
    await set_settings_bulk(session, changes)
    invalidate_bar_cache()
    return order
