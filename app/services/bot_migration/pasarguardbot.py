"""Read the tables of PasarguardBot."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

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
    "panels": {"code", "name", "base_url", "panel_type", "subscription_settings"},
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
    "cryptopayments": {"order_id", "user_id", "amount_irt", "status", "createtime", "paytime"},
    "stars_transactions": {"id", "user_id", "amount", "status", "created_at", "paid_at"},
    "tonpays_invoices": {"id", "user_id", "amount", "status", "created_at", "paid_at"},
    "ir_gateway_payments": {"id", "user_id", "amount", "status", "sandbox", "created_at", "paid_at"},
    "auto_cart": {"code", "id", "first_amount", "status"},
    "referral_rewards": {"referrer_id", "reward_amount", "status"},
    "pending_configs": {"telegram_id", "username", "approved"},
    # Counted for the report only; these are set up here by hand.
    "help_buttons": set(),
    "channels": set(),
}

_TRUE = frozenset({"1", "true"})
_PAID = frozenset({"approved", "completed", "success", "paid"})
_FAILED = frozenset({"rejected", "failed", "expired", "canceled", "cancelled"})
# The customer had paid or sent a receipt, and nobody had decided yet.
_IN_REVIEW = frozenset({"needs_fix", "processing", "need_action"})
# Referral income kept apart from the wallet until the customer withdraws it.
_UNPAID_REWARDS = frozenset({"available", "requested"})


@dataclass(frozen=True, slots=True)
class _PaymentTable:
    """One way of paying has one table; ``is_receipt`` = an open row means somebody waits for an answer."""

    name: str
    prefix: str
    key: str = "id"
    amount: str = "amount"
    created: str = "created_at"
    paid: str = "paid_at"
    is_receipt: bool = False


# A payment by card message (``auto_cart``) that went through also has its row in ``transactions``.
_PAYMENT_TABLES = (
    _PaymentTable("transactions", "", paid="completed_at", is_receipt=True),
    _PaymentTable("cryptopayments", "crypto-", key="order_id", amount="amount_irt", created="createtime", paid="paytime"),
    _PaymentTable("stars_transactions", "stars-"),
    _PaymentTable("tonpays_invoices", "tonpays-"),
    _PaymentTable("ir_gateway_payments", "gateway-"),
)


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


def _payment(row: Row, table: _PaymentTable, data: SourceData) -> None:
    status = clean(row.get("status")).lower()
    if status in _FAILED:
        data.leave_out("failed_payments", "پرداخت ناموفق، ردشده یا نیمه‌کاره بود")
        return
    if clean(row.get("sandbox")).lower() in _TRUE:
        data.leave_out("test_payments", "پرداخت آزمایشی درگاه بود، نه پول واقعی")
        return
    owner, amount = telegram_id(row.get("user_id")), paid_amount(row.get(table.amount))
    if owner is None or amount <= 0:
        data.leave_out("orphan_history", "پرداخت بدون کاربر یا مبلغ معتبر")
        return
    ref = f"{table.prefix}{clean(row.get(table.key), limit=64)}"
    if status in _PAID:
        data.topups.append(SourceTopup(
            ref=ref, owner_id=owner, amount=amount,
            at=past_moment(row.get(table.paid)) or past_moment(row.get(table.created)),
        ))
    elif status in _IN_REVIEW or (status == "pending" and table.is_receipt):
        data.report("pending_payment", owner, f"پرداخت {ref} به مبلغ {toman(amount)} هنوز تأیید نشده بود")
    elif status == "pending":
        data.leave_out("open_invoices", "فاکتور پرداخت آنلاین باز مانده بود و پولش نرسیده بود")
    else:
        data.report("unknown_status", owner, f"پرداخت {ref} به مبلغ {toman(amount)} وضعیت ناشناخته داشت: «{status[:40]}»")


def _payments(rows: defaultdict[str, list[Row]], data: SourceData) -> None:
    for table in _PAYMENT_TABLES:
        for row in rows[table.name]:
            _payment(row, table, data)
    for row in rows["auto_cart"]:
        if clean(row.get("status")).lower() not in _TRUE:
            data.leave_out("open_invoices", "کارت‌به‌کارت خودکار باز مانده بود و پیامک واریزش نرسیده بود")


def _open_requests(rows: defaultdict[str, list[Row]], data: SourceData) -> None:
    """Money and accounts the old bot still owed somebody."""
    rewards: Counter[int] = Counter()
    for row in rows["referral_rewards"]:
        owner = telegram_id(row.get("referrer_id"))
        if owner is not None and clean(row.get("status")).lower() in _UNPAID_REWARDS:
            rewards[owner] += paid_amount(row.get("reward_amount"))
    for owner, amount in rewards.items():
        if amount > 0:
            data.report("referral_income", owner, f"{toman(amount)} درآمد زیرمجموعه جدا از کیف پول داشت و منتقل نشد")
    for row in rows["pending_configs"]:
        if clean(row.get("approved")).lower() not in _TRUE:
            data.report("open_request", clean(row.get("username"), limit=128),
                        f"کانفیگ پیداشده برای کاربر {clean(row.get('telegram_id'), limit=32)} هنوز تأیید نشده بود")
    for grant in rows["bot_reseller_grants"]:
        if clean(grant.get("status")).lower() == "pending":
            data.leave_out("open_request", "درخواست فروش حجمی بی‌جواب مانده بود")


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
            data.report("bad_user", clean(row.get("telegram_id"), limit=64) or "-", "آیدی عددی این نماینده معتبر نیست")
            continue
        rep = SourceRepresentative(telegram_id=tid, label="فروشندهٔ حجمی", gb_price=prices.get(clean(row.get("id")), 0))
        data.representatives[tid] = by_row_id[clean(row.get("id"))] = rep
    for row in rows["bot_reseller_users"]:
        rep, panel_user = by_row_id.get(clean(row.get("reseller_id"))), whole(row.get("panel_user_id"))
        if whole(row.get("deleted_at")):
            continue
        if rep is None or panel_user <= 0:
            data.leave_out("orphan_history", "کاربر پنلِ نماینده‌ای که در ربات قبلی پیدا نشد")
        else:
            rep.panel_users.append((clean(row.get("panel_code")), panel_user))
    for row in rows["reseller_accounts"]:
        tid, admin = telegram_id(row.get("telegram_id")), clean(row.get("username"), limit=128)
        if tid is None or not admin:
            data.report("bad_user", admin or "-", "آیدی یا ادمین این نماینده ثبت نشده بود")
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
            # Releases before the column existed worked with PasarGuard only.
            kind=clean(row.get("panel_type")).lower() or "pasarguard",
            group_ids=group_ids(json_object(row.get("subscription_settings")).get("default_group_ids")),
        )
        for row in rows["panels"]
    ]
    _users(rows["user"], data)
    _services(rows["services"], data)
    _plans(rows["plans"], data)
    _payments(rows, data)
    _open_requests(rows, data)
    _representatives(rows, data)
    _codes(rows["discount_codes"], data)
    data.cards = [
        SourceCard(number=clean(row.get("number")), holder=clean(row.get("name"), limit=128)) for row in rows["manual_cards"]
    ]
    data.report_many("made_by_hand", len(rows["help_buttons"]), "آموزش؛ در این پنل دوباره بسازید")
    data.report_many("made_by_hand", len(rows["channels"]), "کانال عضویت اجباری؛ در این پنل دوباره تنظیم کنید")
    data.report_left_out()
    return data
