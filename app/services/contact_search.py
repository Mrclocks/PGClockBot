"""Find a shop's customers by the phone number they verified, without storing any phone.

A verified contact is kept only as an HMAC of its digits (``purchase_contacts``). Staff type a
number in any common form (``0912…``, ``+98 912…``, ``0098912…``, Persian digits); it is hashed
the same way and looked up inside one shop, so a number never matches another shop's customer
and nothing about the number is stored or logged.
"""

from __future__ import annotations

import re

from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser, PurchaseContact
from app.services.list_query import fold_search_text
from app.services.trial_contact import hash_trial_phone, normalize_phone_digits

PHONE_MIN_DIGITS = 10
PHONE_MAX_DIGITS = 15
PHONE_MATCH_LIMIT = 50
_PHONE_TEXT = re.compile(r"^\+?[\d\s\-()]+$")


def typed_phone_hash(raw: str | None) -> str | None:
    """The stored hash of the phone number in ``raw``, or None when ``raw`` is not a phone number."""
    text = fold_search_text(raw)
    if not _PHONE_TEXT.match(text):
        return None
    if not PHONE_MIN_DIGITS <= len(normalize_phone_digits(text)) <= PHONE_MAX_DIGITS:
        return None
    try:
        return hash_trial_phone(text, secret=get_settings().web_secret, require_iran=False)
    except ValueError:
        return None


def phone_owner_clause(raw: str | None, *, shop_id: int | None) -> ColumnElement[bool] | None:
    """Customers who verified the phone in ``raw`` in shop ``shop_id`` (None = platform)."""
    phone_hash = typed_phone_hash(raw)
    if phone_hash is None:
        return None
    return exists().where(
        PurchaseContact.user_id == BotUser.id,
        PurchaseContact.shop_key == int(shop_id or 0),
        PurchaseContact.phone_hash == phone_hash,
        # A contact verified before the account changed hands is no longer this customer's.
        PurchaseContact.telegram_id == BotUser.telegram_id,
    )


async def phone_match_ids(session: AsyncSession, raw: str | None, *, shop_id: int | None) -> set[int]:
    """Ids of the customers ``phone_owner_clause`` finds, bounded."""
    clause = phone_owner_clause(raw, shop_id=shop_id)
    if clause is None:
        return set()
    rows = await session.scalars(select(BotUser.id).where(clause).limit(PHONE_MATCH_LIMIT))
    return {int(user_id) for user_id in rows.all()}
