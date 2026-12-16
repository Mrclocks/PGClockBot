"""Classify PasarGuard node statuses and summarize node health for dashboards.

An admin can disable a node on purpose. A disabled node is a management state, not a
connection failure, so it is counted on its own and never makes the health of the
active nodes red.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

NodeKind = Literal["ok", "warn", "err", "disabled", "neutral"]
NodeOverall = Literal["ok", "warn", "err", "neutral"]

_DISABLED_NODE = frozenset({"disabled"})
_OK_NODE = frozenset({"connected", "online", "healthy", "active"})
_ERR_NODE = frozenset({"error", "offline", "unhealthy", "disconnected"})
_WARN_NODE = frozenset({"pending", "waiting", "connecting"})


def node_status_kind(status: Any) -> NodeKind:
    """Map a raw panel node status to the tone the dashboards show."""
    st = str(status or "").strip().lower()
    if st in _DISABLED_NODE:
        return "disabled"
    if st in _OK_NODE:
        return "ok"
    if st in _ERR_NODE or "disconnect" in st or "offline" in st:
        return "err"
    if st in _WARN_NODE or "connect" in st:
        return "warn"
    return "neutral"


@dataclass(slots=True, frozen=True)
class NodeHealth:
    """Counts of nodes by kind; ``active`` excludes nodes an admin disabled."""

    total: int
    active: int
    connected: int
    warn: int
    err: int
    disabled: int

    @property
    def overall(self) -> NodeOverall:
        if self.err:
            return "err"
        if self.warn:
            return "warn"
        if not self.active:
            return "neutral"
        return "ok"


def summarize_node_kinds(kinds: Iterable[str]) -> NodeHealth:
    """Count node kinds in one pass; disabled nodes stay out of the active health figures."""
    counts = {"ok": 0, "warn": 0, "err": 0, "disabled": 0}
    total = 0
    for kind in kinds:
        total += 1
        if kind in counts:
            counts[kind] += 1
    return NodeHealth(
        total=total,
        active=total - counts["disabled"],
        connected=counts["ok"],
        warn=counts["warn"],
        err=counts["err"],
        disabled=counts["disabled"],
    )
