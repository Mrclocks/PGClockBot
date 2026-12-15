"""Add, edit, switch, reorder and remove API payment gateways from the bots.

The list is the same ``psp_gateways`` setting the web editor saves. A shop that never saved one
still pays through the older single gateway (``psp_*`` keys, id ``default``); the first change
from a bot stores that gateway as the first row of the list, with the same id, so an open
checkout of it is still verified with its credential. Each change re-reads the list under a
per-shop lock and refuses values the web form would refuse, with a Persian message.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.psp_gateways import (
    KEY_PSP_GATEWAYS,
    MAX_PSP_GATEWAYS,
    PROVIDERS,
    REQUEST_METHODS,
    PspGateway,
    all_psp_gateways,
)
from app.services.users import DEFAULT_SETTINGS, get_setting, set_setting

NAME_MAX = 64
MERCHANT_MAX = 256
PAY_URL_MAX = 512
WEBHOOK_SECRET_MAX = 512
# Providers whose callbacks are signed with a webhook secret of the gateway.
WEBHOOK_PROVIDERS = frozenset({"tonpays", "variza"})
# Every setting the legacy single gateway is built from.
_LEGACY_KEYS = (
    KEY_PSP_GATEWAYS,
    "psp_provider",
    "psp_merchant_id",
    "psp_pay_url",
    "psp_sunpay_request_method",
    "psp_sandbox",
    "tonpays_webhook_secret",
)

FULL_LIST = f"حداکثر {MAX_PSP_GATEWAYS} درگاه API در فهرست جا می‌شود."
NOT_FOUND = "این درگاه دیگر در فهرست نیست."
LAST_GATEWAY = "آخرین درگاه حذف نمی‌شود؛ برای قطع پرداخت آنلاین آن را خاموش کنید یا روش «درگاه API» را خاموش کنید."
UNKNOWN_PROVIDER = "این ارائه‌دهنده پشتیبانی نمی‌شود."
EMPTY_NAME = "نام درگاه را خالی نگذارید."
BAD_PAY_URL = "آدرس پایه باید با https:// شروع شود و فاصله نداشته باشد؛ برای خالی کردن «-» بفرستید."
BAD_SECRET = "مقدار را بدون فاصله بفرستید."
# Typed instead of a value to clear an optional field (the address or the webhook secret).
CLEAR_WORD = "-"

_locks: dict[int | None, asyncio.Lock] = {}


def _lock(shop_id: int | None) -> asyncio.Lock:
    return _locks.setdefault(shop_id, asyncio.Lock())


async def _settings(session: AsyncSession, shop_id: int | None) -> dict[str, str]:
    # Read the rows themselves, not the cached settings map: a change must start from what is saved.
    return {
        key: await get_setting(session, key, DEFAULT_SETTINGS.get(key, ""), reseller_id=shop_id)
        for key in _LEGACY_KEYS
    }


async def list_gateways(session: AsyncSession, shop_id: int | None) -> list[PspGateway]:
    """The shop's gateways in checkout order; the older single gateway when no list was saved."""
    return all_psp_gateways(await _settings(session, shop_id))


def _stored(gateway: PspGateway) -> dict[str, object]:
    return {
        "id": gateway.id,
        "name": gateway.name,
        "provider": gateway.provider,
        "merchant_id": gateway.merchant_id,
        "pay_url": gateway.pay_url,
        "request_method": gateway.request_method,
        "sandbox": gateway.sandbox,
        "enabled": gateway.enabled,
        "webhook_secret": gateway.webhook_secret,
    }


async def _save(session: AsyncSession, shop_id: int | None, gateways: list[PspGateway]) -> list[PspGateway]:
    raw = json.dumps([_stored(gateway) for gateway in gateways], ensure_ascii=False)
    await set_setting(session, KEY_PSP_GATEWAYS, raw, reseller_id=shop_id)
    return gateways


def find_gateway(gateways: list[PspGateway], gateway_id: str) -> PspGateway | None:
    return next((gateway for gateway in gateways if gateway.id == gateway_id), None)


def clean_name(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError(EMPTY_NAME)
    return text[:NAME_MAX]


def clean_provider(raw: str | None) -> str:
    name = str(raw or "").strip().lower()
    if name not in PROVIDERS:
        raise ValueError(UNKNOWN_PROVIDER)
    return name


def clean_secret(raw: str | None, limit: int) -> str:
    text = str(raw or "").strip()
    if not text or any(ch.isspace() for ch in text) or len(text) > limit:
        raise ValueError(BAD_SECRET)
    return text


def clean_pay_url(raw: str | None) -> str:
    text = str(raw or "").strip()
    if text == CLEAR_WORD:
        return ""
    if not text.startswith("https://") or len(text) > PAY_URL_MAX or any(ch.isspace() for ch in text):
        raise ValueError(BAD_PAY_URL)
    return text


def clean_webhook_secret(raw: str | None) -> str:
    text = str(raw or "").strip()
    return "" if text == CLEAR_WORD else clean_secret(text, WEBHOOK_SECRET_MAX)


# Typed fields of one gateway: field -> cleaner of the typed value.
TEXT_FIELDS: dict[str, Callable[[str | None], str]] = {
    "name": clean_name,
    "merchant_id": lambda raw: clean_secret(raw, MERCHANT_MAX),
    "pay_url": clean_pay_url,
    "webhook_secret": clean_webhook_secret,
}
SECRET_FIELDS = frozenset({"merchant_id", "webhook_secret"})


async def add_gateway(
    session: AsyncSession, shop_id: int | None, *, name: str, provider: str, merchant_id: str
) -> tuple[list[PspGateway], str]:
    """Append an enabled gateway; returns the list and the new gateway's id."""
    gateway = PspGateway(
        id=uuid.uuid4().hex[:12],
        name=clean_name(name),
        provider=clean_provider(provider),
        merchant_id=clean_secret(merchant_id, MERCHANT_MAX),
        pay_url="",
        request_method=REQUEST_METHODS[0],
        sandbox=False,
        enabled=True,
    )
    async with _lock(shop_id):
        gateways = await list_gateways(session, shop_id)
        if len(gateways) >= MAX_PSP_GATEWAYS:
            raise ValueError(FULL_LIST)
        return await _save(session, shop_id, [*gateways, gateway]), gateway.id


async def _change(
    session: AsyncSession,
    shop_id: int | None,
    gateway_id: str,
    change: Callable[[list[PspGateway], int], list[PspGateway]],
) -> list[PspGateway]:
    async with _lock(shop_id):
        gateways = await list_gateways(session, shop_id)
        index = next((i for i, gateway in enumerate(gateways) if gateway.id == gateway_id), None)
        if index is None:
            raise ValueError(NOT_FOUND)
        return await _save(session, shop_id, change(list(gateways), index))


def _replace_fields(**fields: object) -> Callable[[list[PspGateway], int], list[PspGateway]]:
    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        gateways[at] = replace(gateways[at], **fields)
        return gateways

    return change


async def set_text_field(
    session: AsyncSession, shop_id: int | None, gateway_id: str, field: str, raw: str | None
) -> list[PspGateway]:
    """Save one typed field; ``ValueError`` carries the Persian message."""
    cleaner = TEXT_FIELDS.get(field)
    if cleaner is None:
        raise ValueError(NOT_FOUND)
    value = cleaner(raw)
    return await _change(session, shop_id, gateway_id, _replace_fields(**{field: value}))


async def set_provider(session: AsyncSession, shop_id: int | None, gateway_id: str, provider: str) -> list[PspGateway]:
    value = clean_provider(provider)
    return await _change(session, shop_id, gateway_id, _replace_fields(provider=value))


async def toggle_flag(session: AsyncSession, shop_id: int | None, gateway_id: str, flag: str) -> list[PspGateway]:
    """Flip ``enabled`` or ``sandbox``."""
    if flag not in {"enabled", "sandbox"}:
        raise ValueError(NOT_FOUND)

    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        current = getattr(gateways[at], flag)
        gateways[at] = replace(gateways[at], **{flag: not current})
        return gateways

    return await _change(session, shop_id, gateway_id, change)


async def cycle_request_method(session: AsyncSession, shop_id: int | None, gateway_id: str) -> list[PspGateway]:
    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        methods = list(REQUEST_METHODS)
        current = gateways[at].request_method
        following = methods[(methods.index(current) + 1) % len(methods)] if current in methods else methods[0]
        gateways[at] = replace(gateways[at], request_method=following)
        return gateways

    return await _change(session, shop_id, gateway_id, change)


async def move_gateway(session: AsyncSession, shop_id: int | None, gateway_id: str, *, up: bool) -> list[PspGateway]:
    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        target = at - 1 if up else at + 1
        if 0 <= target < len(gateways):
            gateways[at], gateways[target] = gateways[target], gateways[at]
        return gateways

    return await _change(session, shop_id, gateway_id, change)


async def delete_gateway(session: AsyncSession, shop_id: int | None, gateway_id: str) -> list[PspGateway]:
    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        if len(gateways) <= 1:
            raise ValueError(LAST_GATEWAY)
        return gateways[:at] + gateways[at + 1 :]

    return await _change(session, shop_id, gateway_id, change)
