"""Where the delivery of a paid order stands: payment, the service itself, the message to the customer."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.db.models import Order
    from app.services.payment_review_diag import PaymentReviewDiagnosis

PAYMENT, SERVICE, MESSAGE = range(3)
# Diagnoses whose payment itself is not settled; everything else is past it.
_UNPAID_KINDS = frozenset({"pending", "rejected", "unapprovable"})


@dataclass(frozen=True, slots=True)
class DeliveryStage:
    """The stages by name and the index of the one the order is stuck in."""

    names: tuple[str, ...]
    at: int


def delivery_stage(order: Order | None, diagnosis: PaymentReviewDiagnosis | None, *, renews: bool = False) -> DeliveryStage:
    names = ("پرداخت", "تمدید سرویس" if renews else "ساخت سرویس", "پیام به مشتری")
    kind = diagnosis.kind if diagnosis is not None else ""
    if kind in _UNPAID_KINDS:
        return DeliveryStage(names, PAYMENT)
    # A renewed service exists before its renewal is done, so only the diagnosis can tell that the message is what is left.
    is_delivered = kind in {"approved_resend", "approved_complete"} or (
        not kind and not renews and order is not None and order.service_id is not None
    )
    return DeliveryStage(names, MESSAGE if is_delivered else SERVICE)


def delivery_stages(
    orders: Iterable[Order], diagnoses: Mapping[int, PaymentReviewDiagnosis], renewals: Collection[int]
) -> dict[int, DeliveryStage]:
    """The stage of each order by its id; ``renewals`` are the ids of orders that renew a service."""
    return {
        int(order.id): delivery_stage(order, diagnoses.get(int(order.id)), renews=int(order.id) in renewals) for order in orders
    }
