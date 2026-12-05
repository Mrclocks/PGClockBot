"""Edit and describe a shop's per-asset crypto rate rules, for the web panel and the bots.

The assets listed are those of the shop's wallets, in wallet order, so a new wallet's asset shows
up by itself. Every typed value is checked here with the same rules ``crypto_rates`` reads with,
so a saved value is never silently ignored later. A shop changes only its own rules.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import crypto_rates as cr
from app.services.crypto_rate_fetch import MAX_PATH_PARTS, last_failure
from app.services.formatting import format_money
from app.services.numbers import normalize_digits, to_fa_digits
from app.services.payment_destinations import parse_payment_crypto_wallets
from app.services.url_safety import UnsafeUrlError, validate_public_https_url
from app.services.users import clear_settings_cache, get_all_settings, set_setting
from app.services.web_numbers import persian_display

SAMPLE_TOMAN = 1_000_000
# The web list's figures read like the rest of the panel (Persian digits and separators, DESIGN_SYSTEM.md §2).
_fa_rate = persian_display(cr.format_rate)
_fa_money = persian_display(format_money)
_fa_text = persian_display(str)
# The fixed decimal places an asset can use; a blank value means the automatic choice.
DECIMAL_CHOICES: tuple[tuple[str, str], ...] = tuple(
    (str(places), f"{to_fa_digits(places)} رقم") for places in range(cr.MAX_DECIMALS + 1)
)
MODE_LABELS = {cr.MODE_OFF: "خاموش", cr.MODE_MANUAL: "نرخ دستی", cr.MODE_API: "نرخ از API"}
FIELD_LABELS = {
    "manual": "نرخ دستی (تومان برای هر واحد)",
    "path": "مسیر عدد در JSON",
    "url": "آدرس API",
    "divisor": "تقسیم‌کنندهٔ نرخ",
    "margin": "حاشیه (٪)",
    "decimals": "رقم اعشار",
}
FIELD_PROMPTS = {
    "manual": "نرخ هر واحد را به تومان بفرستید؛ مثلاً 98500. در حالت API وقتی API جواب ندهد همین به کار می‌رود.",
    "path": "مسیر عدد در جواب JSON را با نقطه بفرستید؛ مثلاً stats.usdt-rls.latest یا data.0.price",
    "url": "آدرس API این ارز را بفرستید (فقط https عمومی و پاسخ JSON). برای خالی کردن «-» بفرستید.",
    "divisor": "اگر API این ارز ریال می‌دهد 10 بفرستید تا تومان شود. برای برگشت به 1 «-» بفرستید.",
    "margin": "درصدی که مشتری بیشتر از نرخ می‌پردازد (۰ تا ۲۰)؛ مثلاً 1.5. برای صفر «-» بفرستید.",
    "decimals": "تعداد رقم اعشار مبلغ را بفرستید (۰ تا ۶). برای انتخاب خودکار از روی نرخ «-» بفرستید.",
}
EDITABLE_FIELDS = tuple(FIELD_LABELS)
_PATH = re.compile(r"^[A-Za-z0-9_-]{1,64}(\.[A-Za-z0-9_-]{1,64}){0,%d}$" % (MAX_PATH_PARTS - 1))
_DECIMAL_HINT = "با رقم و حداکثر ۶ رقم اعشار بفرستید؛ مثلاً 98500 یا 1.5"
NO_ASSET = "این ارز در آدرس‌های ولت این فروشگاه نیست."


@dataclass(frozen=True, slots=True)
class AssetStatus:
    """One asset row of the «نرخ ارزها» list: its rule and whether it can quote right now."""

    asset: str
    rule: cr.AssetRule
    rate: Decimal | None
    source: str  # "api", "manual" or "" (no rate)
    age_seconds: int | None
    sample_amount: str  # what SAMPLE_TOMAN converts to («10.16»), blank without a rate
    problem: str  # why the asset's wallets refuse payments, blank when fine
    networks: tuple[str, ...] = ()  # the network of each of the asset's wallets, in wallet order
    api_error: str = ""  # why its last API read failed, in API mode; blank otherwise

    @property
    def mode_label(self) -> str:
        return MODE_LABELS[self.rule.mode]

    @property
    def source_text(self) -> str:
        return rate_source_text(self)

    @property
    def sample_text(self) -> str:
        """«1,000,000 تومان = 10.16 USDT» for the bot; blank without a rate."""
        return f"{SAMPLE_TOMAN:,} تومان = {self.sample_amount} {self.asset}" if self.sample_amount else ""

    @property
    def wallets_text(self) -> str:
        """«TRC20» for one wallet, «۲ ولت · TRC20، TON» for more: which wallets share this asset's rate."""
        names = "، ".join(dict.fromkeys(network for network in self.networks if network))
        if len(self.networks) <= 1:
            return "" if names == self.asset else names
        count = f"{to_fa_digits(len(self.networks))} ولت"
        return f"{count} · {names}" if names else count

    @property
    def web_rate_text(self) -> str:
        """«نرخ فعلی ۹۸٬۵۰۰ تومان، نرخ دستی؛ ۱٬۰۰۰٬۰۰۰ تومان =» in Persian digits; blank without a rate."""
        if self.rate is None:
            return ""
        rate = _fa_rate(self.rate)
        return f"نرخ فعلی {rate} تومان، {_fa_text(rate_source_text(self))}؛ {_fa_money(SAMPLE_TOMAN)} تومان ="

    @property
    def web_sample_text(self) -> str:
        """The converted sample in Persian digits («۱۰٫۱۶»); the template adds the asset."""
        return _fa_text(self.sample_amount)


@dataclass(frozen=True, slots=True)
class RulesView:
    """What the web list needs: the saved rules to post back, and one row per wallet asset."""

    rules_json: str
    rows: list[AssetStatus]
    decimal_choices: tuple[tuple[str, str], ...] = DECIMAL_CHOICES


def wallet_networks(ui: Mapping[str, str]) -> dict[str, list[str]]:
    """Each valid asset symbol of the shop's wallets (on or off), in wallet order, with the network of each wallet."""
    networks: dict[str, list[str]] = {}
    for wallet in parse_payment_crypto_wallets(ui.get("payment_crypto_wallets")):
        asset = cr.normalize_asset(wallet.get("asset"))
        if not asset or (asset not in networks and len(networks) >= cr.MAX_ASSETS):
            continue
        networks.setdefault(asset, []).append(str(wallet.get("network") or "").strip())
    return networks


def wallet_assets(ui: Mapping[str, str]) -> list[str]:
    """The distinct valid asset symbols of the shop's wallets (on or off), in wallet order."""
    return list(wallet_networks(ui))


def _problem(rule: cr.AssetRule, resolved: cr.AssetRate | None, rate: Decimal | None, api_error: str) -> str:
    if rule.mode == cr.MODE_OFF or rate is not None:
        return ""
    if rule.mode == cr.MODE_MANUAL:
        return "نرخ دستی وارد نشده؛ ولت‌های این ارز پرداخت نمی‌گیرند."
    if resolved is None or not resolved.api_url or not resolved.api_path:
        return "آدرس API یا مسیر عدد خالی است و نرخ پشتیبان هم نیست؛ ولت‌های این ارز پرداخت نمی‌گیرند."
    if api_error:
        return f"{api_error} نرخ پشتیبان هم نیست؛ ولت‌های این ارز فعلاً پرداخت نمی‌گیرند."
    return "هنوز نرخی از API خوانده نشده و نرخ پشتیبان هم نیست؛ ولت‌های این ارز فعلاً پرداخت نمی‌گیرند."


def _status(asset: str, rule: cr.AssetRule, ui: Mapping[str, str], scope: int, now: float) -> AssetStatus:
    config = cr.config_from_settings(ui)
    resolved = config.assets.get(asset) if config is not None else None
    cached = cr.cached_rate(scope, asset, now=now) if resolved and resolved.mode == cr.MODE_API else None
    rate = cached[0] if cached else (resolved.manual_rate if resolved else None)
    source = "api" if cached else ("manual" if rate is not None else "")
    api_error = last_failure(scope, asset) if rule.mode == cr.MODE_API else ""
    sample = ""
    if resolved is not None and rate is not None:
        micro = cr.amount_micro(SAMPLE_TOMAN, rate, resolved.margin_bps, decimals=cr.step_decimals(rate, resolved.decimals))
        sample = cr.format_amount(micro)
    return AssetStatus(
        asset=asset,
        rule=rule,
        rate=rate,
        source=source,
        age_seconds=int(cached[1]) if cached else None,
        sample_amount=sample,
        problem=_problem(rule, resolved, rate, api_error),
        api_error=api_error,
    )


def asset_statuses(ui: Mapping[str, str], *, scope: int | None, now: float | None = None) -> list[AssetStatus]:
    """One status per wallet asset, with its saved rule (off when it has none)."""
    rules = cr.stored_rules(ui)
    moment = time.monotonic() if now is None else now
    return [
        replace(_status(asset, rules.get(asset, cr.AssetRule()), ui, int(scope or 0), moment), networks=tuple(networks))
        for asset, networks in wallet_networks(ui).items()
    ]


def web_view(ui: Mapping[str, str], scope: int | None) -> RulesView:
    """The web «تبدیل تومان به هر ارز» list of one shop (``None`` = platform)."""
    return RulesView(rules_json=cr.dump_rules(cr.stored_rules(ui)), rows=asset_statuses(ui, scope=scope))


def rate_source_text(status: AssetStatus) -> str:
    """«از API، ۲ دقیقه پیش» / «نرخ دستی» / blank: where the shown rate came from."""
    if status.source == "manual":
        return "نرخ دستی"
    if status.source != "api" or status.age_seconds is None:
        return ""
    minutes = status.age_seconds // 60
    return "از API، همین الان" if minutes < 1 else f"از API، {minutes} دقیقه پیش"


def _clean_number(text: str, *, maximum: Decimal, message: str) -> str:
    value = normalize_digits(text).strip()
    if cr.parse_decimal(value, maximum=maximum) is None:
        raise ValueError(message)
    return value


def _clean_path(text: str) -> str:
    if not _PATH.match(text):
        raise ValueError("مسیر عدد را با نقطه و حروف انگلیسی بفرستید؛ مثلاً data.0.price")
    return text


def _clean_url(text: str) -> str:
    try:
        return validate_public_https_url(text)[0]
    except UnsafeUrlError as exc:
        raise ValueError(str(exc)) from exc


def normalize_rule_field(field: str, raw: object) -> str:
    """The stored form of one typed rule value; blank clears an optional one. ``ValueError`` is Persian."""
    text = str(raw or "").strip()
    if field not in EDITABLE_FIELDS:
        raise ValueError("این تنظیم قابل ویرایش نیست")
    if text in cr.CLEAR_WORDS or not text:
        if field == "path":
            raise ValueError("مسیر عدد در حالت API لازم است؛ مثلاً data.0.price")
        return ""
    if field == "manual":
        return _clean_number(text, maximum=cr.MAX_RATE, message=f"نرخ دستی (تومان) را {_DECIMAL_HINT}")
    if field == "divisor":
        return _clean_number(text, maximum=cr.MAX_DIVISOR, message="تقسیم‌کننده عددی مثبت است؛ مثلاً 10")
    if field == "margin":
        value = normalize_digits(text).strip()
        if cr.margin_bps(value) is None:
            raise ValueError(f"حاشیه بین ۰ و ۲۰ درصد است؛ {_DECIMAL_HINT}")
        return value
    if field == "decimals":
        value = normalize_digits(text).strip()
        if cr.parse_decimals(value) is None:
            raise ValueError("رقم اعشار عددی از ۰ تا ۶ است.")
        return value
    return _clean_path(text) if field == "path" else _clean_url(text)


def _lenient(field: str, raw: object) -> str:
    try:
        return normalize_rule_field(field, raw)
    except ValueError:
        return ""


def normalize_rules_json(raw: str) -> str:
    """The stored form of the rules a web form sent: unknown assets dropped, invalid values blanked.

    The form checks each value in the browser first; this keeps a hand-made request from storing
    a value the readers would refuse.
    """
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        data = {}
    rules: dict[str, cr.AssetRule] = {}
    for key, entry in (data.items() if isinstance(data, dict) else ()):
        asset = cr.normalize_asset(key)
        if not asset or not isinstance(entry, dict) or len(rules) >= cr.MAX_ASSETS:
            continue
        mode = str(entry.get("mode") or "").strip().lower()
        values = {field: _lenient(field, entry.get(field)) for field in EDITABLE_FIELDS}
        rules[asset] = cr.AssetRule(mode=mode if mode in cr.MODES else cr.MODE_OFF, **values)
    return cr.dump_rules(rules)


def normalize_rules_form(payload: dict[str, str]) -> None:
    """Normalize a submitted settings form's asset rules in place, when the form carried them."""
    if cr.ASSETS_KEY in payload:
        payload[cr.ASSETS_KEY] = normalize_rules_json(payload[cr.ASSETS_KEY])


_locks: dict[int | None, asyncio.Lock] = {}


def _lock(shop_id: int | None) -> asyncio.Lock:
    return _locks.setdefault(shop_id, asyncio.Lock())


async def update_rule(session: AsyncSession, shop_id: int | None, asset: str, **changes: str) -> cr.AssetRule:
    """Change one asset's rule of one shop (``None`` = platform) and save every rule; returns the new rule.

    Re-reads the saved rules under a per-shop lock, so two quick edits of different assets both stay.
    The first save also writes the single-asset setup saved before rules existed, so it is kept.
    """
    unknown = set(changes) - set(cr.RULE_FIELDS)
    if unknown:
        raise ValueError("این تنظیم قابل ویرایش نیست")
    async with _lock(shop_id):
        clear_settings_cache(shop_id)
        ui = await get_all_settings(session, reseller_id=shop_id)
        if asset not in wallet_assets(ui):
            raise ValueError(NO_ASSET)
        rules = cr.stored_rules(ui)
        rule = replace(rules.get(asset, cr.AssetRule()), **changes)
        rules[asset] = rule
        await set_setting(session, cr.ASSETS_KEY, cr.dump_rules(rules), reseller_id=shop_id)
    return rule


async def set_mode(session: AsyncSession, shop_id: int | None, asset: str, mode: str) -> cr.AssetRule:
    if mode not in cr.MODES:
        raise ValueError("این حالت تعریف نشده است")
    return await update_rule(session, shop_id, asset, mode=mode)


async def set_field(session: AsyncSession, shop_id: int | None, asset: str, field: str, raw: object) -> cr.AssetRule:
    return await update_rule(session, shop_id, asset, **{field: normalize_rule_field(field, raw)})
