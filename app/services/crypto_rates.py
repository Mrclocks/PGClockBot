"""Turn a toman price into a crypto amount at the rate a shop set for that asset, and lock it on the payment.

Each shop (``None`` = the platform) keeps one rule per asset: off (the customer sees the toman
price), a manual rate, or a rate read from an HTTPS JSON API. Wallets of one asset on different
networks share its rule. The API address, divisor and margin are shop-wide defaults a rule may
override. A background job fetches API rates (``crypto_rate_fetch``), so a customer's tap never
waits on a network call; an API rate that is stale, absurd or a sudden jump is not used and the
asset's manual rate, if any, takes over. An asset without a usable rate stops only its own wallets.

Amounts are integers in millionths of the asset, rounded up to the asset's step so the customer
never underpays; no float is used for money. The quote (amount, rate, expiry) and the wallet paid to
are saved on the payment, so staff review a receipt against what the customer was shown.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Payment, PaymentStatus
from app.services.numbers import normalize_digits

logger = logging.getLogger(__name__)

# Shop-wide settings: defaults every asset rule inherits.
URL_KEY = "crypto_rate_api_url"
DIVISOR_KEY = "crypto_rate_api_divisor"
MARGIN_KEY = "crypto_rate_margin_percent"
MINUTES_KEY = "crypto_quote_minutes"
# One JSON object: asset symbol -> its rule (see ``AssetRule``).
ASSETS_KEY = "crypto_asset_rates"
# The single-asset conversion saved before per-asset rules; read only while ASSETS_KEY is unset.
MODE_KEY = "crypto_rate_mode"
ASSET_KEY = "crypto_rate_asset"
MANUAL_KEY = "crypto_rate_manual"
PATH_KEY = "crypto_rate_api_path"
MODE_OFF, MODE_MANUAL, MODE_API = "off", "manual", "api"
MODES = (MODE_OFF, MODE_MANUAL, MODE_API)

AMOUNT_SCALE = 10**6
MAX_DECIMALS = 6  # one millionth, the stored precision
LEGACY_DECIMALS = 2  # what the single-asset conversion always showed
# An automatic step is the coarsest whose value stays at or under this many toman.
AUTO_STEP_TOMAN = Decimal(1000)
RATE_SCALE = 10**4
MAX_RATE = Decimal(10**12)
MAX_AMOUNT_MICRO = 10**15  # a billion units: anything larger means a broken rate
MAX_MARGIN = Decimal(20)
MAX_DIVISOR = Decimal(1_000_000)
MAX_ASSETS = 20
RULE_TEXT_MAX = 2048
DEFAULT_MINUTES, MIN_MINUTES, MAX_MINUTES = 15, 1, 120
RATE_MAX_AGE_SECONDS = 30 * 60
JUMP_GUARD_SECONDS = 60 * 60
MAX_JUMP_RATIO = Decimal("0.25")
_NUMBER = re.compile(r"^[0-9]{1,12}(\.[0-9]{1,6})?$")
_ASSET = re.compile(r"^[A-Z0-9]{2,16}$")


class RateUnavailable(ValueError):
    """No usable rate right now; the message is safe to show to the customer."""


UNAVAILABLE_TEXT = "نرخ ارز فعلاً در دسترس نیست؛ کمی بعد دوباره تلاش کنید یا روش پرداخت دیگری را انتخاب کنید."


@dataclass(frozen=True, slots=True)
class AssetRule:
    """One asset's rule as the shop saved it; a blank override means «use the shop-wide value»."""

    mode: str = MODE_OFF
    manual: str = ""
    path: str = ""
    url: str = ""
    divisor: str = ""
    margin: str = ""
    decimals: str = ""  # blank = automatic


RULE_FIELDS: tuple[str, ...] = AssetRule.__slots__


@dataclass(frozen=True, slots=True)
class AssetRate:
    """An asset rule resolved against the shop-wide defaults: what quoting and fetching use."""

    asset: str
    mode: str
    manual_rate: Decimal | None
    api_url: str
    api_path: str
    divisor: Decimal
    margin_bps: int
    decimals: int | None  # None = automatic, from the rate

    @property
    def rate_source(self) -> str:
        """What an API rate of this rule is read from; a rate read with other settings is never used for it."""
        return f"{self.api_url}\n{self.api_path}\n{self.divisor}"

    @property
    def reads_api(self) -> bool:
        return self.mode == MODE_API and bool(self.api_url and self.api_path)


@dataclass(frozen=True, slots=True)
class RateConfig:
    """The assets a shop converts (mode manual or api) and how long a quote holds."""

    assets: Mapping[str, AssetRate]
    quote_minutes: int


@dataclass(frozen=True, slots=True)
class CryptoQuote:
    asset: str
    amount_micro: int
    rate_scaled: int
    expires_at: datetime


def parse_decimal(raw: object, *, maximum: Decimal = MAX_RATE) -> Decimal | None:
    """A positive plain decimal number from text (digits and one dot), else None."""
    text = str(raw or "").strip()
    if not _NUMBER.match(text):
        return None
    value = Decimal(text)
    return value if 0 < value <= maximum else None


def normalize_asset(raw: object) -> str | None:
    """The asset symbol in its stored form (upper case, 2 to 16 letters or digits), else None."""
    text = str(raw or "").strip().upper()
    return text if _ASSET.match(text) else None


def _bounded_int(raw: object, *, default: int, low: int, high: int) -> int:
    text = str(raw or "").strip()
    return min(max(int(text), low), high) if text.isascii() and text.isdigit() and len(text) <= 6 else default


def margin_bps(raw: object) -> int | None:
    """A margin percent (0 to 20) in hundredths of a percent; None when blank or malformed."""
    text = str(raw or "").strip()
    if text == "0":
        return 0
    value = parse_decimal(text, maximum=MAX_MARGIN)
    return int(value * 100) if value is not None else None


def parse_decimals(raw: object) -> int | None:
    """A fixed number of decimals (0 to 6); None means automatic."""
    text = str(raw or "").strip()
    return int(text) if len(text) == 1 and text.isdigit() and int(text) <= MAX_DECIMALS else None


def _rule_from(entry: Mapping[str, object]) -> AssetRule:
    values = {field: str(entry.get(field) if entry.get(field) is not None else "").strip()[:RULE_TEXT_MAX] for field in RULE_FIELDS}
    values["mode"] = values["mode"].lower() if values["mode"].lower() in MODES else MODE_OFF
    return AssetRule(**values)


def _legacy_rules(settings: Mapping[str, str]) -> dict[str, AssetRule]:
    mode = str(settings.get(MODE_KEY) or MODE_OFF).strip().lower()
    asset = normalize_asset(settings.get(ASSET_KEY) or "USDT")
    if mode not in {MODE_MANUAL, MODE_API} or asset is None:
        return {}
    return {
        asset: AssetRule(
            mode=mode,
            manual=normalize_digits(str(settings.get(MANUAL_KEY) or "")).strip(),
            path=str(settings.get(PATH_KEY) or "").strip(),
            decimals=str(LEGACY_DECIMALS),
        )
    }


def _non_default(raw: object, default: str) -> str:
    text = str(raw or "").strip()
    return "" if text in {"", default} else text


def _with_shop_values(rule: AssetRule, settings: Mapping[str, str]) -> AssetRule:
    """The rule with the shop-wide API address, divisor and margin of earlier releases written into its blanks.

    Those values are no longer edited on their own: each asset shows and saves its own, so a shop
    that set them once keeps them, and the next save stores them in the asset's rule.
    """
    return replace(
        rule,
        url=rule.url or _non_default(settings.get(URL_KEY), ""),
        divisor=rule.divisor or _non_default(settings.get(DIVISOR_KEY), "1"),
        margin=rule.margin or _non_default(settings.get(MARGIN_KEY), "0"),
    )


def stored_rules(settings: Mapping[str, str]) -> dict[str, AssetRule]:
    """Every asset rule a shop saved, by symbol; the single-asset setup when none was saved yet."""
    return {asset: _with_shop_values(rule, settings) for asset, rule in _saved_rules(settings).items()}


def _saved_rules(settings: Mapping[str, str]) -> dict[str, AssetRule]:
    raw = settings.get(ASSETS_KEY)
    if raw is None or not str(raw).strip():
        return _legacy_rules(settings)
    try:
        data = json.loads(str(raw))
    except ValueError:
        logger.warning("crypto asset rules are not valid JSON; conversion is off")
        return {}
    if not isinstance(data, dict):
        return {}
    rules: dict[str, AssetRule] = {}
    for key, entry in data.items():
        asset = normalize_asset(key)
        if asset and isinstance(entry, dict) and len(rules) < MAX_ASSETS:
            rules[asset] = _rule_from(entry)
    return rules


def dump_rules(rules: Mapping[str, AssetRule]) -> str:
    """The stored form of a set of rules; fields left blank are not written."""
    data = {
        asset: {field: getattr(rule, field) for field in RULE_FIELDS if getattr(rule, field)}
        for asset, rule in list(rules.items())[:MAX_ASSETS]
    }
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def _resolve(asset: str, rule: AssetRule) -> AssetRate:
    return AssetRate(
        asset=asset,
        mode=rule.mode,
        manual_rate=parse_decimal(normalize_digits(rule.manual)),
        api_url=rule.url,
        api_path=rule.path,
        divisor=parse_decimal(rule.divisor, maximum=MAX_DIVISOR) or Decimal(1),
        margin_bps=margin_bps(rule.margin or "0") or 0,
        decimals=parse_decimals(rule.decimals),
    )


def config_from_settings(settings: Mapping[str, str]) -> RateConfig | None:
    """The shop's conversion setup, or None while it converts no asset."""
    assets = {
        asset: _resolve(asset, rule)
        for asset, rule in stored_rules(settings).items()
        if rule.mode in {MODE_MANUAL, MODE_API}
    }
    if not assets:
        return None
    minutes = _bounded_int(settings.get(MINUTES_KEY), default=DEFAULT_MINUTES, low=MIN_MINUTES, high=MAX_MINUTES)
    return RateConfig(assets=assets, quote_minutes=minutes)


# Optional rule fields a bot admin clears by typing one of these.
CLEAR_WORDS = frozenset({"-", "پیش‌فرض", "پیشفرض"})


# (scope, asset) -> (rate, monotonic seconds when it was read, AssetRate.rate_source); scope 0 is the platform.
# The source is kept so a rate read before the shop changed or cleared the address, path or divisor is
# never quoted, and a corrected setup is not held back by the jump guard of the wrong one.
_RATES: dict[tuple[int, str], tuple[Decimal, float, str]] = {}


def store_api_rate(scope: int, asset: str, rate: Decimal, *, source: str, now: float | None = None) -> bool:
    """Remember an asset's API rate unless it jumped implausibly from a recent one of the same source; True when stored."""
    moment = time.monotonic() if now is None else now
    key = (int(scope), asset)
    previous = _RATES.get(key)
    if previous and previous[2] == source and moment - previous[1] < JUMP_GUARD_SECONDS:
        if abs(rate - previous[0]) / previous[0] > MAX_JUMP_RATIO:
            logger.warning("crypto rate jump ignored scope=%s asset=%s", scope, asset)
            return False
    _RATES[key] = (rate, moment, source)
    return True


def forget_rates() -> None:
    _RATES.clear()


def cached_rate(scope: int, asset: str, *, source: str, now: float | None = None) -> tuple[Decimal, float] | None:
    """The asset's last API rate from this source and its age in seconds, while it is fresh enough to quote with."""
    cached = _RATES.get((int(scope), asset))
    if cached is None or cached[2] != source:
        return None
    age = (time.monotonic() if now is None else now) - cached[1]
    return (cached[0], age) if age <= RATE_MAX_AGE_SECONDS else None


def api_rate(rule: AssetRate, scope: int, *, now: float | None = None) -> tuple[Decimal, float] | None:
    """The fresh API rate read with this rule's current address, path and divisor, and its age; None otherwise."""
    if not rule.reads_api:
        return None
    return cached_rate(scope, rule.asset, source=rule.rate_source, now=now)


def current_rate(rule: AssetRate, scope: int, *, now: float | None = None) -> Decimal | None:
    """The rate to quote with: a fresh API rate of the current setup in API mode, else the manual rate, else None."""
    cached = api_rate(rule, scope, now=now)
    return cached[0] if cached is not None else rule.manual_rate


def step_decimals(rate: Decimal, fixed: int | None) -> int:
    """The decimals an amount is rounded up to: the fixed ones, or the fewest whose step costs at most ~1000 toman."""
    if fixed is not None:
        return fixed
    for places in range(MAX_DECIMALS + 1):
        if rate / (10**places) <= AUTO_STEP_TOMAN:
            return places
    return MAX_DECIMALS


def amount_micro(toman: int, rate: Decimal, margin: int, *, decimals: int) -> int:
    """The crypto amount for a toman price, rounded up to ``decimals`` so the customer never underpays."""
    units = Decimal(int(toman)) / rate * Decimal(10_000 + int(margin)) / Decimal(10_000)
    micro = math.ceil(units * AMOUNT_SCALE)
    step = 10 ** (MAX_DECIMALS - min(max(int(decimals), 0), MAX_DECIMALS))
    return -(-micro // step) * step


def format_amount(micro: int) -> str:
    """An amount as typed into a wallet: no trailing zeros past the second decimal."""
    whole, _, fraction = f"{Decimal(int(micro)) / AMOUNT_SCALE:.6f}".partition(".")
    return f"{whole}.{fraction.rstrip('0').ljust(2, '0')}"


def format_rate(rate: Decimal) -> str:
    """A toman rate for staff and admins: thousands grouped, at most four decimals."""
    exact = rate.quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    text = f"{exact:,.4f}".rstrip("0").rstrip(".")
    return text or "0"


def quote_for(
    config: RateConfig | None, *, scope: int, wallet_asset: str, toman: int, now: datetime | None = None
) -> CryptoQuote | None:
    """None when this shop does not convert this asset; RateUnavailable when it should but has no rate."""
    asset = normalize_asset(wallet_asset)
    rule = config.assets.get(asset) if config is not None and asset else None
    if rule is None:
        return None
    rate = current_rate(rule, scope)
    if rate is None or int(toman) <= 0:
        raise RateUnavailable(UNAVAILABLE_TEXT)
    micro = amount_micro(toman, rate, rule.margin_bps, decimals=step_decimals(rate, rule.decimals))
    if not 0 < micro <= MAX_AMOUNT_MICRO:
        logger.warning("crypto amount out of range scope=%s asset=%s", scope, asset)
        raise RateUnavailable(UNAVAILABLE_TEXT)
    moment = now or datetime.now(timezone.utc)
    return CryptoQuote(
        asset=rule.asset,
        amount_micro=micro,
        rate_scaled=int(rate * RATE_SCALE),
        expires_at=moment + timedelta(minutes=config.quote_minutes),
    )


def wallet_asset(wallet: Mapping[str, object] | None) -> str:
    return str((wallet or {}).get("asset") or "USDT")


def quote_for_wallet(
    ui: Mapping[str, str], *, scope: int | None, wallet: Mapping[str, object] | None, toman: int
) -> CryptoQuote | None:
    """The quote for paying ``toman`` to this wallet of the shop ``scope`` (None = platform), or None.

    The one entry point for every crypto payment (bot orders, bot and Mini App top-ups), so they
    all show the same amount. Raises ``RateUnavailable`` before anything is created.
    """
    return quote_for(config_from_settings(ui), scope=int(scope or 0), wallet_asset=wallet_asset(wallet), toman=toman)


def display_amount(quote: CryptoQuote, toman_text: str) -> str:
    """What the customer is asked to pay: the crypto amount, with the toman price it stands for."""
    return f"{format_amount(quote.amount_micro)} {quote.asset} (معادل {toman_text})"


def validity_note(quote: CryptoQuote, *, now: datetime | None = None) -> str:
    minutes = max(1, math.ceil((quote.expires_at - (now or datetime.now(timezone.utc))).total_seconds() / 60))
    return f"\n⏳ این مبلغ تا {minutes} دقیقه معتبر است؛ بعد از آن ادمین ممکن است رسید را با نرخ جدید بررسی کند."


def _wallet_values(wallet: Mapping[str, object] | None) -> dict[str, str | None]:
    asset = str((wallet or {}).get("asset") or "").strip()
    network = str((wallet or {}).get("network") or "").strip()
    address = str((wallet or {}).get("address") or "").strip()
    return {
        "crypto_asset": (normalize_asset(asset) or asset[:16]) or None,
        "crypto_network": network[:32] or None,
        "crypto_address": address[:256] or None,
    }


async def record_crypto_payment(
    session: AsyncSession, payment_id: int, *, wallet: Mapping[str, object] | None, quote: CryptoQuote | None
) -> None:
    """Save the wallet the customer was sent to and the quote they were shown, on an undecided payment.

    A payment whose receipt has arrived keeps what the customer saw when they paid: tapping the
    method again later does not move the amount staff check the receipt against.
    """
    values: dict[str, object] = {
        **_wallet_values(wallet),
        "crypto_amount_micro": None,
        "crypto_rate_scaled": None,
        "crypto_quote_expires_at": None,
    }
    if quote is not None:
        values.update(
            crypto_asset=quote.asset,
            crypto_amount_micro=quote.amount_micro,
            crypto_rate_scaled=quote.rate_scaled,
            crypto_quote_expires_at=quote.expires_at,
        )
    await session.execute(
        update(Payment)
        .where(
            Payment.id == int(payment_id),
            Payment.status == PaymentStatus.PENDING.value,
            Payment.receipt_file_id.is_(None),
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


def wallet_line(payment: Payment) -> str | None:
    """«USDT · TRC20 · …a1b2c3»: the wallet a crypto payment was sent to, for staff."""
    address = str(getattr(payment, "crypto_address", None) or "")
    if not address:
        return None
    parts = [getattr(payment, "crypto_asset", None), getattr(payment, "crypto_network", None), f"…{address[-8:]}"]
    return " · ".join(str(part) for part in parts if part)


def quote_lines(payment: Payment, *, now: datetime | None = None) -> tuple[str, str, str] | None:
    """(amount, rate, validity) texts for staff reviewing a converted payment, or None when it has no quote."""
    amount_micro_saved = getattr(payment, "crypto_amount_micro", None)
    asset = getattr(payment, "crypto_asset", None)
    if not amount_micro_saved or not asset:
        return None
    amount = f"{format_amount(amount_micro_saved)} {asset}"
    rate = format_rate(Decimal(getattr(payment, "crypto_rate_scaled", None) or 0) / RATE_SCALE)
    validity = ""
    expires = getattr(payment, "crypto_quote_expires_at", None)
    if expires is not None:
        aware = expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)
        remaining = (aware - (now or datetime.now(timezone.utc))).total_seconds()
        validity = "منقضی شده" if remaining <= 0 else f"{math.ceil(remaining / 60)} دقیقه دیگر"
    return amount, rate, validity
