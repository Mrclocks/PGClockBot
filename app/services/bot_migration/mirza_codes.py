"""Read the gift and discount codes of Mirza and Faoxima.

Both bots keep the same two tables, with one difference that matters: a limit of 0 means «nobody» in Mirza and
«no limit» in Faoxima.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime

from app.services.bot_migration.mysql_dump import Row
from app.services.bot_migration.source_data import (
    SourceCode,
    SourceData,
    clean,
    comma_list,
    moment,
    number,
    paid_amount,
    past_moment,
    pick,
    telegram_id,
    whole,
)

FAOXIMA = "faoxima"
_ALL = frozenset({"all", "/all"})
_CUSTOMERS = frozenset({"f", "all", "allusers"})
# What the old bots call the kinds of purchase -> gift_codes.PURCHASE_TYPES
_PURCHASE_TYPES = {"buy": "new", "extend": "renew", "volume": "volume", "time": "duration"}
_MIRZA_DISCOUNTS = frozenset({"new", "renew"})  # «all» covers only these two there
_OFF = "در ربات قبلی خاموش بود"


class _Unfit(ValueError):
    """The code has a rule this panel cannot keep; the message is the reason in the report."""


def _limit(row: Row, column: str, *, zero_is_unlimited: bool) -> int | None:
    """None = no limit. A column the release does not have sets no limit either."""
    if row.get(column) is None:
        return None
    value = whole(row.get(column))
    if value > 0:
        return value
    if zero_is_unlimited:
        return None
    raise _Unfit("سقف استفاده‌اش صفر بود و کسی نمی‌توانست استفاده کند")


def _check_owner(row: Row) -> None:
    if owner := clean(row.get("target_user")):
        raise _Unfit(f"مخصوص کاربر {owner[:20]} بود و کد شخصی در این پنل وجود ندارد")


def _gift(row: Row, *, zero_is_unlimited: bool) -> SourceCode:
    _check_owner(row)
    return SourceCode(
        code=clean(row.get("code"), limit=64), kind="wallet", amount=paid_amount(row.get("price")),
        max_uses=_limit(row, "limituse", zero_is_unlimited=zero_is_unlimited),
        used_count=max(0, whole(row.get("limitused"))), expires_at=moment(row.get("expire_at")),
    )


def _percent(row: Row) -> int:
    kind = clean(row.get("value_type")).lower()
    if kind == "free":
        return 100
    value = number(row.get("price"))
    if kind == "amount":
        raise _Unfit("تخفیف مبلغ ثابت بود و این پنل فقط تخفیف درصدی دارد")
    if value is None or not value.is_integer() or not 1 <= value <= 100:
        raise _Unfit("درصدش عدد صحیح بین ۱ تا ۱۰۰ نبود")
    return int(value)


def _purchase_types(row: Row, *, is_faoxima: bool) -> frozenset[str]:
    sections = {part.lower() for part in comma_list(pick(row, "section", "type"))}
    if not sections or "all" in sections:
        return frozenset() if is_faoxima else _MIRZA_DISCOUNTS
    if not (types := frozenset(_PURCHASE_TYPES[part] for part in sections if part in _PURCHASE_TYPES)):
        raise _Unfit("برای شارژ کیف پول یا بخشی بود که این پنل تخفیفش را ندارد")
    return types


def _only(raw: object) -> frozenset[str] | None:
    """The values a code is limited to; None = no limit."""
    values = frozenset(comma_list(raw))
    return None if not values or values & _ALL else values


def _targets(row: Row) -> dict[str, frozenset[str] | None]:
    mode = clean(row.get("targeting_mode")).lower()
    if mode == "category":
        return {"categories": _only(row.get("code_category"))}
    if mode == "panel":
        return {"panel_codes": _only(row.get("code_panel"))}
    return {"plan_codes": _only(row.get("code_product")), "panel_codes": _only(row.get("code_panel"))}


def _discount(row: Row, *, is_faoxima: bool) -> SourceCode:
    _check_owner(row)
    groups = {part.lower() for part in comma_list(row.get("agent"))}
    if groups and not groups & _CUSTOMERS:
        raise _Unfit("فقط برای نماینده‌ها بود")
    return SourceCode(
        code=clean(row.get("codeDiscount"), limit=64), kind="discount", percent=_percent(row),
        max_uses=_limit(row, "limitDiscount", zero_is_unlimited=is_faoxima),
        max_uses_per_user=_limit(row, "useuser", zero_is_unlimited=is_faoxima),
        used_count=max(0, whole(row.get("usedDiscount"))), expires_at=moment(row.get("time")),
        first_purchase_only=clean(row.get("usefirst")) == "1",
        purchase_types=_purchase_types(row, is_faoxima=is_faoxima), **_targets(row),
    )


def _uses(rows: list[Row]) -> Mapping[tuple[str, str], list[tuple[int, datetime | None]]]:
    """(kind or "", code) -> who used it; a use that was given back does not count."""
    uses: defaultdict[tuple[str, str], list[tuple[int, datetime | None]]] = defaultdict(list)
    for row in rows:
        tid = telegram_id(row.get("id_user"))
        if tid is not None and clean(row.get("released")) in {"", "0"}:
            key = (clean(row.get("kind")).lower(), clean(row.get("code"), limit=64).lower())
            uses[key].append((tid, past_moment(row.get("consumed_at"))))
    return uses


def read_codes(rows: Mapping[str, list[Row]], data: SourceData) -> None:
    is_faoxima = data.kind == FAOXIMA
    uses = _uses(rows["giftcodeconsumed"])
    for table, column, kind in (("discount", "code", "gift"), ("discountsell", "codeDiscount", "sell")):
        for row in rows[table]:
            name = clean(row.get(column), limit=64)
            if clean(row.get("status")).lower() not in {"", "active"}:
                data.report("code_skipped", name, _OFF)
                continue
            try:
                code = (
                    _gift(row, zero_is_unlimited=is_faoxima) if kind == "gift" else _discount(row, is_faoxima=is_faoxima)
                )
            except _Unfit as exc:
                data.report("code_skipped", name, str(exc))
                continue
            code.uses = [*uses.get((kind, name.lower()), ()), *uses.get(("", name.lower()), ())]
            data.codes.append(code)
