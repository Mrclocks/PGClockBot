"""The result rows shown under an assistant answer, stored with it as JSON."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from app.py_compat import StrEnum

CARDS_MAX = 8


class CardKind(StrEnum):
    CUSTOMER = "customer"
    RESELLER = "reseller"
    SERVICE = "service"
    ORDER = "order"
    PAYMENT = "payment"
    TICKET = "ticket"
    REPORT = "report"
    PLACE = "place"
    PLAN = "plan"
    SETTING = "setting"
    PANEL = "panel"
    # A prepared change; ``target`` is its state and only a pending one has buttons.
    ACTION = "action"


@dataclass(frozen=True, slots=True)
class Card:
    """Plain text; each surface escapes it and builds its own link from ``kind`` and ``entity_id``."""

    kind: CardKind
    title: str
    subtitle: str = ""
    badge: str = ""
    entity_id: int = 0
    # Where a ``PLACE`` or ``SETTING`` opens: a panel path or a bot callback, from the viewer's own menu.
    target: str = ""


def unique_cards(cards: Iterable[Card]) -> tuple[Card, ...]:
    """Each result once; two services of one customer share an ``entity_id`` and differ by their title."""
    return tuple({(c.kind, c.entity_id, c.target, c.title): c for c in cards}.values())[:CARDS_MAX]


def dump_cards(cards: Iterable[Card]) -> str:
    rows = [asdict(card) for card in cards]
    return json.dumps(rows, ensure_ascii=False) if rows else ""


def load_cards(raw: str) -> tuple[Card, ...]:
    return tuple(Card(**{**row, "kind": CardKind(row["kind"])}) for row in json.loads(raw)) if raw else ()
