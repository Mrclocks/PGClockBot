"""A status row's badge sits at the row's edge unless it has to line up with a badge beside an arrow."""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[1]
HUB = '{% from "_settings_hub.html" import status_hub %}{{ status_hub(groups) }}'


def _row(key: str, *, badge: bool = False, action: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"key": key, "label": key, "icon": "bot", "tone": "ok", "summary": "-"}
    if badge:
        row.update(tone_label="عادی", badge_class="badge-ok")
    if action:
        row["action"] = action
    return row


def _arrow_slots(items: list[dict[str, Any]]) -> dict[str, str | None]:
    """Each row's arrow slot: «arrow», «empty», or None when the row has none."""
    env = Environment(loader=FileSystemLoader(ROOT / "app/web/templates"), autoescape=select_autoescape())
    html = env.from_string(HUB).render(groups=[{"label": "g", "items": items}], csrf_token="t")
    slots: dict[str, str | None] = {}
    for key, body in re.findall(r'data-health="(\w+)"[^>]*>(.*?)</(?:div|button|a)>\s*(?:</form>)?', html, re.S):
        chev = re.search(r'<span class="hub-chev"[^>]*>(.*?)</span>', body, re.S)
        slots[key] = None if chev is None else ("arrow" if "<svg" in chev.group(1) else "empty")
    return slots


class StatusHubBadgeEdgeTests(unittest.TestCase):
    def test_a_badge_with_no_other_badge_beside_an_arrow_sits_at_the_edge(self) -> None:
        slots = _arrow_slots([_row("bots", badge=True), _row("caches", action="/c"), _row("repair", action="/r")])
        self.assertEqual(slots, {"bots": None, "caches": "arrow", "repair": "arrow"})

    def test_a_badge_keeps_the_arrow_place_when_another_badge_has_an_arrow(self) -> None:
        slots = _arrow_slots([_row("db", badge=True), _row("panel", badge=True, action="/p")])
        self.assertEqual(slots, {"db": "empty", "panel": "arrow"})


if __name__ == "__main__":
    unittest.main()
