"""Read crypto rates from the shops' own HTTPS JSON APIs, for the asset rules in API mode.

The job reads each distinct API address of a shop once per run and takes every asset's number
from that one answer, so ten assets behind one exchange API cost one request. Only public https
is fetched, without redirects, bounded in size and time. A failure of one address, or one asset's
path, leaves the other assets' rates as they are.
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
from app.services.url_safety import UnsafeUrlError, ensure_host_resolves_public, validate_public_https_url

logger = logging.getLogger(__name__)

FETCH_TIMEOUT_SECONDS = 5.0
MAX_RESPONSE_BYTES = 64 * 1024
MAX_PATH_PARTS = 8
REFRESH_CONCURRENCY = 5
MAX_SCOPES = 5000

SettingsReader = Callable[[int | None], Awaitable[Mapping[str, str]]]

_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=False, headers={"Accept": "application/json"}
        )
    return _client


def extract_number(payload: object, path: str) -> Decimal:
    """The number at a dotted path of a JSON document (list positions as digits), or RateUnavailable."""
    parts = [part for part in path.split(".") if part]
    if not parts or len(parts) > MAX_PATH_PARTS:
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
    node = payload
    for part in parts:
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
    if isinstance(node, bool) or not isinstance(node, (int, float, str)):
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
    try:
        value = Decimal(str(node).strip())
    except InvalidOperation as exc:
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT) from exc
    if not value.is_finite() or value <= 0:
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
    return value


async def fetch_payload(api_url: str) -> object:
    """The JSON document at a shop's API address: public https only, no redirects, bounded in size and time."""
    try:
        url, host = validate_public_https_url(api_url)
        await ensure_host_resolves_public(host)
    except UnsafeUrlError as exc:
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT) from exc
    try:
        async with _http().stream("GET", url) as response:
            if response.status_code != 200:
                raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
            body = b""
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
        return json.loads(body)
    except cr.RateUnavailable:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT) from exc


def rate_from_payload(payload: object, rule: cr.AssetRate) -> Decimal:
    """One asset's toman rate from an API answer: its path, divided, within the accepted range."""
    rate = extract_number(payload, rule.api_path) / rule.divisor
    if not 0 < rate <= cr.MAX_RATE:
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
    return rate


def api_assets(config: cr.RateConfig | None) -> dict[str, list[cr.AssetRate]]:
    """The API-mode assets of a shop grouped by the address they are read from."""
    groups: dict[str, list[cr.AssetRate]] = {}
    for rule in (config.assets.values() if config is not None else ()):
        if rule.mode == cr.MODE_API and rule.api_url and rule.api_path:
            groups.setdefault(rule.api_url, []).append(rule)
    return groups


def _store_from(payload: object, rules: list[cr.AssetRate], scope: int) -> int:
    stored = 0
    for rule in rules:
        try:
            stored += cr.store_api_rate(scope, rule.asset, rate_from_payload(payload, rule))
        except cr.RateUnavailable:
            logger.warning("crypto rate missing in API answer scope=%s asset=%s", scope, rule.asset)
    return stored


async def refresh_scope(scope: int, config: cr.RateConfig | None, gate: asyncio.Semaphore) -> int:
    """Fetch every API address of one shop once and store each asset's rate; returns how many stored."""
    stored = 0
    for url, rules in api_assets(config).items():
        async with gate:
            try:
                payload = await fetch_payload(url)
            except cr.RateUnavailable:
                logger.warning("crypto rate fetch failed scope=%s assets=%s", scope, len(rules))
                continue
        stored += _store_from(payload, rules, scope)
    return stored


async def refresh_api_rates(settings_for: SettingsReader, shop_ids: list[int | None]) -> int:
    """Fetch the API rates of every listed shop (settings read here, shops in parallel); returns how many stored."""
    todo: list[tuple[int, cr.RateConfig]] = []
    for shop_id in shop_ids:
        config = cr.config_from_settings(await settings_for(shop_id))
        if api_assets(config):
            todo.append((0 if shop_id is None else int(shop_id), config))
    gate = asyncio.Semaphore(REFRESH_CONCURRENCY)

    async def one(scope: int, config: cr.RateConfig) -> int:
        try:
            return await refresh_scope(scope, config, gate)
        except Exception:
            logger.exception("crypto rate refresh failed scope=%s", scope)
            return 0

    results = await asyncio.gather(*(one(scope, config) for scope, config in todo))
    return sum(results)


async def check_asset_now(ui: Mapping[str, str], *, scope: int | None, asset: str) -> Decimal:
    """Read one asset's API rate right away (an admin's «test»), store it, and return it.

    Raises ``RateUnavailable`` when the asset is not in API mode or its address or path gives no rate.
    """
    config = cr.config_from_settings(ui)
    rule = config.assets.get(asset) if config is not None else None
    if rule is None or rule.mode != cr.MODE_API or not rule.api_url or not rule.api_path:
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
    rate = rate_from_payload(await fetch_payload(rule.api_url), rule)
    if not cr.store_api_rate(int(scope or 0), asset, rate):
        raise cr.RateUnavailable(cr.UNAVAILABLE_TEXT)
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
