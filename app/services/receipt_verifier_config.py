"""Which external verifier reviews a shop's card receipts: the panel's setting, or the server's variables.

A saved setting always decides for its shop, switched off included; ``RECEIPT_VERIFIER_<MAIN|shop id>_URL`` and
``_TOKEN`` count only for a shop without one. Only the platform owner manages these: an address is fetched by
the server and receives receipt photos and card numbers.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ReceiptVerifier, ResellerProfile
from app.py_compat import StrEnum
from app.services.secret_box import decrypt_secret, encrypt_secret
from app.services.url_safety import UnsafeUrlError, validate_public_https_url

MAIN_KEY = "main"
MAIN_LABEL = "فروشگاه اصلی"
TOKEN_MIN, TOKEN_MAX = 32, 512
SHOPS_LIMIT = 500
_TOKEN = re.compile(rf"[!-~]{{{TOKEN_MIN},{TOKEN_MAX}}}")
_KEY = re.compile(r"main|[1-9][0-9]{0,8}")
_VARIABLE = re.compile(r"RECEIPT_VERIFIER_(MAIN|[1-9][0-9]{0,8})_(?:URL|TOKEN)")

NOT_FOUND = "این سرویس پیدا نشد؛ شاید حذف شده باشد."
SHOP_NOT_FOUND = "این فروشگاه پیدا نشد."
ALREADY_SET = "برای این فروشگاه از قبل سرویس ثبت شده؛ همان را ویرایش کنید."
URL_PLAIN = "آدرس نباید پارامتر (بعد از ?) یا بخش # داشته باشد."
TOKEN_INVALID = "رمز باید ۳۲ تا ۵۱۲ نویسهٔ انگلیسی، عدد یا نشانه و بدون فاصله باشد."
TOKEN_FOR_NEW_HOST = "آدرس سرویس عوض شده؛ رمز سرویس تازه را هم وارد کنید."


class VerifierConfigError(ValueError):
    """A setting that breaks a rule; the message is safe to show to staff."""


class Outcome(StrEnum):
    """How one call to a verifier ended."""

    OK = "ok"
    UNREACHABLE = "unreachable"
    DENIED = "denied"
    HTTP_ERROR = "http_error"
    BAD_REPLY = "bad_reply"
    BUSY = "busy"


OUTCOME_LABELS: dict[Outcome, str] = {
    Outcome.OK: "پاسخ درست داد",
    Outcome.UNREACHABLE: "در دسترس نیست یا دیر جواب داد",
    Outcome.DENIED: "رمز را نپذیرفت",
    Outcome.HTTP_ERROR: "خطا برگرداند",
    Outcome.BAD_REPLY: "پاسخش طبق قرارداد نیست",
    Outcome.BUSY: "سرش شلوغ است",
}


@dataclass(frozen=True, slots=True)
class Endpoint:
    url: str
    token: str = field(repr=False)
    # Typed in the panel: its host must resolve to a public address before every call.
    is_public_only: bool = False


@dataclass(frozen=True, slots=True)
class Route:
    """A shop whose card orders are reserved for its verifier; without a usable endpoint staff review them."""

    endpoint: Endpoint | None


@dataclass(frozen=True, slots=True)
class VerifierRow:
    """A saved verifier as the panel and the bot show it; the token is not part of it."""

    key: str
    shop_label: str
    url: str
    host: str
    is_enabled: bool
    last_outcome: Outcome | None
    last_outcome_at: datetime | None

    @property
    def problem(self) -> str:
        """What went wrong last time; empty while it works or was never called."""
        return "" if self.last_outcome in (None, Outcome.OK) else OUTCOME_LABELS[self.last_outcome]


@dataclass(frozen=True, slots=True)
class VerifierDraft:
    """What the owner submits; an empty token keeps the saved one."""

    url: str
    token: str = field(repr=False)
    is_enabled: bool = False


def key_of(shop_id: int | None) -> str:
    return str(int(shop_id)) if shop_id else MAIN_KEY


def shop_of_key(key: str) -> int | None:
    """The shop a form field or callback names (None = the main shop)."""
    if not _KEY.fullmatch(key or ""):
        raise VerifierConfigError(NOT_FOUND)
    return None if key == MAIN_KEY else int(key)


def _in_shop(shop_id: int | None) -> ColumnElement[bool]:
    return ReceiptVerifier.shop_id.is_(None) if shop_id is None else ReceiptVerifier.shop_id == int(shop_id)


def _prefix(shop_id: int | None) -> str:
    return f"RECEIPT_VERIFIER_{shop_id or 'MAIN'}"


def _endpoint(url: str, token: str, *, is_public_only: bool) -> Endpoint | None:
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.query or parts.fragment:
            return None
    except ValueError:
        return None
    return Endpoint(url, token, is_public_only) if _TOKEN.fullmatch(token) else None


def server_route(shop_id: int | None) -> Route | None:
    """The route of the server's variables; either variable alone already reserves the shop's orders."""
    prefix = _prefix(shop_id)
    if not any(f"{prefix}_{name}" in os.environ for name in ("URL", "TOKEN")):
        return None
    url, token = os.getenv(f"{prefix}_URL", "").strip(), os.getenv(f"{prefix}_TOKEN", "")
    return Route(_endpoint(url, token, is_public_only=False))


def server_shop_ids() -> set[int | None]:
    """The shops the server's variables name."""
    matches = (_VARIABLE.fullmatch(name) for name in os.environ)
    return {None if match[1] == "MAIN" else int(match[1]) for match in matches if match}


async def _saved(session: AsyncSession, shop_id: int | None) -> ReceiptVerifier | None:
    return await session.scalar(
        select(ReceiptVerifier).where(_in_shop(shop_id)).execution_options(populate_existing=True)
    )


def _saved_endpoint(row: ReceiptVerifier) -> Endpoint | None:
    return _endpoint(row.url, decrypt_secret(row.token_encrypted) or "", is_public_only=True)


async def route_of(session: AsyncSession, shop_id: int | None) -> Route | None:
    """Where new card receipts of the shop go; None = the shop's usual review."""
    row = await _saved(session, shop_id)
    if row is None:
        return server_route(shop_id)
    return Route(_saved_endpoint(row)) if row.is_enabled else None


async def saved_endpoint(session: AsyncSession, shop_id: int | None) -> Endpoint | None:
    """The saved service of a shop, switched off or not, for the connection test."""
    row = await _saved(session, shop_id)
    if row is None:
        raise VerifierConfigError(NOT_FOUND)
    return _saved_endpoint(row)


def _shop_label(user: BotUser) -> str:
    name = (user.full_name or "").strip() or (user.username or "").strip()
    return f"{name} (#{user.id})" if name else f"#{user.id}"


def _row(verifier: ReceiptVerifier, user: BotUser | None) -> VerifierRow:
    outcome = verifier.last_outcome
    return VerifierRow(
        key=key_of(verifier.shop_id), shop_label=_shop_label(user) if user else MAIN_LABEL, url=verifier.url,
        host=urlsplit(verifier.url).hostname or "", is_enabled=bool(verifier.is_enabled),
        last_outcome=Outcome(outcome) if outcome else None, last_outcome_at=verifier.last_outcome_at,
    )


async def list_verifiers(session: AsyncSession) -> list[VerifierRow]:
    """The main shop first, then the representatives' shops."""
    rows = await session.execute(
        select(ReceiptVerifier, BotUser)
        .join(BotUser, BotUser.id == ReceiptVerifier.shop_id, isouter=True)
        .order_by(ReceiptVerifier.shop_id.is_not(None), ReceiptVerifier.id)
        .limit(SHOPS_LIMIT)
    )
    return [_row(verifier, user) for verifier, user in rows.all()]


async def get_verifier(session: AsyncSession, shop_id: int | None) -> VerifierRow:
    row = await _saved(session, shop_id)
    if row is None:
        raise VerifierConfigError(NOT_FOUND)
    return _row(row, await session.get(BotUser, int(shop_id)) if shop_id else None)


async def open_shops(session: AsyncSession) -> list[tuple[str, str]]:
    """(key, name) of every shop without a saved service."""
    taken = select(ReceiptVerifier.shop_id).where(ReceiptVerifier.shop_id.is_not(None))
    users = await session.scalars(
        select(BotUser)
        .join(ResellerProfile, ResellerProfile.user_id == BotUser.id)
        .where(ResellerProfile.is_active.is_(True), BotUser.id.not_in(taken))
        .order_by(BotUser.id)
        .limit(SHOPS_LIMIT)
    )
    shops = [(key_of(int(user.id)), _shop_label(user)) for user in users]
    return shops if await _saved(session, None) else [(MAIN_KEY, MAIN_LABEL), *shops]


def checked_url(raw: str) -> str:
    """The address as it is saved; a private or unsafe one is refused."""
    try:
        url, _host = validate_public_https_url(raw)
    except UnsafeUrlError as exc:
        raise VerifierConfigError(str(exc)) from exc
    if "?" in url or "#" in url:
        raise VerifierConfigError(URL_PLAIN)
    return url


def _sealed(token: str) -> str:
    sealed = encrypt_secret(token) if _TOKEN.fullmatch(token) else None
    if not sealed:
        raise VerifierConfigError(TOKEN_INVALID)
    return sealed


async def add_verifier(session: AsyncSession, shop_id: int | None, draft: VerifierDraft) -> None:
    """Save a shop's first service. The caller commits."""
    if shop_id is not None and await session.scalar(
        select(ResellerProfile.id).where(ResellerProfile.user_id == int(shop_id), ResellerProfile.is_active.is_(True))
    ) is None:
        raise VerifierConfigError(SHOP_NOT_FOUND)
    row = ReceiptVerifier(
        shop_id=shop_id, url=checked_url(draft.url), token_encrypted=_sealed(draft.token), is_enabled=draft.is_enabled,
    )
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError as exc:
        raise VerifierConfigError(ALREADY_SET) from exc


async def update_verifier(session: AsyncSession, shop_id: int | None, draft: VerifierDraft) -> None:
    """Change a saved service. The caller commits."""
    row = await session.scalar(select(ReceiptVerifier).where(_in_shop(shop_id)).with_for_update())
    if row is None:
        raise VerifierConfigError(NOT_FOUND)
    url = checked_url(draft.url)
    if not draft.token and urlsplit(url).hostname != urlsplit(row.url).hostname:
        # The saved token belongs to the old service and is never sent to another one.
        raise VerifierConfigError(TOKEN_FOR_NEW_HOST)
    if draft.token:
        row.token_encrypted = _sealed(draft.token)
    if draft.token or url != row.url:
        row.last_outcome = row.last_outcome_at = None
    row.url, row.is_enabled = url, draft.is_enabled


async def toggle_verifier(session: AsyncSession, shop_id: int | None, *, is_enabled: bool) -> None:
    changed = await session.execute(update(ReceiptVerifier).where(_in_shop(shop_id)).values(is_enabled=is_enabled))
    if changed.rowcount != 1:
        raise VerifierConfigError(NOT_FOUND)


async def remove_verifier(session: AsyncSession, shop_id: int | None) -> None:
    removed = await session.execute(delete(ReceiptVerifier).where(_in_shop(shop_id)))
    if removed.rowcount != 1:
        raise VerifierConfigError(NOT_FOUND)


async def record_outcome(session: AsyncSession, shop_id: int | None, endpoint: Endpoint, outcome: Outcome) -> None:
    """Keep how the last call ended, unless the service was changed meanwhile. Commits."""
    if outcome is Outcome.BUSY or not endpoint.is_public_only:
        return
    await session.execute(
        update(ReceiptVerifier)
        .where(_in_shop(shop_id), ReceiptVerifier.url == endpoint.url)
        .values(last_outcome=outcome.value, last_outcome_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def server_shop_labels(session: AsyncSession) -> list[str]:
    """Names of the shops that still follow the server's variables because nothing is saved for them here."""
    named = server_shop_ids()
    saved = set(await session.scalars(select(func.coalesce(ReceiptVerifier.shop_id, 0)).limit(SHOPS_LIMIT)))
    left = sorted((shop_id or 0) for shop_id in named if (shop_id or 0) not in saved)[:SHOPS_LIMIT]
    users = {int(u.id): u for u in await session.scalars(select(BotUser).where(BotUser.id.in_(left)))}
    return [(_shop_label(users[i]) if i in users else f"#{i}") if i else MAIN_LABEL for i in left]
