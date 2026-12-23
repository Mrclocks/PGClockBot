"""The deposit staff are writing down in the bot, kept in their chat state until it is registered."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from aiogram.fsm.context import FSMContext

from app.services.deposit_ledger import ManualDeposit
from app.services.deposit_matching import DepositEvidence, ReceiptMarks
from app.services.deposit_text import DepositFacts
from app.services.shop_manual_adjust import new_request_key

KEY = "dep_draft"
PHOTOS_MAX = 4


@dataclass(frozen=True, slots=True)
class DepositDraft:
    shop_id: int | None
    # One key per draft, so a second tap on «ثبت» finds the record the first one made.
    request_key: str = field(default_factory=new_request_key)
    evidence: DepositEvidence = field(default_factory=DepositEvidence)
    purpose: str = "new"
    customer_label: str | None = None
    note: str | None = None

    def with_facts(self, facts: DepositFacts) -> DepositDraft:
        """Fill what is still empty from a receipt's text; what staff typed stays."""
        known = self.evidence
        return replace(self, evidence=replace(
            known, amount=known.amount or facts.amount, tracking_number=known.tracking_number or facts.tracking_number,
            card_last4=known.card_last4 or facts.card_last4, paid_on=known.paid_on or facts.paid_on,
        ))

    def with_photo(self, photo: ReceiptMarks) -> DepositDraft:
        return replace(self, evidence=replace(self.evidence, photos=(*self.evidence.photos, photo)[-PHOTOS_MAX:]))

    def deposit(self) -> ManualDeposit:
        return ManualDeposit(self.evidence, self.purpose, self.customer_label, self.note)


def _pack(draft: DepositDraft) -> dict[str, Any]:
    known = draft.evidence
    return {
        "shop": draft.shop_id, "key": draft.request_key, "purpose": draft.purpose, "customer": draft.customer_label,
        "note": draft.note, "amount": known.amount, "tracking": known.tracking_number, "card": known.card_last4,
        "paid_on": known.paid_on.isoformat() if known.paid_on else None,
        "photos": [
            [photo.file_unique_id, photo.sha256, base64.b64encode(photo.signature).decode() if photo.signature else None]
            for photo in known.photos
        ],
    }


def _unpack(data: dict[str, Any]) -> DepositDraft:
    photos = tuple(
        ReceiptMarks(unique_id, sha256, base64.b64decode(signature) if signature else None)
        for unique_id, sha256, signature in data["photos"]
    )
    evidence = DepositEvidence(
        data["amount"], data["tracking"], data["card"],
        date.fromisoformat(data["paid_on"]) if data["paid_on"] else None, photos,
    )
    return DepositDraft(data["shop"], data["key"], evidence, data["purpose"], data["customer"], data["note"])


async def load_draft(state: FSMContext, shop_id: int | None) -> DepositDraft:
    """The open draft of this shop; a new one when there is none or it belongs to another shop."""
    data = (await state.get_data()).get(KEY)
    draft = _unpack(data) if data else DepositDraft(shop_id)
    return draft if draft.shop_id == shop_id else DepositDraft(shop_id)


async def save_draft(state: FSMContext, draft: DepositDraft) -> None:
    await state.update_data({KEY: _pack(draft)})


async def drop_draft(state: FSMContext) -> None:
    await state.update_data({KEY: None})
