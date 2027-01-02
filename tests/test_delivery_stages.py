"""Where a paid order that was not delivered is stuck."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.delivery_stages import MESSAGE, PAYMENT, SERVICE, delivery_stage, delivery_stages


@pytest.mark.parametrize(
    ("kind", "service_id", "renews", "expected"),
    [
        ("pending", None, False, PAYMENT),
        ("approved_fulfill", None, False, SERVICE),
        ("approved_fulfill", 7, True, SERVICE),
        ("approved_resend", 7, False, MESSAGE),
        ("approved_resend", 7, True, MESSAGE),
        ("approved_orphan", None, False, SERVICE),
        ("", None, False, SERVICE),
        ("", 7, False, MESSAGE),
        ("", 7, True, SERVICE),
    ],
)
def test_the_stage_follows_what_is_left_to_do(kind: str, service_id: int | None, renews: bool, expected: int) -> None:
    diagnosis = SimpleNamespace(kind=kind) if kind else None
    assert delivery_stage(SimpleNamespace(service_id=service_id), diagnosis, renews=renews).at == expected


def test_an_order_that_is_gone_is_stuck_before_its_service() -> None:
    assert delivery_stage(None, None).at == SERVICE


def test_a_renewal_is_named_as_one() -> None:
    orders = [SimpleNamespace(id=1, service_id=4), SimpleNamespace(id=2, service_id=None)]
    stages = delivery_stages(orders, {}, {1: "x"})
    assert [stages[1].names[1], stages[2].names[1]] == ["تمدید سرویس", "ساخت سرویس"]
