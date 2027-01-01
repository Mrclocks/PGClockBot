"""Which plan of the new shop a service, an old order or a discount code of the old bot belongs to.

The old bots tie a service to its plan by name only, and two plans often share one. The panel, the volume, the
period and the price tell them apart. What fits no plan, or several equally well, is not guessed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from app.services.bot_migration.source_data import SourceCode, SourcePlan, SourceService

_Terms = tuple[float, int]
_NAME_LIMIT = 128  # a plan's name is cut to the column here, so the service's copy of it is too


@dataclass(frozen=True, slots=True)
class PlannedPlan:
    source: SourcePlan
    group_ids: tuple[int, ...]
    is_active: bool


def is_sold_on(plan: SourcePlan, panel_code: str) -> bool:
    return plan.panel_codes is None or panel_code in plan.panel_codes


def _terms(volume_gb: float | None, days: int | None) -> _Terms | None:
    """Volume and period in a comparable form; None when the old bot kept no volume. 0 = unlimited."""
    return None if volume_gb is None or days is None else (round(volume_gb, 2), days)


def _plan_terms(plan: SourcePlan) -> _Terms:
    return round(plan.data_limit_gb or 0.0, 2), plan.duration_days


class PlanMatcher:
    """Finds the plan of a service; equal questions are answered once, because a shop has few plans."""

    def __init__(self, plans: Sequence[PlannedPlan]) -> None:
        self._plans = [plan.source for plan in plans]
        self._by_name: defaultdict[str, list[int]] = defaultdict(list)
        for index, plan in enumerate(self._plans):
            self._by_name[plan.name].append(index)
        self._by_code = {plan.code: index for index, plan in enumerate(self._plans)}
        self._known: dict[tuple[str, str, _Terms | None, int | None], int | None] = {}

    def find(self, service: SourceService) -> int | None:
        """The position of the service's plan, or None."""
        if (named := self.by_code(service.plan_code)) is not None:
            return named
        terms = _terms(service.volume_gb, service.duration_days)
        key = (service.panel_code, service.product_name[:_NAME_LIMIT], terms, service.price)
        if key not in self._known:
            self._known[key] = self._find(*key)
        return self._known[key]

    def by_code(self, code: str) -> int | None:
        """The position of the plan with this code; None when there is none."""
        return self._by_code.get(code) if code else None

    def _find(self, panel_code: str, name: str, terms: _Terms | None, price: int | None) -> int | None:
        named = [index for index in self._by_name.get(name, ()) if is_sold_on(self._plans[index], panel_code)]
        if named:
            return self._narrow(named, terms, price)
        same_terms = [
            index for index, plan in enumerate(self._plans)
            if _plan_terms(plan) == terms and not plan.is_for_representatives and is_sold_on(plan, panel_code)
        ]
        return same_terms[0] if len(same_terms) == 1 else None

    def _narrow(self, found: list[int], terms: _Terms | None, price: int | None) -> int | None:
        """One of several plans with the same name; a rule that none of them meets is passed over."""
        rules = (
            lambda plan: _plan_terms(plan) == terms,
            lambda plan: plan.price == price,
            lambda plan: not plan.is_for_representatives,
        )
        for rule in rules:
            found = [index for index in found if rule(self._plans[index])] or found
        return found[0] if len(found) == 1 else None


def is_limited_to_plans(code: SourceCode) -> bool:
    return any(limit is not None for limit in (code.plan_codes, code.panel_codes, code.categories))


def plans_of_code(code: SourceCode, plans: Sequence[PlannedPlan]) -> list[int] | None:
    """Positions of the plans a code may be used on; None = every plan, so later plans are included too."""
    if not is_limited_to_plans(code):
        return None
    for_customers = [index for index, plan in enumerate(plans) if not plan.source.is_for_representatives]
    allowed = [index for index in for_customers if _may_use(code, plans[index].source)]
    # Being tied to the one panel that moved is no limit any more.
    is_panel_limit = code.plan_codes is None and code.categories is None
    return None if is_panel_limit and allowed and allowed == for_customers else allowed


def _may_use(code: SourceCode, plan: SourcePlan) -> bool:
    if code.plan_codes is not None and plan.code not in code.plan_codes:
        return False
    if code.categories is not None and not code.categories & set(plan.categories):
        return False
    return code.panel_codes is None or any(is_sold_on(plan, panel) for panel in code.panel_codes)
