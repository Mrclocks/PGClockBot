"""Reading and checking the lucky wheel's settings form, and what each prize's weight means as a chance.

The web form shows one «فاصلهٔ بین دو چرخش» with a unit; it is stored in the two existing keys the wheel reads
(seconds below a day, whole days from a day up), so the bot's editor and older releases keep working.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from app.db.models import LuckyWheelPrize
from app.services.lucky_wheel_settings import (
    MAX_COOLDOWN,
    MAX_DAILY_LIMIT,
    MAX_FREE_SPINS_DAILY,
    MAX_INTERVAL_DAYS,
    MAX_MIN_WALLET,
    MAX_SPIN_COST,
    SETTING_COOLDOWN,
    SETTING_DAILY_LIMIT,
    SETTING_FREE_SPINS_DAILY,
    SETTING_INTERVAL_DAYS,
    SETTING_MIN_WALLET,
    SETTING_SPIN_COST,
    SETTING_WHEEL_ENABLED,
)
from app.services.numbers import normalize_number_text, to_fa_digits

# More slices than this are too thin to read; the prizes are then shown as a list.
WHEEL_SEGMENT_LIMIT = 16

GAP_SECONDS = {"minutes": 60, "hours": 3600, "days": 86_400}
GAP_UNIT_LABELS = {"minutes": "دقیقه", "hours": "ساعت", "days": "روز"}
DEFAULT_GAP_UNIT = "hours"
# The most wins a prize cap can hold; empty means no cap.
MAX_PRIZE_CAP = 1_000_000
_ON = {"1", "on", "true", "yes"}


@dataclass(slots=True, frozen=True)
class SpinGap:
    """The wait between two spins of one customer, as the form shows it."""

    value: int
    unit: str


@dataclass(slots=True, frozen=True)
class WheelSettingsForm:
    """The wheel settings form as posted: raw text, checked by ``wheel_settings_values``."""

    enabled: str
    spin_cost: str
    daily_limit: str
    gap_value: str
    gap_unit: str
    free_spins_daily: str
    min_wallet: str


def whole_number(raw: Any, *, label: str, low: int, high: int) -> int:
    """A whole number in ``[low, high]`` from form text (Persian digits too), or a ``ValueError`` naming the field."""
    text = normalize_number_text(str(raw if raw is not None else ""))
    if not text.isdigit() or not low <= int(text) <= high:
        raise ValueError(f"«{label}» باید عددی صحیح از {to_fa_digits(low)} تا {to_fa_digits(high)} باشد.")
    return int(text)


def spin_gap(cooldown_seconds: int, interval_days: int) -> SpinGap:
    """The stored gap in the largest unit that shows it exactly; the wheel waits for the longer of the two keys."""
    if interval_days > 0 and interval_days * GAP_SECONDS["days"] >= cooldown_seconds:
        return SpinGap(interval_days, "days")
    if cooldown_seconds <= 0:
        return SpinGap(0, DEFAULT_GAP_UNIT)
    for unit in ("hours", "minutes"):
        if cooldown_seconds % GAP_SECONDS[unit] == 0:
            return SpinGap(cooldown_seconds // GAP_SECONDS[unit], unit)
    # Seconds that are not whole minutes (set from the bot) round up, so the shown wait is never shorter.
    return SpinGap(-(-cooldown_seconds // GAP_SECONDS["minutes"]), "minutes")


def gap_settings(raw_value: Any, raw_unit: Any) -> dict[str, str]:
    """The two stored keys for a gap of ``raw_value`` ``raw_unit``."""
    unit = str(raw_unit or "")
    if unit not in GAP_SECONDS:
        raise ValueError("واحد فاصلهٔ بین دو چرخش نامعتبر است.")
    if unit == "days":
        days = whole_number(raw_value, label="فاصلهٔ بین دو چرخش", low=0, high=MAX_INTERVAL_DAYS)
        return {SETTING_COOLDOWN: "0", SETTING_INTERVAL_DAYS: str(days)}
    most = MAX_COOLDOWN // GAP_SECONDS[unit]
    value = whole_number(raw_value, label=f"فاصلهٔ بین دو چرخش ({GAP_UNIT_LABELS[unit]})", low=0, high=most)
    return {SETTING_COOLDOWN: str(value * GAP_SECONDS[unit]), SETTING_INTERVAL_DAYS: "0"}


def wheel_settings_values(form: WheelSettingsForm) -> dict[str, str]:
    """The settings to store for a posted form; a ``ValueError`` says which field is wrong and why."""
    daily = whole_number(form.daily_limit, label="سقف چرخش در روز", low=0, high=MAX_DAILY_LIMIT)
    free = whole_number(form.free_spins_daily, label="چرخش رایگان هر روز", low=0, high=MAX_FREE_SPINS_DAILY)
    if daily and free > daily:
        raise ValueError("«چرخش رایگان هر روز» از «سقف چرخش در روز» بیشتر است و بخشی از آن هرگز استفاده نمی‌شود.")
    return {
        SETTING_WHEEL_ENABLED: "1" if str(form.enabled or "").strip().lower() in _ON else "0",
        SETTING_SPIN_COST: str(whole_number(form.spin_cost, label="هزینهٔ هر چرخش", low=0, high=MAX_SPIN_COST)),
        SETTING_DAILY_LIMIT: str(daily),
        SETTING_FREE_SPINS_DAILY: str(free),
        SETTING_MIN_WALLET: str(whole_number(form.min_wallet, label="حداقل موجودی کیف پول", low=0, high=MAX_MIN_WALLET)),
        **gap_settings(form.gap_value, form.gap_unit),
    }


def optional_cap(raw: Any, *, label: str) -> int | None:
    """A prize's win cap: empty is no cap; otherwise at least one (zero would only hide the prize)."""
    if not str(raw if raw is not None else "").strip():
        return None
    return whole_number(raw, label=label, low=1, high=MAX_PRIZE_CAP)


def is_in_pool(prize: Any) -> bool:
    """Whether the wheel can land on ``prize`` now: on, weighted, not removed and not out of wins."""
    if getattr(prize, "archived", False) or not getattr(prize, "enabled", False) or int(prize.weight or 0) <= 0:
        return False
    cap = getattr(prize, "max_wins_global", None)
    return cap is None or int(prize.win_count or 0) < int(cap)


def prize_chances(prizes: Iterable[Any]) -> dict[int, float]:
    """Each pool prize's chance in percent: its weight over the pool's total weight."""
    pool = [p for p in prizes if is_in_pool(p)]
    total = sum(int(p.weight) for p in pool)
    return {int(p.id): 100 * int(p.weight) / total for p in pool} if total else {}


def chance_label(percent: float) -> str:
    """A chance for the panel in Persian digits: one decimal at most, and a floor instead of a misleading ۰."""
    if percent < 0.1:
        return "کمتر از ۰٫۱٪"
    text = f"{percent:.1f}".rstrip("0").rstrip(".")
    return to_fa_digits(text).replace(".", "٫") + "٪"


def prize_chance_labels(prizes: Iterable[Any]) -> dict[int, str]:
    """``prize_chances`` ready to show next to each prize."""
    return {prize_id: chance_label(percent) for prize_id, percent in prize_chances(prizes).items()}


def wheel_segments(pool: Sequence[LuckyWheelPrize]) -> list[dict[str, Any]]:
    """The slices of the drawn wheel in prize order; empty when the pool is too large to draw."""
    if len(pool) > WHEEL_SEGMENT_LIMIT:
        return []
    return [{"id": int(p.id), "label": p.label, "empty": p.prize_type == "none"} for p in pool]
