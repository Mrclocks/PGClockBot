"""Whether one representative package is larger or smaller than another."""

from __future__ import annotations

from app.db.models import ResellerPlan

RELATION_CURRENT = "current"
RELATION_UPGRADE = "upgrade"
RELATION_DOWNGRADE = "downgrade"
RELATION_OTHER = "other"
RELATION_LABELS = {
    RELATION_CURRENT: "بستهٔ فعلی",
    RELATION_UPGRADE: "ارتقا",
    RELATION_DOWNGRADE: "تنزل",
    RELATION_OTHER: "تغییر بسته",
}


def _rank(value: int) -> float:
    return float("inf") if value <= 0 else float(value)


def package_relation(current: ResellerPlan | None, target: ResellerPlan) -> str:
    if current is None or int(target.id) == int(current.id):
        return RELATION_CURRENT
    cur = (_rank(int(current.included_users or 0)), _rank(int(current.included_gb or 0)))
    new = (_rank(int(target.included_users or 0)), _rank(int(target.included_gb or 0)))
    if new == cur:
        return RELATION_UPGRADE if int(target.price or 0) > int(current.price or 0) else RELATION_OTHER
    if all(n >= c for n, c in zip(new, cur, strict=True)):
        return RELATION_UPGRADE
    if all(n <= c for n, c in zip(new, cur, strict=True)):
        return RELATION_DOWNGRADE
    return RELATION_OTHER
