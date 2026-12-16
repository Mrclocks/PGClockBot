"""Add, edit, switch, reorder and remove API payment gateways from the bots.

The list is the same ``psp_gateways`` setting the web editor saves. A shop that never saved one
still pays through the older single gateway (``psp_*`` keys, id ``default``); once that gateway
has a credential, the first change from a bot stores it as the first row of the list, with the
same id, so an open checkout of it is still verified with its credential. Without a credential
it is only the default settings, not a gateway, and is left out of the list.

A new gateway asks only for the fields its provider uses (``psp_provider_fields``, the same
table the web form follows). Each change re-reads the list under a per-shop lock and refuses
values the web form or the provider would refuse, with a Persian message.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import blupal_webhook, variza_webhook
from app.services.numbers import to_fa_digits
from app.services.psp_gateways import (
    KEY_PSP_GATEWAYS,
    LEGACY_GATEWAY_ID,
    MAX_PSP_GATEWAYS,
    REQUEST_METHODS,
    PspGateway,
    all_psp_gateways,
)
from app.services.psp_provider_fields import FIELD_PROVIDERS, NOTES, PROVIDERS
from app.services.users import DEFAULT_SETTINGS, get_setting, set_setting

NAME_MAX = 64
KEY_MAX = 256
PAY_URL_MAX = 512
WEBHOOK_SECRET_MAX = 512
# Variza builds no payment link without its webhook secret; for the others it is optional.
REQUIRED_WEBHOOK_PROVIDERS = frozenset({"variza"})
BLUPAL_KEY_PREFIX = "blu_live_"
# What a new gateway is asked after its key, in this order, when its provider uses it.
SETUP_FIELDS = ("pay_url", "request_method", "webhook_secret", "sandbox")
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

PROVIDER_LABELS = dict(PROVIDERS)
FULL_LIST = f"حداکثر {to_fa_digits(MAX_PSP_GATEWAYS)} درگاه API در فهرست جا می‌شود."
NOT_FOUND = "این درگاه دیگر در فهرست نیست."
NOT_USED = "این گزینه برای ارائه‌دهندهٔ این درگاه نیست."
LAST_GATEWAY = "آخرین درگاه حذف نمی‌شود؛ برای قطع پرداخت آنلاین آن را خاموش کنید یا روش «درگاه API» را خاموش کنید."
UNKNOWN_PROVIDER = "این ارائه‌دهنده پشتیبانی نمی‌شود."
EMPTY_NAME = "نام درگاه را خالی نگذارید."
BAD_KEY = "کلید را بدون فاصله بفرستید."
BAD_BLUPAL_KEY = "کلید بلوپال باید با ⁦blu_live_⁩ شروع شود."
BAD_PAY_URL = "آدرس پایه باید با https:// شروع شود و فاصله نداشته باشد."
BAD_SECRET = "رمز وب‌هوک را بدون فاصله بفرستید؛ برای پاک کردن «-» بفرستید."
WEBHOOK_REQUIRED = "رمز وب‌هوک برای این درگاه لازم است؛ بدون آن لینک پرداخت ساخته نمی‌شود."
BAD_METHOD = "روش درخواست GET یا POST است."
# Typed instead of a value to clear the optional webhook secret.
CLEAR_WORD = "-"

_locks: dict[int | None, asyncio.Lock] = {}


def _lock(shop_id: int | None) -> asyncio.Lock:
    return _locks.setdefault(shop_id, asyncio.Lock())


def provider_label(provider: str) -> str:
    return PROVIDER_LABELS.get(provider, provider)


def short_label(provider: str) -> str:
    """The provider's name without the Latin name in brackets, used as a new gateway's name."""
    return provider_label(provider).split(" (")[0]


def uses(field: str, provider: str) -> bool:
    """Whether a gateway of this provider uses the field; a field no provider owns is shared."""
    owners = FIELD_PROVIDERS.get(field)
    return owners is None or provider in owners


def needs_key(provider: str) -> bool:
    return uses("merchant", provider) or uses("api_key", provider)


def key_label(provider: str) -> str:
    return "مرچنت (Merchant ID)" if uses("merchant", provider) else "کلید API"


def provider_note(provider: str) -> str:
    return NOTES.get(f"note_{provider}", "")


def setup_fields(provider: str) -> tuple[str, ...]:
    """The fields a new gateway of this provider is asked after its key."""
    return tuple(field for field in SETUP_FIELDS if uses(field, provider))


def webhook_is_required(provider: str) -> bool:
    return provider in REQUIRED_WEBHOOK_PROVIDERS


def webhook_address(provider: str, shop_id: int | None) -> tuple[str, str]:
    """The webhook URL the shop registers with the provider, or a hint why it is missing yet."""
    tenant_key = int(shop_id or 0)
    if provider == "blupal":
        address = blupal_webhook.webhook_address(tenant_key, for_platform=shop_id is None)
        return address.url, address.missing_hint
    if provider == "variza":
        url = variza_webhook.webhook_url(tenant_key)
        return url, "" if url else "آدرس هنوز آماده نیست؛ آدرس عمومی HTTPS پنل باید تنظیم شود."
    return "", ""


async def _settings(session: AsyncSession, shop_id: int | None) -> dict[str, str]:
    # Read the rows themselves, not the cached settings map: a change must start from what is saved.
    return {
        key: await get_setting(session, key, DEFAULT_SETTINGS.get(key, ""), reseller_id=shop_id)
        for key in _LEGACY_KEYS
    }


def _is_placeholder(gateway: PspGateway) -> bool:
    return gateway.id == LEGACY_GATEWAY_ID and not gateway.merchant_id and needs_key(gateway.provider)


async def list_gateways(session: AsyncSession, shop_id: int | None) -> list[PspGateway]:
    """The shop's gateways in checkout order; the older single gateway only once it has a credential."""
    return [gateway for gateway in all_psp_gateways(await _settings(session, shop_id)) if not _is_placeholder(gateway)]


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


def clean_provider(raw: str | None) -> str:
    name = str(raw or "").strip().lower()
    if name not in PROVIDER_LABELS:
        raise ValueError(UNKNOWN_PROVIDER)
    return name


def clean_name(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError(EMPTY_NAME)
    return text[:NAME_MAX]


def clean_key(provider: str, raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text or any(ch.isspace() for ch in text) or len(text) > KEY_MAX:
        raise ValueError(BAD_KEY)
    if provider == "blupal" and not text.startswith(BLUPAL_KEY_PREFIX):
        raise ValueError(BAD_BLUPAL_KEY)
    return text


def clean_pay_url(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text.startswith("https://") or len(text) > PAY_URL_MAX or any(ch.isspace() for ch in text):
        raise ValueError(BAD_PAY_URL)
    return text


def clean_webhook_secret(provider: str, raw: str | None) -> str:
    text = str(raw or "").strip()
    if text == CLEAR_WORD:
        if webhook_is_required(provider):
            raise ValueError(WEBHOOK_REQUIRED)
        return ""
    if not text or any(ch.isspace() for ch in text) or len(text) > WEBHOOK_SECRET_MAX:
        raise ValueError(BAD_SECRET)
    return text


def _unique_name(base: str, gateways: list[PspGateway]) -> str:
    taken = {gateway.name for gateway in gateways}
    if base not in taken:
        return base
    number = 2
    while f"{base} {to_fa_digits(number)}" in taken:
        number += 1
    return f"{base} {to_fa_digits(number)}"


async def add_gateway(
    session: AsyncSession, shop_id: int | None, *, provider: str, key: str | None, enabled: bool
) -> tuple[list[PspGateway], str]:
    """Append a gateway named after its provider; returns the list and the new gateway's id.

    A gateway whose setup still has questions is added switched off and switched on at the end.
    """
    provider = clean_provider(provider)
    merchant_id = clean_key(provider, key) if needs_key(provider) else ""
    async with _lock(shop_id):
        gateways = await list_gateways(session, shop_id)
        if len(gateways) >= MAX_PSP_GATEWAYS:
            raise ValueError(FULL_LIST)
        gateway = PspGateway(
            id=uuid.uuid4().hex[:12],
            name=_unique_name(short_label(provider), gateways),
            provider=provider,
            merchant_id=merchant_id,
            pay_url="",
            request_method=REQUEST_METHODS[0],
            sandbox=False,
            enabled=enabled,
        )
        return await _save(session, shop_id, [*gateways, gateway]), gateway.id


Change = Callable[[list[PspGateway], int], list[PspGateway]]


async def _change(session: AsyncSession, shop_id: int | None, gateway_id: str, change: Change) -> list[PspGateway]:
    async with _lock(shop_id):
        gateways = await list_gateways(session, shop_id)
        index = next((i for i, gateway in enumerate(gateways) if gateway.id == gateway_id), None)
        if index is None:
            raise ValueError(NOT_FOUND)
        return await _save(session, shop_id, change(list(gateways), index))


def _typed_value(field: str, gateway: PspGateway, raw: str | None) -> dict[str, object]:
    """The gateway attribute a typed field sets, checked against the gateway's provider."""
    provider = gateway.provider
    if field == "name":
        return {"name": clean_name(raw)}
    if field == "key" and needs_key(provider):
        return {"merchant_id": clean_key(provider, raw)}
    if field == "pay_url" and uses("pay_url", provider):
        return {"pay_url": clean_pay_url(raw)}
    if field == "webhook_secret" and uses("webhook_secret", provider):
        return {"webhook_secret": clean_webhook_secret(provider, raw)}
    raise ValueError(NOT_USED)


async def set_text_field(
    session: AsyncSession, shop_id: int | None, gateway_id: str, field: str, raw: str | None
) -> list[PspGateway]:
    """Save one typed field (name, key, pay_url or webhook_secret); ``ValueError`` carries the Persian message."""

    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        gateways[at] = replace(gateways[at], **_typed_value(field, gateways[at], raw))
        return gateways

    return await _change(session, shop_id, gateway_id, change)


async def set_flag(
    session: AsyncSession, shop_id: int | None, gateway_id: str, flag: str, *, on: bool
) -> list[PspGateway]:
    """Set ``enabled`` or ``sandbox`` to an explicit value, so a repeated tap changes nothing."""
    if flag not in {"enabled", "sandbox"}:
        raise ValueError(NOT_FOUND)

    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        if flag == "sandbox" and not uses("sandbox", gateways[at].provider):
            raise ValueError(NOT_USED)
        gateways[at] = replace(gateways[at], **{flag: on})
        return gateways

    return await _change(session, shop_id, gateway_id, change)


async def set_request_method(session: AsyncSession, shop_id: int | None, gateway_id: str, method: str) -> list[PspGateway]:
    value = str(method or "").upper()
    if value not in REQUEST_METHODS:
        raise ValueError(BAD_METHOD)

    def change(gateways: list[PspGateway], at: int) -> list[PspGateway]:
        if not uses("request_method", gateways[at].provider):
            raise ValueError(NOT_USED)
        gateways[at] = replace(gateways[at], request_method=value)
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
