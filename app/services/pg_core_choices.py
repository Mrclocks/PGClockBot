"""The cores a node can run, for the picker of the node form."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.services.pasarguard import PasarGuardError
from app.services.pg_access import staff_pg_action

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CoreChoice:
    id: int
    name: str
    kind: str


async def core_choices(client: Any, staff: dict[str, Any]) -> list[CoreChoice] | None:
    """Every core by name, or ``None`` when the role may not list them or the panel does not answer.

    The form then asks for the core's number, so a missing list never blocks saving a node.
    """
    if not staff_pg_action(staff, "cores", "read_simple"):
        return None
    try:
        rows = await client.get_cores_simple()
    except (PasarGuardError, httpx.HTTPError):
        logger.warning("core list for the node form is not available", exc_info=True)
        return None
    return [
        CoreChoice(id=int(row["id"]), name=str(row.get("name") or row["id"]), kind=str(row.get("type") or ""))
        for row in rows
        if isinstance(row, Mapping) and row.get("id")
    ]
