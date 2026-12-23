"""Read the tables of the Mirza bot and of Faoxima, which keeps the same tables under partly older names."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping

from app.services.bot_migration.mysql_dump import Row, Tables
from app.services.bot_migration.source_data import (
    SourceCard,
    SourceCode,
    SourceData,
    SourceOrder,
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
    pick,
    telegram_id,
    toman,
    whole,
)

MIRZA = "mirza"
FAOXIMA = "faoxima"

COLUMNS: dict[str, set[str]] = {
    "user": {
        "id", "username", "number", "Balance", "User_Status", "description_blocking", "agent", "affiliates",
        "register", "maxbuyagent", "bottype", "limit_usertest",
    },
    "invoice": {
        "id_invoice", "id_user", "username", "Service_location", "source_panel_code", "time_sell", "name_product",
        "price_product", "bottype", "Status",
    },
    "service_other": {"id", "id_user", "username", "type", "time", "price", "status"},
    "payment_report": {"id", "id_user", "id_order", "time", "price", "Payment_Method", "payment_Status", "bottype"},
    "product": {
        "code_product", "name_product", "price_product", "Volume_constraint", "Location", "Service_time", "agent",
        "data_limit_reset", "inbounds", "category", "status_product", "limit_ip", "one_buy_status",
    },
    "marzban_panel": {"code_panel", "name_panel", "url_panel", "type", "version_panel", "inbounds"},
    "botsaz": {"id_user", "bot_token", "username", "setting"},
    "discount": {"code", "price", "limituse", "limitused"},
    "discountsell": {"codeDiscount", "price", "limitDiscount", "usedDiscount", "usefirst", "time"},
    "card_number": {"cardnumber", "namecard"},
    "support_message": {"Tracking", "status"},
    # Only there to tell the two bots apart.
    "wallet_ledger": set(),
    "sale_ledger": set(),
}

_UNPAID = frozenset({"", "unpaid", "unsuccessful", "waiting", "reject", "rejected", "cancelled", "canceled", "pending"})
_REMOVED = frozenset({
    "removebyadmin", "removedbyadmin", "removebyuser", "removedbyuser", "removetime", "removevolume",
})
_PAID = "paid"
_WAITING_PAYMENTS = frozenset({"waiting", "pending"})
_NOT_TOPUPS = frozenset({"low balance by admin"})
_TRIAL_NAMES = ("سرویس تست", "usertest", "test service", "тестовый")
_NORMAL_CUSTOMER = "f"
_CREDIT_REPRESENTATIVE = "n2"
_ALL_PANELS = "/all"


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
            group_ids=group_ids(row.get("inbounds")),
        ))
    return codes


def _invoices(rows: list[Row], data: SourceData, shops: _Shops, panels: Mapping[str, str]) -> dict[str, SourceService]:
    """Adds the services and their purchases; returns service username -> newest service."""
    newest: dict[str, SourceService] = {}
    known_codes = set(panels.values())
    for row in rows:
        status = _status(row, "Status")
        owner, username = telegram_id(row.get("id_user")), clean(row.get("username"), limit=128)
        if status in _UNPAID or owner is None or not username:
            continue
        location = clean(row.get("Service_location"))
        own_code = clean(row.get("source_panel_code"))
        name = clean(row.get("name_product"), limit=200)
        service = SourceService(
            ref=clean(row.get("id_invoice"), limit=64), owner_id=owner, username=username,
            panel_code=own_code if own_code in known_codes else panels.get(location, location),
            product_name=name, created_at=past_moment(row.get("time_sell")),
            shop_owner_id=shops.owner(row.get("bottype")), is_trial=_is_trial(name), is_removed=status in _REMOVED,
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
        ))
    return newest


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
        if kind is None or owner is None or _status(row, "status") not in {"", _PAID}:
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
        if owner is None or amount <= 0:
            continue
        method = _status(row, "Payment_Method")
        ref = clean(row.get("id_order"), limit=64) or clean(row.get("id"), limit=64)
        if status in _WAITING_PAYMENTS:
            data.report("pending_payment", owner, f"پرداخت {ref} به مبلغ {toman(amount)} هنوز تأیید نشده بود")
        elif status == _PAID and method not in _NOT_TOPUPS:
            data.topups.append(SourceTopup(
                ref=ref, owner_id=owner, amount=amount, at=past_moment(row.get("time")),
                shop_owner_id=shops.owner(row.get("bottype")),
            ))


def _volume(raw: object) -> float | None:
    value = number(raw)
    return value if value is not None and value > 0 else None


def _plans(rows: list[Row], data: SourceData, panels: Mapping[str, str]) -> None:
    for_representatives = 0
    for row in rows:
        name = clean(row.get("name_product"), limit=128)
        if not name:
            continue
        if clean(row.get("agent")).lower() not in {"", _NORMAL_CUSTOMER}:
            for_representatives += 1
            continue
        location = clean(row.get("Location"))
        data.plans.append(SourcePlan(
            code=clean(row.get("code_product"), limit=64) or name, name=name,
            price=paid_amount(row.get("price_product")), duration_days=max(0, whole(row.get("Service_time"))),
            data_limit_gb=_volume(row.get("Volume_constraint")), group_ids=group_ids(row.get("inbounds")),
            panel_code=None if location in {"", _ALL_PANELS} else panels.get(location, location),
            category=clean(row.get("category"), limit=128) or None,
            device_limit=max(0, whole(row.get("limit_ip"))),
            is_active=_status(row, "status_product") in {"", "active"} and clean(row.get("one_buy_status")) in {"", "0"},
            resets_volume=_status(row, "data_limit_reset") not in {"", "no_reset", "0"},
        ))
    if for_representatives:
        data.report("rep_products", for_representatives, "محصول ویژهٔ نماینده‌ها منتقل نشد؛ قیمت نماینده در پلن نمایندگی است")


def _representatives(
    users: list[Row], bots: list[Row], data: SourceData, balances: Mapping[str, Mapping[int, int]]
) -> None:
    for row in users:
        tid, kind = telegram_id(row.get("id")), clean(row.get("agent")).lower()
        if tid is None or kind in {"", "0", _NORMAL_CUSTOMER}:
            continue
        credit = max(0, whole(row.get("maxbuyagent"))) if kind == _CREDIT_REPRESENTATIVE else 0
        data.representatives[tid] = SourceRepresentative(
            telegram_id=tid, label="نمایندهٔ اعتباری" if kind == _CREDIT_REPRESENTATIVE else "نماینده", credit_limit=credit,
        )
    for row in bots:
        tid = telegram_id(row.get("id_user"))
        if tid is None or tid not in data.users:
            continue
        rep = data.representatives.setdefault(tid, SourceRepresentative(telegram_id=tid, label="نماینده"))
        rep.bot_username = _username(row.get("username"))
        rep.gb_price = paid_amount(json_object(row.get("setting")).get("minpricevolume"))
        folder = f"{clean(row.get('id_user'))}{clean(row.get('username'))}".lower()
        if folder in balances:
            rep.shop_balances = dict(balances[folder])
        else:
            data.report("shop_balances_missing", f"@{rep.bot_username or tid}",
                        "موجودی مشتری‌های ربات این نماینده در فایل نبود؛ با دستور سرور قبلی خروجی بگیرید")


def _codes(gifts: list[Row], discounts: list[Row], data: SourceData) -> None:
    for row in gifts:
        data.codes.append(SourceCode(
            code=clean(row.get("code"), limit=64), kind="wallet", amount=paid_amount(row.get("price")),
            max_uses=whole(row.get("limituse")) or None, used_count=max(0, whole(row.get("limitused"))),
        ))
    for row in discounts:
        data.codes.append(SourceCode(
            code=clean(row.get("codeDiscount"), limit=64), kind="discount", percent=paid_amount(row.get("price")),
            max_uses=whole(row.get("limitDiscount")) or None, used_count=max(0, whole(row.get("usedDiscount"))),
            expires_at=moment(row.get("time")), first_purchase_only=clean(row.get("usefirst")) == "1",
        ))


def _open_tickets(rows: list[Row]) -> int:
    states: dict[str, str] = {}
    for row in rows:
        states[clean(row.get("Tracking"))] = _status(row, "status")
    return sum(1 for state in states.values() if state not in {"", "close", "closed", "answered"})


def read_mirza(tables: Tables, shop_balances: Mapping[str, Mapping[int, int]]) -> SourceData:
    """The bot's data; ``shop_balances`` maps a representative bot's folder name to its customers' wallets."""
    rows: defaultdict[str, list[Row]] = defaultdict(list, tables)
    is_faoxima = bool({"wallet_ledger", "sale_ledger"} & tables.keys())
    data = SourceData(kind=FAOXIMA if is_faoxima else MIRZA)
    shops = _Shops(rows["botsaz"])
    panels = _panels(rows["marzban_panel"], data)
    _users(rows["user"], data, shops)
    by_username = _invoices(rows["invoice"], data, shops, panels)
    _later_orders(rows["service_other"], data, by_username)
    _payments(rows["payment_report"], data, shops)
    _plans(rows["product"], data, panels)
    _representatives(rows["user"], rows["botsaz"], data, shop_balances)
    _codes(rows["discount"], rows["discountsell"], data)
    data.cards = [
        SourceCard(number=clean(pick(row, "cardnumber")), holder=clean(row.get("namecard"), limit=128))
        for row in rows["card_number"]
    ]
    if shops.unknown:
        data.report("deleted_shop", shops.unknown, "ردیف از ربات نماینده‌ای بود که حذف شده؛ به ربات اصلی منتقل می‌شود")
    if tickets := _open_tickets(rows["support_message"]):
        data.report("open_tickets", tickets, "تیکت باز در ربات قبلی مانده است؛ تیکت‌ها منتقل نمی‌شوند")
    return data
