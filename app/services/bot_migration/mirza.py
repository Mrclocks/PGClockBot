"""Read the tables of the Mirza bot and of Faoxima, which keeps the same tables under partly older names."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timezone

from app.services.bot_migration.mirza_codes import FAOXIMA, read_codes
from app.services.bot_migration.mysql_dump import Row, Tables
from app.services.bot_migration.payment_methods import payment_method
from app.services.bot_migration.source_data import (
    BOT_TOKEN,
    SourceCard,
    SourceData,
    SourceOrder,
    SourcePanel,
    SourcePlan,
    SourceRepresentative,
    SourceService,
    SourceTopup,
    SourceUser,
    clean,
    comma_list,
    group_ids,
    json_object,
    json_value,
    moment,
    number,
    paid_amount,
    past_moment,
    pick,
    telegram_id,
    toman,
    whole,
)
from app.services.old_service_links import old_link_token

MIRZA = "mirza"

COLUMNS: dict[str, set[str]] = {
    "user": {
        "id", "username", "number", "Balance", "User_Status", "description_blocking", "agent", "affiliates",
        "register", "maxbuyagent", "bottype", "limit_usertest", "expire",
    },
    "invoice": {
        "id_invoice", "id_user", "username", "Service_location", "source_panel_code", "time_sell", "name_product",
        "price_product", "bottype", "Status", "Volume", "Volume_unit", "Service_time",
    },
    "service_other": {"id", "id_user", "username", "type", "time", "price", "status"},
    "payment_report": {"id", "id_user", "id_order", "time", "price", "Payment_Method", "payment_Status", "bottype"},
    "product": {
        "code_product", "name_product", "price_product", "Volume_constraint", "Location", "Service_time", "agent",
        "data_limit_reset", "inbounds", "category", "status_product", "limit_ip", "ip_limit", "hwid_limit",
        "one_buy_status", "hide_panel",
    },
    "marzban_panel": {"code_panel", "name_panel", "url_panel", "type", "version_panel", "inbounds", "subvip"},
    "botsaz": {"id_user", "bot_token", "username", "setting"},
    "discount": {"code", "price", "limituse", "limitused", "target_user", "expire_at", "status"},
    "discountsell": {
        "codeDiscount", "price", "limitDiscount", "usedDiscount", "usefirst", "time", "useuser", "type", "agent",
        "code_product", "code_panel", "section", "value_type", "target_user", "status", "targeting_mode", "code_category",
    },
    "giftcodeconsumed": {"code", "id_user", "kind", "consumed_at", "released"},
    "card_number": {"cardnumber", "namecard"},
    "support_message": {"Tracking", "status"},
    "cancel_service": {"id_user", "username", "status"},
    "requestagent": {"id", "status"},
    "queued_renewal": {"id", "id_user", "username", "price", "status"},
    # Counted for the report only; these are set up here by hand.
    "manualsell": set(),
    "help": set(),
    "channels": set(),
    # Only there to tell the two bots apart.
    "wallet_ledger": set(),
    "sale_ledger": set(),
}

_UNPAID = frozenset({"", "unpaid", "unsuccessful", "waiting", "reject", "rejected", "cancelled", "canceled", "pending"})
_REMOVED = frozenset({
    "removebyadmin", "removedbyadmin", "removebyuser", "removedbyuser", "removetime", "removevolume",
})
_ACTIVE = frozenset({
    "active", "paid", "end_of_time", "end_of_volume", "sendedwarn", "send_on_hold", "disabled", "disabledn",
    "disablebyadmin", "unusedservice", "expired", "limited",
})
# The old bot had not settled these: status -> what it means.
_ORDERS_IN_DOUBT = {
    "nm_refund_pending": "درخواست برگشت پول داشت و هنوز بررسی نشده بود",
    "processing": "ساخت سرویسش نیمه‌کاره مانده بود",
    "manual_review": "منتظر بررسی دستی بود",
}
_REFUNDED = "refunded"
_PAID = "paid"
_WAITING_PAYMENTS = frozenset({
    "waiting", "pending", "awaitinghash", "processing", "reconciling", "manual_review", "manualpending",
    "requires_reconciliation",
})
_FAILED_PAYMENTS = frozenset({
    "", "unpaid", "unsuccessful", "reject", "rejected", "expire", "expired", "cancelled", "canceled", "failed",
})
_WAITING_RENEWALS = frozenset({"pending", "processing", "retry", "reconciling"})
_ANSWERED = frozenset({"accept", "reject"})
# The admin changed a balance by hand; no money came in.
_BY_ADMIN = frozenset({"add balance by admin", "low balance by admin"})
_TRIAL_NAMES = ("سرویس تست", "usertest", "test service", "тестовый")
_NORMAL_CUSTOMER = "f"
_CREDIT_REPRESENTATIVE = "n2"
_ALL_PANELS = "/all"
_EVERY_CUSTOMER = frozenset({_NORMAL_CUSTOMER, "all", "allusers"})
_MEGABYTES_IN_GIGABYTE = 1024


def is_mirza_family(tables: Tables) -> bool:
    return {"user", "invoice", "marzban_panel"} <= tables.keys()


def _status(row: Row, column: str) -> str:
    return clean(row.get(column)).lower()


def _is_trial(name: str) -> bool:
    lowered = name.lower()
    return any(word in lowered for word in _TRIAL_NAMES)


def _username(raw: object) -> str | None:
    name = clean(raw, limit=64).lstrip("@")
    return None if name.lower() in {"", "not_username"} else name


class _Shops:
    """Which representative a row belongs to: rows carry the token of the representative's bot."""

    def __init__(self, rows: list[Row]) -> None:
        self._owner = {
            token: owner for row in rows
            if (token := clean(row.get("bot_token"))) and (owner := telegram_id(row.get("id_user")))
        }
        self.unknown = 0

    def owner(self, raw: object) -> int | None:
        token = clean(raw)
        if token in {"", "0"}:
            return None
        found = self._owner.get(token)
        if found is None:
            self.unknown += 1
        return found


def _users(rows: list[Row], data: SourceData, shops: _Shops) -> None:
    for row in rows:
        tid = telegram_id(row.get("id"))
        if tid is None:
            data.report("bad_user", clean(row.get("id"), limit=64) or "-", "آیدی عددی تلگرام معتبر نیست")
            continue
        data.users[tid] = SourceUser(
            telegram_id=tid,
            username=_username(row.get("username")),
            phone=clean(row.get("number"), limit=32) or None,
            balance=whole(row.get("Balance")),
            is_blocked=_status(row, "User_Status") == "block",
            block_reason=clean(row.get("description_blocking"), limit=500) or None,
            referrer_id=telegram_id(row.get("affiliates")),
            joined_at=past_moment(row.get("register")),
            shop_owner_id=shops.owner(row.get("bottype")),
        )


def _spent_trials(rows: list[Row], data: SourceData) -> None:
    """Nobody with no test left gets a new one. When everybody has none, tests were simply off in the old bot."""
    left = {tid: number(row.get("limit_usertest")) for row in rows if (tid := telegram_id(row.get("id"))) in data.users}
    if any(value is not None and value > 0 for value in left.values()):
        for tid, value in left.items():
            data.users[tid].trial_used = data.users[tid].trial_used or (value is not None and value <= 0)


def _panel_kind(row: Row) -> str:
    kind = _status(row, "type")
    return "pasarguard" if kind == "marzban" and clean(row.get("version_panel")) == "1" else kind


def _panels(rows: list[Row], data: SourceData) -> dict[str, str]:
    """Adds the panels; returns panel name -> code, because orders and products name the panel."""
    codes: dict[str, str] = {}
    for row in rows:
        name = clean(row.get("name_panel"))
        code = clean(row.get("code_panel")) or name
        if not code:
            continue
        codes[name] = code
        data.panels.append(SourcePanel(
            code=code, name=name or code, url=clean(row.get("url_panel"), limit=500), kind=_panel_kind(row),
            group_ids=group_ids(row.get("inbounds")), has_bot_links=_status(row, "subvip") == "onsubvip",
        ))
    return codes


def _invoices(rows: list[Row], data: SourceData, shops: _Shops, panels: Mapping[str, str]) -> dict[str, SourceService]:
    """Adds the services and their purchases; returns service username -> newest service."""
    newest: dict[str, SourceService] = {}
    known_codes = set(panels.values())
    for row in rows:
        status = _status(row, "Status")
        owner, username = telegram_id(row.get("id_user")), clean(row.get("username"), limit=128)
        if status in _UNPAID:
            data.leave_out("unpaid_orders", "سفارش پرداخت نشده یا رد شده بود؛ سرویسی برایش ساخته نشده بود")
            continue
        if owner is None or not username:
            data.report("bad_service", username or clean(row.get("id_invoice")) or "-", "صاحب یا نام سرویس در ربات قبلی ثبت نشده بود")
            continue
        _report_order_status(status, owner, username, data)
        location = clean(row.get("Service_location"))
        own_code = clean(row.get("source_panel_code"))
        name = clean(row.get("name_product"), limit=200)
        service = SourceService(
            ref=clean(row.get("id_invoice"), limit=64), owner_id=owner, username=username,
            panel_code=own_code if own_code in known_codes else panels.get(location, location),
            product_name=name, volume_gb=_sold_volume(row, name), duration_days=_sold_days(row),
            price=paid_amount(row.get("price_product")), created_at=past_moment(row.get("time_sell")),
            shop_owner_id=shops.owner(row.get("bottype")), is_trial=_is_trial(name), is_removed=status in _REMOVED,
            # Every invoice id opens as a link there, whether or not the panel's switch is on today.
            link_id=old_link_token(row.get("id_invoice")),
        )
        data.services.append(service)
        _keep_newest(newest, service)
        if service.is_trial:
            if owner in data.users:
                data.users[owner].trial_used = True
            continue
        data.orders.append(SourceOrder(
            ref=service.ref, kind="purchase", owner_id=owner, amount=paid_amount(row.get("price_product")),
            at=service.created_at, service_ref=service.ref, product_name=name, shop_owner_id=service.shop_owner_id,
            is_refunded=status == _REFUNDED,
        ))
    return newest


def _sold_volume(row: Row, name: str) -> float | None:
    """Gigabytes of the order, 0 for unlimited; test services are kept in megabytes."""
    value = number(row.get("Volume"))
    if value is None or value < 0:
        return None
    is_megabytes = clean(row.get("Volume_unit")).upper() == "MB" or (not row.get("Volume_unit") and _is_trial(name))
    return value / _MEGABYTES_IN_GIGABYTE if is_megabytes else value


def _sold_days(row: Row) -> int | None:
    value = number(row.get("Service_time"))
    return int(value) if value is not None and value >= 0 else None


def _report_order_status(status: str, owner: int, username: str, data: SourceData) -> None:
    """A paid order whose status needs a look; it still moves like any other."""
    if status in _ORDERS_IN_DOUBT:
        data.report("order_in_doubt", username, f"{_ORDERS_IN_DOUBT[status]} (کاربر {owner})")
    elif status == _REFUNDED:
        data.leave_out("refunded_orders", "پولش در ربات قبلی برگشت خورده بود؛ لغوشده منتقل می‌شود و فروش حساب نمی‌شود")
    elif status not in _ACTIVE | _REMOVED:
        data.leave_out("unknown_status", f"سفارش با وضعیت ناشناختهٔ «{status[:40]}»؛ فروش حساب شد")


def _keep_newest(newest: dict[str, SourceService], service: SourceService) -> None:
    current = newest.get(service.username)
    if current is None or (service.created_at and (not current.created_at or service.created_at >= current.created_at)):
        newest[service.username] = service


def _later_order_kind(raw: str) -> str | None:
    if raw.startswith("extend"):
        return "renewal"
    return "addon" if raw.startswith("extra") else None


def _later_orders(rows: list[Row], data: SourceData, by_username: Mapping[str, SourceService]) -> None:
    """Renewals and extra volume or time."""
    for row in rows:
        kind = _later_order_kind(_status(row, "type"))
        owner = telegram_id(row.get("id_user"))
        if kind is None:
            data.leave_out("service_events", "رویداد سرویس مثل تغییر لوکیشن، انتقال مالکیت یا هدیهٔ ادمین؛ خرید نبود")
            continue
        if _status(row, "status") not in {"", _PAID}:
            data.leave_out("unpaid_orders", "تمدید یا افزایش پرداخت نشده بود")
            continue
        if owner is None:
            data.leave_out("orphan_history", "تمدید یا افزایش بدون خریدار مشخص")
            continue
        service = by_username.get(clean(row.get("username"), limit=128))
        data.orders.append(SourceOrder(
            ref=clean(row.get("id"), limit=64), kind=kind, owner_id=owner, amount=paid_amount(row.get("price")),
            at=past_moment(row.get("time")), service_ref=service.ref if service else None,
            product_name=service.product_name if service else "",
            shop_owner_id=service.shop_owner_id if service else None,
        ))


def _payments(rows: list[Row], data: SourceData, shops: _Shops) -> None:
    for row in rows:
        owner, status = telegram_id(row.get("id_user")), _status(row, "payment_Status")
        amount = paid_amount(row.get("price"))
        if status in _FAILED_PAYMENTS:
            data.leave_out("failed_payments", "پرداخت ناموفق، ردشده یا نیمه‌کاره بود")
            continue
        if owner is None or amount <= 0:
            data.leave_out("orphan_history", "پرداخت بدون کاربر یا مبلغ معتبر")
            continue
        method = _status(row, "Payment_Method")
        ref = clean(row.get("id_order"), limit=64) or clean(row.get("id"), limit=64)
        if status in _WAITING_PAYMENTS:
            data.report("pending_payment", owner, f"پرداخت {ref} به مبلغ {toman(amount)} هنوز تأیید نشده بود")
        elif status != _PAID:
            data.report("unknown_status", owner, f"پرداخت {ref} به مبلغ {toman(amount)} وضعیت ناشناخته داشت: «{status[:40]}»")
        elif method in _BY_ADMIN:
            data.leave_out("admin_adjustments", "کم یا زیاد کردن موجودی به دست ادمین؛ در موجودی فعلی حساب شده است")
        else:
            data.topups.append(SourceTopup(
                ref=ref, owner_id=owner, amount=amount, at=past_moment(row.get("time")), method=payment_method(method),
                shop_owner_id=shops.owner(row.get("bottype")),
            ))


def _volume(raw: object) -> float | None:
    value = number(raw)
    return value if value is not None and value > 0 else None


def _panels_of_plan(row: Row, panels: Mapping[str, str]) -> frozenset[str] | None:
    """Codes of the panels a plan is sold on; None = all. Faoxima lists several names, Mirza has one."""
    location = clean(row.get("Location"), limit=500)
    if location not in {"", _ALL_PANELS}:
        names = (location,) if location in panels else comma_list(location)
        return frozenset(panels.get(name, name) for name in names)
    hidden = json_value(row.get("hide_panel"))
    hidden_codes = {panels[name] for name in hidden if name in panels} if isinstance(hidden, list) else set()
    return frozenset(panels.values()) - hidden_codes if hidden_codes else None


def _is_for_customers(raw: object) -> bool:
    groups = {part.lower() for part in comma_list(raw)}
    return not groups or bool(groups & _EVERY_CUSTOMER)


def _plans(rows: list[Row], data: SourceData, panels: Mapping[str, str]) -> None:
    address_limits = 0
    for row in rows:
        name = clean(row.get("name_product"), limit=128)
        if not name:
            data.leave_out("bad_plan", "پلن نام نداشت")
            continue
        for_customers = _is_for_customers(row.get("agent"))
        is_first_only = clean(row.get("one_buy_status")) not in {"", "0"}
        address_limits += whole(pick(row, "limit_ip", "ip_limit")) > 0
        data.plans.append(SourcePlan(
            code=clean(row.get("code_product"), limit=64) or name, name=name,
            price=paid_amount(row.get("price_product")), duration_days=max(0, whole(row.get("Service_time"))),
            data_limit_gb=_volume(row.get("Volume_constraint")), group_ids=group_ids(row.get("inbounds")),
            panel_codes=_panels_of_plan(row, panels),
            # Without a category its services can be renewed onto any plan; the plan itself is not sold here.
            categories=() if is_first_only or not for_customers else _categories(row),
            device_limit=max(0, whole(row.get("hwid_limit"))),
            is_active=_status(row, "status_product") in {"", "active"},
            off_reason="فقط برای خرید اول هر مشتری بود" if is_first_only else "",
            is_for_representatives=not for_customers,
            resets_volume=_status(row, "data_limit_reset") not in {"", "no_reset", "0"},
        ))
    data.report_many("address_limit", address_limits, "پلن سقف آی‌پی هم‌زمان داشت؛ پاسارگارد فقط سقف دستگاه دارد و این سقف منتقل نمی‌شود")


def _categories(row: Row) -> tuple[str, ...]:
    return tuple(name[:128] for name in comma_list(row.get("category")))


def _representatives(
    users: list[Row], bots: list[Row], data: SourceData, balances: Mapping[str, Mapping[int, int]]
) -> None:
    for row in users:
        tid, kind = telegram_id(row.get("id")), clean(row.get("agent")).lower()
        if tid is None or kind in {"", "0", _NORMAL_CUSTOMER}:
            continue
        credit = max(0, whole(row.get("maxbuyagent"))) if kind == _CREDIT_REPRESENTATIVE else 0
        expires_at = moment(row.get("expire"))
        is_over = expires_at is not None and expires_at <= datetime.now(timezone.utc)
        data.representatives[tid] = SourceRepresentative(
            telegram_id=tid, label="نمایندهٔ اعتباری" if kind == _CREDIT_REPRESENTATIVE else "نماینده", credit_limit=credit,
            expires_at=expires_at, hold_reason="مدت نمایندگی‌اش تمام شده بود" if is_over else "",
        )
    for row in bots:
        tid = telegram_id(row.get("id_user"))
        if tid is None or tid not in data.users:
            data.report("shop_without_owner", f"@{_username(row.get('username')) or '-'}", "صاحب این ربات نماینده در ربات قبلی پیدا نشد")
            continue
        rep = data.representatives.setdefault(tid, SourceRepresentative(telegram_id=tid, label="نماینده"))
        rep.bot_username = _username(row.get("username"))
        token = clean(row.get("bot_token"))
        rep.bot_token = token if BOT_TOKEN.fullmatch(token) else ""
        rep.gb_price = paid_amount(json_object(row.get("setting")).get("minpricevolume"))
        folder = f"{clean(row.get('id_user'))}{clean(row.get('username'))}".lower()
        if folder in balances:
            rep.shop_balances = dict(balances[folder])
        else:
            rep.lacks_wallets = True


def _open_tickets(rows: list[Row]) -> int:
    states: dict[str, str] = {}
    for row in rows:
        states[clean(row.get("Tracking"))] = _status(row, "status")
    return sum(1 for state in states.values() if state not in {"", "close", "closed", "answered"})


def _open_requests(rows: Mapping[str, list[Row]], data: SourceData) -> None:
    """What customers asked or paid for and the old bot had not finished."""
    for row in rows["queued_renewal"]:
        if _status(row, "status") in _WAITING_RENEWALS:
            data.report("queued_renewal", clean(row.get("username"), limit=128),
                        f"تمدید رزروشده به مبلغ {toman(paid_amount(row.get('price')))} پرداخت شده و هنوز اعمال نشده بود "
                        f"(کاربر {clean(row.get('id_user'), limit=32)})")
    for row in rows["cancel_service"]:
        if _status(row, "status") not in _ANSWERED:
            data.report("open_request", clean(row.get("username"), limit=128),
                        f"درخواست حذف سرویس بی‌جواب مانده بود (کاربر {clean(row.get('id_user'), limit=32)})")
    for row in rows["requestagent"]:
        if _status(row, "status") not in _ANSWERED:
            data.report("open_request", clean(row.get("id"), limit=32), "درخواست نمایندگی بی‌جواب مانده بود")


def _made_by_hand(rows: Mapping[str, list[Row]], data: SourceData) -> None:
    data.report_many("made_by_hand", len(rows["manualsell"]), "کانفیگ آمادهٔ فروش دستی؛ منتقل نمی‌شود")
    data.report_many("made_by_hand", len(rows["help"]), "آموزش؛ در این پنل دوباره بسازید")
    data.report_many("made_by_hand", len(rows["channels"]), "کانال عضویت اجباری؛ در این پنل دوباره تنظیم کنید")


def read_mirza(tables: Tables, shop_balances: Mapping[str, Mapping[int, int]]) -> SourceData:
    """The bot's data; ``shop_balances`` maps a representative bot's folder name to its customers' wallets."""
    rows: defaultdict[str, list[Row]] = defaultdict(list, tables)
    is_faoxima = bool({"wallet_ledger", "sale_ledger"} & tables.keys())
    data = SourceData(kind=FAOXIMA if is_faoxima else MIRZA)
    shops = _Shops(rows["botsaz"])
    panels = _panels(rows["marzban_panel"], data)
    _users(rows["user"], data, shops)
    by_username = _invoices(rows["invoice"], data, shops, panels)
    _spent_trials(rows["user"], data)
    _later_orders(rows["service_other"], data, by_username)
    _payments(rows["payment_report"], data, shops)
    _plans(rows["product"], data, panels)
    _representatives(rows["user"], rows["botsaz"], data, shop_balances)
    read_codes(rows, data)
    data.cards = [
        SourceCard(number=clean(pick(row, "cardnumber")), holder=clean(row.get("namecard"), limit=128))
        for row in rows["card_number"]
    ]
    _open_requests(rows, data)
    _made_by_hand(rows, data)
    data.report_many("deleted_shop", shops.unknown, "ردیف از ربات نماینده‌ای بود که حذف شده؛ به ربات اصلی منتقل می‌شود")
    data.report_many("open_tickets", _open_tickets(rows["support_message"]),
                     "تیکت باز در ربات قبلی مانده است؛ تیکت‌ها منتقل نمی‌شوند")
    data.report_left_out()
    return data
