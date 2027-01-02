"""Read the tables of ddbot.

ddbot may sell on many kinds of panel; like for every source bot, the plan of the move keeps only what is on this
PasarGuard panel and lists the rest. Keys and passwords of its panels and gateways are never read from the file.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from app.services.bot_migration.ddbot_codes import read_cards, read_codes
from app.services.bot_migration.ddbot_ledger import read_ledger, text_of, utc
from app.services.bot_migration.ddbot_money import Money, find_money
from app.services.bot_migration.ddbot_plans import read_panels, read_plans
from app.services.bot_migration.ddbot_resellers import read_resellers
from app.services.bot_migration.mysql_dump import Row, Tables
from app.services.bot_migration.source_data import (
    SourceData,
    SourceService,
    SourceUser,
    clean,
    json_value,
    number,
    telegram_id,
    whole,
)
from app.services.numbers import to_fa_digits

DDBOT = "ddbot"

COLUMNS: dict[str, set[str]] = {
    "user": {
        "id", "test_acc_count", "test_acc_limit", "blocking_reason", "phone_number", "balance", "user_status", "reference_id",
        "discount", "given_name", "created_at", "group_id", "commission_rewards",
    },
    "user_group": {"id", "name", "is_default", "panels", "product_categories", "discount", "discount_on_custom", "panel_discounts", "bank_accounts"},
    "user_group_product": {"user_group_id", "product_id", "price"},
    "panel": {"id", "type", "server_name", "server_url", "panel_visible", "panel_enabled", "subscription_url_override"},
    "service": {"id", "panel_id", "service_config"},
    "product": {
        "id", "enabled", "product_name", "product_price", "product_expiry_price", "product_traffic", "product_expiry",
        "product_expiry_unit", "server_id", "service_id", "sort_order", "product_category_id", "limit_ip", "data_limit_reset_strategy",
        "custom_traffic_min", "custom_traffic_max", "custom_expiry_min", "custom_expiry_max",
    },
    "product_category": {"id", "name", "sort_order", "type", "parent_id"},
    "subscription": {"id", "user_id", "username", "server_id", "insert_date", "bulk_code", "delete_requested", "is_test"},
    "invoice": {
        "id", "user_id", "username", "product_name", "product_price", "product_traffic", "product_expiry", "product_expiry_unit",
        "creation_date", "confirmation_time", "buy_quantity", "subscription_id", "product_id", "discount", "payable_amount",
        "type", "status", "total_amount", "balance_amount",
    },
    "payment": {
        "id", "user_id", "payment_time", "amount", "payment_status", "invoice_id", "gw_type", "currency", "credit_amount", "created_at",
    },
    "payment_ai_analysis": {"payment_id"},
    "reserve": {"username", "product_id", "invoice_id"},
    "panel_queue": {"user_id", "type"},
    "gift_code": {"amount", "gift_code", "type", "limit", "user_limit", "use_count", "group_id", "conditions"},
    "consumed_gift_code": {"user_id", "gift_code", "use_date", "use_count"},
    "reseller_bot": {
        "id", "owner_id", "bot_token", "bot_username", "credit", "balance", "discount", "subscription_fee", "suspension_reason",
    },
    "reseller_invoice": {"reseller_id", "paid", "amount"},
    "reseller_panel_subscription": {
        "user_id", "server_id", "username", "billing_mode", "traffic_limit", "traffic_limit_override", "expires_at", "status",
        "unbilled_amount", "suspension_reason",
    },
    # Counted for the report only; these are set up here by hand.
    "reseller_product": set(),
    "custom_product": set(),
    "custom_product_stock": {"is_used"},
    "custom_gateway": set(),
    "custom_referral": set(),
    "channels": set(),
    "help": set(),
}

_BY_HAND = {
    "help": "آموزش", "channels": "کانال عضویت اجباری", "custom_gateway": "درگاه دستی", "custom_product": "محصول دستی یا انباری",
    "custom_referral": "لینک دعوت کمپینی",
}
_ACTIVE = frozenset({"", "active", "enabled", "1"})
_BLOCKED = frozenset({"block", "blocked", "ban", "banned", "inactive", "disabled", "0"})


def is_ddbot(tables: Tables) -> bool:
    return {"user", "user_group", "subscription", "invoice", "panel"} <= tables.keys()


def _is_blocked(row: Row, data: SourceData) -> bool:
    """Blocked, or in a state not known here while a reason for blocking is written."""
    status = text_of(row, "user_status")
    if status in _ACTIVE | _BLOCKED:
        return status in _BLOCKED
    is_blocked = bool(clean(row.get("blocking_reason")))
    result = "مسدود" if is_blocked else "آزاد"
    data.leave_out("unknown_status", f"کاربر با وضعیت ناشناختهٔ «{status[:40]}» {result} منتقل شد؛ بررسی کنید")
    return is_blocked


def _used_trial(row: Row) -> bool:
    """A test taken, or a person the old bot gave none (a limit of 0; -1 is the limit of the whole shop)."""
    return whole(row.get("test_acc_count")) > 0 or number(row.get("test_acc_limit")) == 0


def _users(rows: list[Row], money: Money, data: SourceData) -> None:
    for row in rows:
        tid = telegram_id(row.get("id"))
        if tid is None:
            data.report("bad_user", clean(row.get("id"), limit=64) or "-", "آیدی عددی تلگرام معتبر نیست")
            continue
        data.users[tid] = SourceUser(
            telegram_id=tid, full_name=clean(row.get("given_name")) or None, phone=clean(row.get("phone_number"), limit=32) or None,
            balance=money.signed(row.get("balance")), is_blocked=_is_blocked(row, data),
            block_reason=clean(row.get("blocking_reason"), limit=500) or None, referrer_id=telegram_id(row.get("reference_id")),
            joined_at=utc(row.get("created_at")), trial_used=_used_trial(row),
        )


def _services(rows: list[Row], data: SourceData) -> None:
    for row in rows:
        owner, username = telegram_id(row.get("user_id")), clean(row.get("username"), limit=128)
        ref = clean(row.get("id"), limit=32)
        if owner is None or not username:
            data.report("bad_service", username or ref or "-", "صاحب یا نام سرویس در ربات قبلی ثبت نشده بود")
            continue
        is_trial = clean(row.get("is_test")) == "1"
        data.services.append(SourceService(
            ref=ref, owner_id=owner, username=username, panel_code=clean(row.get("server_id")), created_at=utc(row.get("insert_date")),
            is_trial=is_trial,
        ))
        if is_trial and owner in data.users:
            data.users[owner].trial_used = True
        if clean(row.get("delete_requested")):
            data.report("open_request", username, f"کاربر {owner} حذف این سرویس را خواسته بود و هنوز انجام نشده بود")


def _has_discount(raw: object) -> bool:
    """Whether the JSON of discounts per panel gives any."""
    value = json_value(raw)
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return any(item not in (None, "", 0, "0", False, [], {}) for item in items)


def _discounts(users: list[Row], groups: list[Row], group_prices: list[Row], data: SourceData) -> None:
    """Prices below the list, which the customer loses unless the owner sets them again."""
    for row in users:
        if percent := whole(row.get("discount")):
            data.report("customer_discount", clean(row.get("id"), limit=32), f"تخفیف شخصی {to_fa_digits(percent)}٪ داشت")
    members = Counter(clean(row.get("group_id")) for row in users)
    priced = Counter(clean(row.get("user_group_id")) for row in group_prices)
    for group in groups:
        code = clean(group.get("id"))
        parts = [f"{to_fa_digits(percent)}٪ {title}" for title, column in (("تخفیف", "discount"), ("تخفیف حجم دلخواه", "discount_on_custom"))
                 if (percent := whole(group.get(column)))]
        if _has_discount(group.get("panel_discounts")):
            parts.append("تخفیف جدا برای بعضی پنل‌ها")
        # The prices of the ordinary group are the prices of the plans here.
        if priced[code] and clean(group.get("is_default")) != "1":
            parts.append(f"قیمت ویژه برای {to_fa_digits(priced[code])} محصول")
        if parts and members[code]:
            data.report("customer_discount", clean(group.get("name"), limit=64) or code, f"گروه با {to_fa_digits(members[code])} کاربر: {'، '.join(parts)}")


def _counted(rows: defaultdict[str, list[Row]], data: SourceData) -> None:
    for table, title in _BY_HAND.items():
        data.report_many("made_by_hand", len(rows[table]), f"{title}؛ در این پنل دوباره بسازید")
    unsold = sum(1 for row in rows["custom_product_stock"] if clean(row.get("is_used")) != "1")
    data.report_many("made_by_hand", unsold, "موجودی فروخته‌نشدهٔ انبار؛ از ربات قبلی بردارید")
    rewards = sum(1 for row in rows["user"] if json_value(row.get("commission_rewards")))
    data.report_many("referral_income", rewards, "پاداش معرفی در حسابش ثبت بود؛ در ربات قبلی ببینید چیزی مانده که نگرفته باشد")


def read_ddbot(tables: Tables) -> SourceData:
    rows: defaultdict[str, list[Row]] = defaultdict(list, tables)
    data = SourceData(kind=DDBOT)
    money = find_money(rows["payment"], data)
    _users(rows["user"], money, data)
    read_panels(rows, data)
    _services(rows["subscription"], data)
    read_plans(rows, money, data)
    read_ledger(rows, money, data)
    read_resellers(rows, money, data)
    read_codes(rows, money, data)
    read_cards(rows["user_group"], data)
    _discounts(rows["user"], rows["user_group"], rows["user_group_product"], data)
    _counted(rows, data)
    data.report_left_out()
    return data
