"""The money of ddbot in whole Toman.

ddbot keeps amounts as decimals in a currency its tables do not name. Its payments tell: each has the money that
was paid, with its currency, beside the credit it gave in the bot's own currency.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.services.bot_migration.mysql_dump import DumpError, Row
from app.services.bot_migration.source_data import MAX_MONEY, SourceData, clean

OTHER_CURRENCY = "پول این ربات تومان یا ریال نبود؛ فقط ربات تومانی یا ریالی منتقل می‌شود."
_ZERO = Decimal(0)
_MOST = Decimal(10) ** 15  # above every amount the old columns can hold; only a broken file goes further
_RIALS_IN_TOMAN = 10
_ENOUGH_VOTES = 0.8
_FOREIGN_RATE = 1000  # Tomans paid for one unit of credit; no fee or discount explains that much
# Toman paid per unit of credit -> that unit in Rials. Wide, because fees and discounts move the rate a little.
_TOMAN_RATE = (Decimal("0.4"), Decimal("2.5"))
_RIAL_RATE = (Decimal("0.04"), Decimal("0.25"))
# Money of the payment -> how many of it make one Toman.
_LOCAL = {"irt": 1, "irr": _RIALS_IN_TOMAN}
_DOLLARS = ("usd", "usdt", "usdc")  # also at the end of a currency named with its network


def decimal_value(raw: object) -> Decimal:
    """A finite amount; 0 for a text that is none."""
    try:
        value = Decimal(clean(raw) or "0")
    except InvalidOperation:
        return _ZERO
    return max(-_MOST, min(value, _MOST)) if value.is_finite() else _ZERO


def _whole(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


@dataclass(frozen=True, slots=True)
class Money:
    """Turns the old bot's amounts into Toman; ``units_in_toman`` is 10 for a bot that counted in Rials."""

    units_in_toman: int = 1

    def signed(self, *parts: object) -> int:
        """The sum of the amounts, rounded once."""
        return _whole(sum(map(decimal_value, parts), _ZERO) / self.units_in_toman)

    def paid(self, *parts: object) -> int:
        """A past price: kept inside the money column, never negative."""
        return max(0, min(self.signed(*parts), MAX_MONEY))

    def of_payment(self, row: Row) -> int:
        """What a payment was worth: the money itself when it was Toman or Rial, else the credit it gave."""
        per_toman = _LOCAL.get(clean(row.get("currency")).lower())
        if per_toman and (amount := decimal_value(row.get("amount"))) > 0:
            return Money(per_toman).paid(amount)
        return self.paid(row.get("credit_amount"))


def _vote(row: Row) -> str | None:
    """What one payment says about the bot's currency; None when it says nothing."""
    currency = clean(row.get("currency")).lower()
    amount, credit = decimal_value(row.get("amount")), decimal_value(row.get("credit_amount"))
    if amount <= 0 or credit <= 0 or clean(row.get("payment_status")).lower() != "paid":
        return None
    if currency.endswith(_DOLLARS):
        # Credit near the dollars paid is counted in dollars; a much larger one may be Toman or Rial.
        return "foreign" if _TOMAN_RATE[0] <= credit / amount <= _TOMAN_RATE[1] else None
    if currency not in _LOCAL:
        return None
    rate = amount / _LOCAL[currency] / credit
    if _TOMAN_RATE[0] <= rate <= _TOMAN_RATE[1]:
        return "toman"
    if _RIAL_RATE[0] <= rate <= _RIAL_RATE[1]:
        return "rial"
    return "foreign" if rate >= _FOREIGN_RATE else "unclear"


def find_money(payments: Iterable[Row], data: SourceData) -> Money:
    """The bot's currency as its payments show it; ``DumpError`` when it clearly was neither Toman nor Rial."""
    votes = Counter(vote for row in payments if (vote := _vote(row)) is not None)
    winner, count = votes.most_common(1)[0] if votes else ("unclear", 0)
    if count < _ENOUGH_VOTES * votes.total():
        winner = "unclear"
    if winner == "foreign":
        raise DumpError(OTHER_CURRENCY)
    if winner == "rial":
        data.report("money_unit", "ریال", "مبلغ‌های ربات قبلی ریال بود و به تومان تبدیل شد؛ موجودی چند نفر را مقایسه کنید")
        return Money(_RIALS_IN_TOMAN)
    if winner == "unclear":
        data.report("money_unit", "تومان", "واحد پول از پرداخت‌ها معلوم نشد و تومان حساب شد؛ اگر ریال بود، منتقل نکنید")
    return Money()
