"""Read the tables of PasarguardBot."""

from __future__ import annotations

from collections import defaultdict

from app.services.bot_migration.mysql_dump import Row, Tables
from app.services.bot_migration.source_data import (
    SourceCard,
    SourceCode,
    SourceData,
    SourcePanel,
    SourcePlan,
    SourceRepresentative,
    SourceService,
    SourceTopup,
    SourceUser,
    clean,
    group_ids,
    json_object,
    moment,
    number,
    paid_amount,
    past_moment,
    telegram_id,
    toman,
    whole,
)
from app.services.numbers import to_fa_digits

PASARGUARDBOT = "pasarguardbot"

COLUMNS: dict[str, set[str]] = {
    "user": {"id", "status", "time_s", "ref", "number", "amount", "tested"},
    "services": {"code", "username", "in_panel", "panel_userid", "id", "createtime", "is_test"},
    "panels": {"code", "name", "base_url", "subscription_settings"},
    "plans": {
        "id", "price", "storage", "duration", "panel_code", "ip_limit", "display_button_text", "data_limit_reset_strategy",
    },
    "transactions": {"id", "user_id", "amount", "method", "status", "created_at", "completed_at"},
    "discount_codes": {"code", "discount_percentage", "expiration_date", "usage_limit", "times_used", "user_id"},
    "manual_cards": {"number", "name"},
    "bot_resellers": {"id", "telegram_id", "status"},
    "bot_reseller_services": {"id", "price_per_gb"},
    "bot_reseller_grants": {"reseller_id", "service_id", "status", "price_per_gb"},
    "bot_reseller_users": {"reseller_id", "panel_code", "panel_user_id", "deleted_at"},
    "reseller_accounts": {"telegram_id", "panel_code", "username", "status"},
}

_TRUE = frozenset({"1", "true"})
_PAID = frozenset({"approved", "completed", "success", "paid"})


def is_pasarguardbot(tables: Tables) -> bool:
    return {"user", "services", "panels", "plans"} <= tables.keys()


def _users(rows: list[Row], data: SourceData) -> None:
    for row in rows:
        tid = telegram_id(row.get("id"))
        if tid is None:
            data.report("bad_user", clean(row.get("id"), limit=64) or "-", "آیدی عددی تلگرام معتبر نیست")
            continue
        data.users[tid] = SourceUser(
            telegram_id=tid, phone=clean(row.get("number"), limit=32) or None, balance=whole(row.get("amount")),
            is_blocked=clean(row.get("status")).lower() == "ban", referrer_id=telegram_id(row.get("ref")),
            joined_at=past_moment(row.get("time_s")), trial_used=clean(row.get("tested")).lower() in _TRUE,
        )


def _services(rows: list[Row], data: SourceData) -> None:
    for row in rows:
        owner, username = telegram_id(row.get("id")), clean(row.get("username"), limit=128)
        if owner is None or not username:
            data.report("bad_service", username or clean(row.get("code")), "صاحب یا نام سرویس در ربات قبلی ثبت نشده بود")
            continue
        is_trial = clean(row.get("is_test")).lower() in _TRUE
        data.services.append(SourceService(
            ref=clean(row.get("code"), limit=64), owner_id=owner, username=username,
            panel_code=clean(row.get("in_panel")), panel_user_id=whole(row.get("panel_userid")) or None,
            created_at=past_moment(row.get("createtime")), is_trial=is_trial,
        ))
        if is_trial and owner in data.users:
            data.users[owner].trial_used = True


def _plan_name(row: Row, gigabytes: float | None, days: int) -> str:
    label = clean(row.get("display_button_text"), limit=128)
    if label:
        return label
    volume = f"{to_fa_digits(f'{gigabytes:g}')} گیگ" if gigabytes else "نامحدود"
    return f"{volume} {to_fa_digits(days)} روزه" if days else volume


def _plans(rows: list[Row], data: SourceData) -> None:
    for row in rows:
        gigabytes, days = number(row.get("storage")) or None, max(0, whole(row.get("duration")))
        data.plans.append(SourcePlan(
            code=clean(row.get("id"), limit=64), name=_plan_name(row, gigabytes, days),
            price=paid_amount(row.get("price")), duration_days=days, data_limit_gb=gigabytes,
            panel_code=clean(row.get("panel_code")) or None, device_limit=max(0, whole(row.get("ip_limit"))),
            resets_volume=clean(row.get("data_limit_reset_strategy")).lower() not in {"", "no_reset"},
        ))


def _payments(rows: list[Row], data: SourceData) -> None:
    for row in rows:
        owner, amount = telegram_id(row.get("user_id")), paid_amount(row.get("amount"))
        if owner is None or amount <= 0:
            continue
        status, ref = clean(row.get("status")).lower(), clean(row.get("id"), limit=64)
        if status in _PAID:
            data.topups.append(SourceTopup(
                ref=ref, owner_id=owner, amount=amount,
                at=past_moment(row.get("completed_at")) or past_moment(row.get("created_at")),
            ))
        elif status == "pending" and clean(row.get("method")).lower() == "manual":
            data.report("pending_payment", owner, f"پرداخت {ref} به مبلغ {toman(amount)} هنوز تأیید نشده بود")


def _gb_prices(rows: defaultdict[str, list[Row]]) -> dict[str, int]:
    """Reseller row id -> the highest price per GB agreed with them."""
    base = {clean(row.get("id")): paid_amount(row.get("price_per_gb")) for row in rows["bot_reseller_services"]}
    prices: dict[str, int] = {}
    for grant in rows["bot_reseller_grants"]:
        if clean(grant.get("status")).lower() != "approved":
            continue
        price = paid_amount(grant.get("price_per_gb")) or base.get(clean(grant.get("service_id")), 0)
        reseller = clean(grant.get("reseller_id"))
        prices[reseller] = max(price, prices.get(reseller, 0))
    return prices


def _representatives(rows: defaultdict[str, list[Row]], data: SourceData) -> None:
    prices, by_row_id = _gb_prices(rows), {}
    for row in rows["bot_resellers"]:
        tid = telegram_id(row.get("telegram_id"))
        if tid is None:
            continue
        rep = SourceRepresentative(telegram_id=tid, label="فروشندهٔ حجمی", gb_price=prices.get(clean(row.get("id")), 0))
        data.representatives[tid] = by_row_id[clean(row.get("id"))] = rep
    for row in rows["bot_reseller_users"]:
        rep, panel_user = by_row_id.get(clean(row.get("reseller_id"))), whole(row.get("panel_user_id"))
        if rep is not None and panel_user > 0 and not whole(row.get("deleted_at")):
            rep.panel_users.append((clean(row.get("panel_code")), panel_user))
    for row in rows["reseller_accounts"]:
        tid, admin = telegram_id(row.get("telegram_id")), clean(row.get("username"), limit=128)
        if tid is None or not admin:
            continue
        rep = data.representatives.setdefault(tid, SourceRepresentative(telegram_id=tid, label="نماینده با ادمین پنل"))
        rep.panel_admins.append(admin)


def _codes(rows: list[Row], data: SourceData) -> None:
    for row in rows:
        code = clean(row.get("code"), limit=64)
        if telegram_id(row.get("user_id")):
            data.report("personal_code", code, "کد تخفیف مخصوص یک نفر بود و منتقل نشد")
            continue
        data.codes.append(SourceCode(
            code=code, kind="discount", percent=paid_amount(row.get("discount_percentage")),
            max_uses=whole(row.get("usage_limit")) or None, used_count=max(0, whole(row.get("times_used"))),
            expires_at=moment(row.get("expiration_date")),
        ))


def read_pasarguardbot(tables: Tables) -> SourceData:
    rows: defaultdict[str, list[Row]] = defaultdict(list, tables)
    data = SourceData(kind=PASARGUARDBOT)
    data.panels = [
        SourcePanel(
            code=clean(row.get("code")), name=clean(row.get("name")), url=clean(row.get("base_url"), limit=500),
            kind="pasarguard",
            group_ids=group_ids(json_object(row.get("subscription_settings")).get("default_group_ids")),
        )
        for row in rows["panels"]
    ]
    _users(rows["user"], data)
    _services(rows["services"], data)
    _plans(rows["plans"], data)
    _payments(rows["transactions"], data)
    _representatives(rows, data)
    _codes(rows["discount_codes"], data)
    data.cards = [
        SourceCard(number=clean(row.get("number")), holder=clean(row.get("name"), limit=128)) for row in rows["manual_cards"]
    ]
    return data
