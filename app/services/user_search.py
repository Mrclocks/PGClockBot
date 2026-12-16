"""Finding bot users by what staff actually type: a numeric id, a Telegram @username or a verified phone.

Staff paste usernames as ``@name``, ``name`` or a ``t.me/name`` link; Telegram usernames
are case-insensitive. Every query here is combined by the caller with its own shop scope.
"""

from __future__ import annotations

import re

from sqlalchemy import ColumnElement, String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.contact_search import phone_owner_clause
from app.services.users_ops import shop_services_clause
from app.services.list_query import (
    SEARCH_DIGIT_FOLDS,
    SEARCH_INVISIBLE_CHARS,
    SEARCH_LETTER_FOLDS,
    drop_invisible_marks,
    fold_search_text,
    ilike_pattern,
    normalize_search_q,
)

SEARCH_LIMIT = 500
RESULT_LIMIT = 10
MIN_QUERY_LENGTH = 2
PARTIAL_ID_MIN_DIGITS = 4
SERVICE_NAME_MIN_LENGTH = 3
_LINK_PREFIX = re.compile(r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/", re.IGNORECASE)
# bot_users.id is a 32-bit column and telegram_id a 64-bit one: PostgreSQL rejects the whole
# query when a bound number does not fit, and most Telegram ids are above the 32-bit range.
_ROW_ID_MAX = 2**31 - 1
_TELEGRAM_ID_MAX = 2**63 - 1
# translate() deletes source characters past the end of the target: the invisible marks go.
_DIGIT_SOURCE = "".join(SEARCH_DIGIT_FOLDS) + SEARCH_INVISIBLE_CHARS
_DIGIT_TARGET = "".join(SEARCH_DIGIT_FOLDS.values())


def clean_handle(raw: str | None) -> str:
    """``@Name``, ``t.me/Name`` or ``Name`` → ``Name``; other text is only trimmed.

    Invisible direction marks go first: a Persian Telegram client adds them to a copied id or handle.
    """
    text = _LINK_PREFIX.sub("", normalize_search_q(drop_invisible_marks(raw)))
    return text[1:].strip() if text.startswith("@") else text


def _numeric(text: str) -> int | None:
    """The number in ``text`` (Persian or Arabic digits allowed); None for anything else.

    ``str.isdigit`` alone also accepts superscripts such as «²», which ``int`` refuses.
    """
    digits = fold_search_text(text)
    if not digits.isascii() or not digits.isdigit():
        return None
    value = int(digits)
    return value if value <= _TELEGRAM_ID_MAX else None


def _id_clauses(number: int) -> list[ColumnElement[bool]]:
    """Row id and Telegram id equal to ``number``, each only where the number fits its column."""
    clauses = [BotUser.telegram_id == number]
    if number <= _ROW_ID_MAX:
        clauses.append(BotUser.id == number)
    return clauses


def folded_column(column: ColumnElement[str | None]) -> ColumnElement[str]:
    """``column`` lower-cased with the same letter, digit, invisible-mark and space folds as ``fold_search_text``."""
    folded = func.translate(func.lower(func.coalesce(column, "")), _DIGIT_SOURCE, _DIGIT_TARGET)
    for arabic, persian in SEARCH_LETTER_FOLDS.items():
        folded = func.replace(folded, arabic, persian)
    for _ in range(2):  # a half-space beside a space leaves a double space; two passes cover runs of up to four
        folded = func.replace(folded, "  ", " ")
    return folded


def bot_user_search_clause(raw: str | None) -> ColumnElement[bool] | None:
    """Rows whose id, Telegram id (whole or its last digits), username or name match; None for an empty query."""
    text = fold_search_text(clean_handle(raw))
    if not text:
        return None
    pattern = ilike_pattern(text)
    clauses = [
        folded_column(BotUser.username).like(pattern, escape="\\"),
        folded_column(BotUser.full_name).like(pattern, escape="\\"),
    ]
    number = _numeric(text)
    if number is not None:
        clauses += _id_clauses(number)
        if len(text) >= PARTIAL_ID_MIN_DIGITS:
            clauses.append(cast(BotUser.telegram_id, String).like(pattern, escape="\\"))
    return or_(*clauses)


async def find_bot_user(
    session: AsyncSession, raw: str | None, *, scope: ColumnElement[bool]
) -> BotUser | None:
    """The one user in ``scope`` with this numeric Telegram id or exact @username."""
    text = clean_handle(raw)
    if not text:
        return None
    number = _numeric(text)
    match = (
        BotUser.telegram_id == number
        if number is not None
        else func.lower(BotUser.username) == text.casefold()
    )
    return await session.scalar(select(BotUser).where(scope, match).order_by(BotUser.id).limit(1))


async def with_search_matches(
    session: AsyncSession,
    recent: list[BotUser],
    scope: ColumnElement[bool],
    raw: str | None,
    *,
    also: ColumnElement[bool] | None = None,
) -> list[BotUser]:
    """``recent`` plus every user in ``scope`` matching ``raw`` (or ``also``), so a search is not
    limited to the latest rows; newest first, each user once."""
    clause = bot_user_search_clause(raw)
    if clause is None:
        return recent
    if also is not None:
        clause = or_(clause, also)
    matches = await session.scalars(
        select(BotUser).where(scope, clause).order_by(BotUser.id.desc()).limit(SEARCH_LIMIT)
    )
    by_id = {int(u.id): u for u in recent}
    for user in matches:
        by_id.setdefault(int(user.id), user)
    return sorted(by_id.values(), key=lambda u: int(u.id), reverse=True)


async def search_bot_users(
    session: AsyncSession,
    raw: str | None,
    *,
    scope: ColumnElement[bool],
    limit: int = RESULT_LIMIT,
    also: ColumnElement[bool] | None = None,
) -> tuple[list[BotUser], bool]:
    """Newest users in ``scope`` whose name, @username or id match (or ``also``); True when more exist.

    A text query needs at least two characters, so a single letter cannot list the whole shop.
    """
    text = fold_search_text(clean_handle(raw))
    clause = bot_user_search_clause(raw)
    if clause is None or (_numeric(text) is None and len(text) < MIN_QUERY_LENGTH):
        return [], False
    if also is not None:
        clause = or_(clause, also)
    rows = list(await session.scalars(select(BotUser).where(scope, clause).order_by(BotUser.id.desc()).limit(limit + 1)))
    return rows[:limit], len(rows) > limit


def service_owner_clause(raw: str | None, *, shop_id: int | None) -> ColumnElement[bool] | None:
    """Customers owning a service of ``shop_id`` (None = platform) whose panel username or own name for it
    contains ``raw``.

    None while the text is too short to be a service name, so a short query cannot list a whole shop.
    """
    text = fold_search_text(clean_handle(raw))
    if len(text) < SERVICE_NAME_MIN_LENGTH:
        return None
    pattern = ilike_pattern(text)
    owners = select(UserService.bot_user_id).where(
        shop_services_clause(shop_id),
        or_(
            folded_column(UserService.pg_username).like(pattern, escape="\\"),
            folded_column(UserService.display_name).like(pattern, escape="\\"),
        ),
    )
    return BotUser.id.in_(owners)


def customer_extra_clause(raw: str | None, *, shop_id: int | None) -> ColumnElement[bool] | None:
    """What a customer search matches besides name and id: a service name or a verified phone."""
    clauses = [
        clause
        for clause in (service_owner_clause(raw, shop_id=shop_id), phone_owner_clause(raw, shop_id=shop_id))
        if clause is not None
    ]
    return or_(*clauses) if clauses else None
