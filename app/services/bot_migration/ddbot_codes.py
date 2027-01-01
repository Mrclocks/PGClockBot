"""Read the gift codes and the bank cards of ddbot."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from typing import Any

from app.services.bot_migration.ddbot_money import Money, decimal_value
from app.services.bot_migration.mysql_dump import Row
from app.services.bot_migration.source_data import (
    SourceCard,
    SourceCode,
    SourceData,
    clean,
    json_value,
    past_moment,
    telegram_id,
    whole,
)
from app.services.numbers import normalize_digits

_MOST_USES = 1000  # of one person and one code; more would only be a broken counter
_MAX_DEPTH = 6  # of the JSON a card is looked for in
_SEPARATORS = re.compile(r"[\s\-_]+")
_CARD_NUMBER = re.compile(r"\d{16}")
_HOLDER_KEYS = ("holder", "owner", "name")

_Uses = Mapping[str, list[tuple[int, datetime | None]]]


class _Unfit(ValueError):
    """The code has a rule this panel cannot keep; the message is the reason in the report."""


def _uses(rows: list[Row]) -> _Uses:
    uses: defaultdict[str, list[tuple[int, datetime | None]]] = defaultdict(list)
    for row in rows:
        if tid := telegram_id(row.get("user_id")):
            times = min(max(1, whole(row.get("use_count"), 1)), _MOST_USES)
            uses[clean(row.get("gift_code"))].extend([(tid, past_moment(row.get("use_date"), zone=timezone.utc))] * times)
    return uses


def _conditions(raw: object) -> list[str]:
    """Names of the extra rules a code really has; a form saved with every rule empty has none."""
    value = json_value(raw)
    if isinstance(value, dict):
        return [clean(key, limit=40) for key, rule in value.items() if rule not in (None, "", 0, "0", False, [], {})]
    return ["شرط"] if value else []


def _percent(raw: object) -> int:
    value = decimal_value(raw)
    if not 1 <= value <= 100 or value != int(value):
        raise _Unfit("درصدش عدد صحیح بین ۱ تا ۱۰۰ نبود")
    return int(value)


def _code(row: Row, money: Money) -> SourceCode:
    kind = clean(row.get("type")).lower()
    if clean(row.get("group_id")) not in {"", "0"}:
        raise _Unfit("فقط برای یک گروه کاربری بود")
    if rules := _conditions(row.get("conditions")):
        raise _Unfit(f"شرط‌هایی داشت که این پنل نمی‌شناسد: {'، '.join(rules)[:200]}")
    if kind not in {"percentage", "balance_topup"}:
        raise _Unfit("تخفیف مبلغ ثابت بود و این پنل فقط تخفیف درصدی دارد" if kind == "fixed" else "نوعش شناخته نشد")
    is_discount = kind == "percentage"
    return SourceCode(
        code=clean(row.get("gift_code"), limit=64), kind="discount" if is_discount else "wallet",
        percent=_percent(row.get("amount")) if is_discount else 0, amount=0 if is_discount else money.paid(row.get("amount")),
        # 0, the default of a new code there, means no limit.
        max_uses=max(0, whole(row.get("limit"))) or None, max_uses_per_user=max(0, whole(row.get("user_limit"))) or None,
        used_count=max(0, whole(row.get("use_count"))),
    )


def read_codes(rows: Mapping[str, list[Row]], money: Money, data: SourceData) -> None:
    uses = _uses(rows["consumed_gift_code"])
    for row in rows["gift_code"]:
        try:
            code = _code(row, money)
        except _Unfit as exc:
            data.report("code_skipped", clean(row.get("gift_code"), limit=64), str(exc))
            continue
        code.uses = uses.get(code.code, [])
        # The counter and the list of uses are kept apart there; the higher one is the safe one.
        code.used_count = max(code.used_count, len(code.uses))
        data.codes.append(code)


def _accounts(value: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    """Every object of the JSON that could be a bank account."""
    if depth > _MAX_DEPTH:
        return
    if isinstance(value, dict):
        yield value
    children = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    for child in children:
        yield from _accounts(child, depth + 1)


def _card_number(value: object) -> str:
    digits = _SEPARATORS.sub("", normalize_digits(str(value))) if isinstance(value, (str, int)) else ""
    return digits if _CARD_NUMBER.fullmatch(digits) else ""


def _card(account: dict[str, Any]) -> SourceCard | None:
    number = next((found for value in account.values() if (found := _card_number(value))), "")
    holders = [
        text for word in _HOLDER_KEYS for key, value in account.items()
        if word in str(key).lower() and "bank" not in str(key).lower() and isinstance(value, str) and (text := clean(value, limit=128)) and not _card_number(value)
    ]
    return SourceCard(number=number, holder=holders[0] if holders else "") if number else None


def read_cards(groups: list[Row], data: SourceData) -> None:
    """The cards every user group shows, each once."""
    cards: dict[str, SourceCard] = {}
    for group in groups:
        accounts = json_value(group.get("bank_accounts"))
        found = [card for account in _accounts(accounts) if (card := _card(account)) is not None]
        for card in found:
            cards.setdefault(card.number, card)
        if accounts and not found:
            data.report("cards_skipped", clean(group.get("name"), limit=64) or "-", "حساب بانکی این گروه شمارهٔ کارت خوانا نداشت؛ دستی وارد کنید")
    data.cards = list(cards.values())
