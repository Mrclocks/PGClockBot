"""Read crypto rates from the shops' own HTTPS JSON APIs, for the asset rules in API mode.

The job reads each distinct API address once per run, for every shop that uses it, and takes each
shop's assets from that one answer: ten assets, or fifty shops, behind one exchange API cost one
request. Only public https is fetched, without redirects, bounded in size and time; a whole-market
answer of an exchange (several hundred KB) fits. A failure of one address, or one asset's path,
leaves the other assets' rates as they are, and its reason is kept for the shop's settings page.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal, InvalidOperation

import httpx
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import ResellerProfile, ResellerSetting, Setting
from app.services import crypto_rates as cr
from app.services.numbers import to_fa_digits
from app.services.url_safety import UnsafeUrlError, ensure_host_resolves_public, validate_public_https_url

logger = logging.getLogger(__name__)

FETCH_TIMEOUT_SECONDS = 5.0
# Whole-market answers of exchange APIs run to several hundred KB; the cap only stops absurd ones.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PATH_PARTS = 8
REFRESH_CONCURRENCY = 5
MAX_SCOPES = 5000

SettingsReader = Callable[[int | None], Awaitable[Mapping[str, str]]]

# Why an asset's API rate could not be read, for the shop admin; never shown to a customer.
UNSAFE_ADDRESS = "آدرس API باید https عمومی باشد."
NO_ANSWER = "API در ۵ ثانیه جواب نداد یا وصل نشد."
BAD_STATUS = "API جواب خطا داد (کد {status})."
TOO_LARGE = "پاسخ API بزرگ‌تر از ۲ مگابایت است."
NOT_JSON = "پاسخ API، JSON نیست."
NO_NUMBER = "مسیر عدد در پاسخ API پیدا نشد."
OUT_OF_RANGE = "عدد خوانده‌شده بعد از تقسیم، نرخ معقولی نیست؛ تقسیم‌کننده را بررسی کنید."
JUMPED = "نرخ با نرخ قبلی بیش از ۲۵٪ فرق دارد و کنار گذاشته شد."
NOT_API = "این ارز در حالت «نرخ از API» نیست یا آدرس و مسیرش خالی است."


class RateFetchError(cr.RateUnavailable):
    """An API rate that could not be read. The message stays the customer's safe text; ``reason`` is for the admin."""

    def __init__(self, reason: str) -> None:
        super().__init__(cr.UNAVAILABLE_TEXT)
        self.reason = reason


_client: httpx.AsyncClient | None = None
# (scope, asset) -> (why its last API read failed, AssetRate.rate_source); cleared when a rate is stored.
# Scope 0 is the platform. A reason of an address, path or divisor the shop has since changed is not shown.
_FAILURES: dict[tuple[int, str], tuple[str, str]] = {}


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=False, headers={"Accept": "application/json"}
        )
    return _client


def last_failure(scope: int | None, rule: cr.AssetRate) -> str:
    """Why the last API read with the rule's current setup failed (blank when it succeeded or never ran)."""
    failure = _FAILURES.get((int(scope or 0), rule.asset))
    return failure[0] if failure and failure[1] == rule.rate_source else ""


def forget_failures() -> None:
    _FAILURES.clear()


def _note_failure(scope: int, rule: cr.AssetRate, reason: str) -> None:
    _FAILURES[(scope, rule.asset)] = (reason, rule.rate_source)


def _store(scope: int, rule: cr.AssetRate, rate: Decimal) -> bool:
    if not cr.store_api_rate(scope, rule.asset, rate, source=rule.rate_source):
        _note_failure(scope, rule, JUMPED)
        return False
    _FAILURES.pop((scope, rule.asset), None)
    return True


def extract_number(payload: object, path: str) -> Decimal:
    """The number at a dotted path of a JSON document (list positions as digits), or RateFetchError."""
    parts = [part for part in path.split(".") if part]
    if not parts or len(parts) > MAX_PATH_PARTS:
        raise RateFetchError(NO_NUMBER)
    node = payload
    for part in parts:
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise RateFetchError(NO_NUMBER)
    if isinstance(node, bool) or not isinstance(node, (int, float, str)):
        raise RateFetchError(NO_NUMBER)
    try:
        value = Decimal(str(node).strip())
    except InvalidOperation as exc:
        raise RateFetchError(NO_NUMBER) from exc
    if not value.is_finite() or value <= 0:
        raise RateFetchError(NO_NUMBER)
    return value


async def _read_bounded(response: httpx.Response) -> bytes:
    """The (decoded) body, refused as soon as it is declared or grows past the cap."""
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
        raise RateFetchError(TOO_LARGE)
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > MAX_RESPONSE_BYTES:
            raise RateFetchError(TOO_LARGE)
    return bytes(body)


def _parse_json(body: bytes) -> object:
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise RateFetchError(NOT_JSON) from exc


async def fetch_payload(api_url: str) -> object:
    """The JSON document at an API address: public https only, no redirects, bounded in size and time.

    Raises ``RateFetchError`` with the reason. A large answer is parsed off the event loop.
    """
    try:
        url, host = validate_public_https_url(api_url)
        await ensure_host_resolves_public(host)
    except UnsafeUrlError as exc:
        raise RateFetchError(UNSAFE_ADDRESS) from exc
    try:
        async with _http().stream("GET", url) as response:
            if response.status_code != 200:
                raise RateFetchError(BAD_STATUS.format(status=to_fa_digits(response.status_code)))
            body = await _read_bounded(response)
    except httpx.HTTPError as exc:
        raise RateFetchError(NO_ANSWER) from exc
    return await asyncio.to_thread(_parse_json, body)


def rate_from_payload(payload: object, rule: cr.AssetRate) -> Decimal:
    """One asset's toman rate from an API answer: its path, divided, within the accepted range."""
    rate = extract_number(payload, rule.api_path) / rule.divisor
    if not 0 < rate <= cr.MAX_RATE:
        raise RateFetchError(OUT_OF_RANGE)
    return rate


def api_assets(config: cr.RateConfig | None) -> dict[str, list[cr.AssetRate]]:
    """The API-mode assets of a shop grouped by the address they are read from."""
    groups: dict[str, list[cr.AssetRate]] = {}
    for rule in (config.assets.values() if config is not None else ()):
        if rule.reads_api:
            groups.setdefault(rule.api_url, []).append(rule)
    return groups


def _store_from(payload: object, rules: list[cr.AssetRate], scope: int) -> int:
    stored = 0
    for rule in rules:
        try:
            rate = rate_from_payload(payload, rule)
        except RateFetchError as exc:
            _note_failure(scope, rule, exc.reason)
            logger.warning("crypto rate missing in API answer scope=%s asset=%s", scope, rule.asset)
            continue
        stored += _store(scope, rule, rate)
    return stored


# An API address -> each shop (scope) reading it, with that shop's assets behind it.
Readers = dict[str, list[tuple[int, list[cr.AssetRate]]]]


async def _readers_by_address(settings_for: SettingsReader, shop_ids: list[int | None]) -> Readers:
    readers: Readers = {}
    for shop_id in shop_ids:
        scope = 0 if shop_id is None else int(shop_id)
        try:
            config = cr.config_from_settings(await settings_for(shop_id))
        except Exception:
            logger.exception("crypto rate settings unreadable scope=%s", scope)
            continue
        for url, rules in api_assets(config).items():
            readers.setdefault(url, []).append((scope, rules))
    return readers


async def _refresh_address(url: str, readers: list[tuple[int, list[cr.AssetRate]]], gate: asyncio.Semaphore) -> int:
    """Fetch one address once and store the rates of every shop reading it; returns how many stored."""
    try:
        async with gate:
            payload = await fetch_payload(url)
    except RateFetchError as exc:
        for scope, rules in readers:
            for rule in rules:
                _note_failure(scope, rule, exc.reason)
        logger.warning("crypto rate fetch failed shops=%s", len(readers))
        return 0
    return sum(_store_from(payload, rules, scope) for scope, rules in readers)


async def refresh_api_rates(settings_for: SettingsReader, shop_ids: list[int | None]) -> int:
    """Fetch the API rates of every listed shop, each address once for all of them; returns how many stored."""
    readers = await _readers_by_address(settings_for, shop_ids)
    gate = asyncio.Semaphore(REFRESH_CONCURRENCY)

    async def one(url: str, users: list[tuple[int, list[cr.AssetRate]]]) -> int:
        try:
            return await _refresh_address(url, users, gate)
        except Exception:
            logger.exception("crypto rate refresh failed shops=%s", len(users))
            return 0

    results = await asyncio.gather(*(one(url, users) for url, users in readers.items()))
    return sum(results)


async def check_asset_now(ui: Mapping[str, str], *, scope: int | None, asset: str) -> Decimal:
    """Read one asset's API rate right away (an admin's «test»), store it, and return it.

    Raises ``RateFetchError`` with the reason when the asset is not in API mode or no rate is read;
    the reason is also kept for the settings page.
    """
    config = cr.config_from_settings(ui)
    rule = config.assets.get(asset) if config is not None else None
    if rule is None or not rule.reads_api:
        raise RateFetchError(NOT_API)
    key = int(scope or 0)
    try:
        rate = rate_from_payload(await fetch_payload(rule.api_url), rule)
    except RateFetchError as exc:
        _note_failure(key, rule, exc.reason)
        raise
    if not _store(key, rule, rate):
        raise RateFetchError(JUMPED)
    return rate


def _may_use_api(key_column: InstrumentedAttribute[str], value_column: InstrumentedAttribute[str]) -> ColumnElement[bool]:
    value = func.lower(func.trim(value_column))
    return or_(
        and_(key_column == cr.URL_KEY, value != ""),
        and_(key_column == cr.ASSETS_KEY, value.contains('"api"')),
        and_(key_column == cr.MODE_KEY, value == cr.MODE_API),
    )


async def api_rate_scopes(session: AsyncSession) -> list[int | None]:
    """The platform (``None``) and active shops whose saved settings may read a rate from an API.

    A wide first cut in SQL (an API address, an API-mode rule, or the old API mode); the job then
    reads each one's rules and skips those that use no API. Nothing is saved for a scope that never
    set these, so its settings need not be loaded at all.
    """
    scopes: list[int | None] = []
    platform = await session.scalar(select(Setting.id).where(_may_use_api(Setting.key, Setting.value)).limit(1))
    if platform is not None:
        scopes.append(None)
    shop_ids = await session.scalars(
        select(ResellerSetting.reseller_user_id)
        .join(ResellerProfile, ResellerProfile.user_id == ResellerSetting.reseller_user_id)
        .where(_may_use_api(ResellerSetting.key, ResellerSetting.value), ResellerProfile.is_active.is_(True))
        .group_by(ResellerSetting.reseller_user_id)
        .order_by(ResellerSetting.reseller_user_id)
        .limit(MAX_SCOPES)
    )
    scopes.extend(int(shop_id) for shop_id in shop_ids)
    return scopes
