"""Large made-up databases of the old bots, together with what must arrive from them.

``expected`` is worked out beside the rows and never through the import's own reader or plan, so comparing it
with the database after an import checks every person, wallet, service and link on its own.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, OldServiceLink, ShopWallet, UserService
from tests import ddbot_support as dd
from tests.bot_migration_support import PANEL_URL

FIRST_ID = 100_000
SHOPS = 5
GROUP = 7
_NAMES = ("علی", "O'Brien \\ \"x\"", "دو\nخط; -- نه", "🌙 شب", "a,b),(1", "")

Rows = list[dict[str, Any]]


@dataclass(slots=True)
class Moved:
    """Who owns what: people, purses, services and old links, all by the names of the old bot."""

    people: set[int] = field(default_factory=set)
    balances: dict[tuple[int, int | None], int] = field(default_factory=dict)
    services: dict[str, tuple[int, int | None, int]] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class OldBot:
    tables: dict[str, Rows]
    expected: Moved
    panel_users: dict[int, str] = field(default_factory=dict)
    shop_wallets: dict[int, dict[int, int]] = field(default_factory=dict)  # representative -> customer -> balance


def shop_token(index: int) -> str:
    return f"{222_000_000 + index}:" + "B" * 35


def _balance(index: int) -> int:
    if index % 97 == 0:
        return -1000 * index  # a debt of a customer is listed, not moved
    return 0 if index % 7 == 0 else index * 1000 + 1


def _mirza_user(tid: int, index: int, shop: int | None) -> dict[str, Any]:
    return {
        "id": str(tid), "limit_usertest": index % 2, "roll_Status": 1, "username": f"user{tid}",
        "description_blocking": _NAMES[index % len(_NAMES)], "number": f"0912{index:07d}" if index % 3 else "none",
        "Balance": _balance(index), "User_Status": "block" if index % 41 == 0 else "Active",
        "agent": "n" if index < SHOPS else "f", "affiliates": str(tid - 1) if index % 5 == 4 else "0",
        "register": str(1_690_000_000 + index), "maxbuyagent": "0", "bottype": shop_token(shop) if shop is not None else "",
    }


def _mirza_services(bot: OldBot, tid: int, index: int, shop: int | None) -> Rows:
    rows: Rows = []
    owner = FIRST_ID + shop if shop is not None else None
    for number in range(index % 4):
        serial = index * 4 + number
        name, ref = f"u{index}_{number}", f"{serial:08x}"
        status = "unpaid" if serial % 23 == 0 else "removebyadmin" if serial % 19 == 0 else "active" if serial % 3 else "end_of_time"
        elsewhere, is_gone = serial % 29 == 0, serial % 31 == 0
        rows.append({
            "id_invoice": ref, "id_user": str(tid), "username": name, "Service_location": "هلند" if elsewhere else "آلمان",
            "time_sell": str(1_700_000_000 + serial), "name_product": "یک ماهه", "price_product": "50000", "Volume": "30",
            "Service_time": "30", "bottype": shop_token(shop) if shop is not None else "", "Status": status,
        })
        if status in {"unpaid", "removebyadmin"} or elsewhere or is_gone:
            continue
        bot.panel_users[serial + 1] = name
        bot.expected.services[name] = (tid, owner, serial + 1)
        bot.expected.links[ref] = name
    return rows


def mirza_bot(people: int, *, is_faoxima: bool = False) -> OldBot:
    """Mirza, or Faoxima with the tables that tell it apart."""
    bot = OldBot({}, Moved(), shop_wallets={FIRST_ID + index: {} for index in range(SHOPS)})
    users: Rows = []
    invoices: Rows = []
    payments: Rows = []
    for index in range(people):
        tid, shop = FIRST_ID + index, index % SHOPS if index >= SHOPS and index % 10 == 3 else None
        users.append(_mirza_user(tid, index, shop))
        invoices += _mirza_services(bot, tid, index, shop)
        payments.append({
            "id": index + 1, "id_user": str(tid), "id_order": f"p{index}", "time": "2024/03/01 10:00:00", "price": "1000",
            "Payment_Method": "cart to cart", "payment_Status": "paid" if index % 6 else "waiting", "bottype": "",
        })
        bot.expected.people.add(tid)
        # A representative may owe; a customer may not.
        if (balance := _balance(index)) > 0 or (balance < 0 and index < SHOPS):
            bot.expected.balances[(tid, None)] = balance
        if shop is not None:
            bot.shop_wallets[FIRST_ID + shop][tid] = 500 + index
            bot.expected.balances[(tid, FIRST_ID + shop)] = 500 + index
    bot.tables = {
        "user": users, "invoice": invoices, "Payment_report": payments,
        "service_other": [{
            "id": 1, "id_user": str(FIRST_ID), "username": "u1_0", "value": "", "time": "2024/05/01 10:00:00", "price": "40000",
            "type": "extend_user", "status": "paid", "output": "",
        }],
        "product": [{
            "code_product": "a1", "name_product": "یک ماهه", "price_product": "50000", "Volume_constraint": "30", "Location": "آلمان",
            "Service_time": "30", "agent": "f", "data_limit_reset": "no_reset", "one_buy_status": "0", "inbounds": f'["{GROUP}"]',
            "category": None, "hide_panel": "{}",
        }],
        "marzban_panel": [
            {"code_panel": code, "name_panel": name, "url_panel": url, "type": kind, "version_panel": "0", "on_hold_test": "1",
             "subvip": subvip, "inbounds": None}
            for code, name, url, kind, subvip in (
                ("p1", "آلمان", PANEL_URL, "pasarguard", "onsubvip"), ("p2", "هلند", "https://nl.example", "x-ui_single", "offsubvip"))
        ],
        "botsaz": [
            {"id_user": str(FIRST_ID + index), "bot_token": shop_token(index), "admin_ids": "[]", "username": f"Shop{index}Bot",
             "setting": '{"minpricevolume": 2500}', "hide_panel": "{}", "time": "0"} for index in range(SHOPS)
        ],
        "card_number": [{"cardnumber": "6037991234567893", "namecard": "علی"}],
    }
    if is_faoxima:
        bot.tables["sale_ledger"] = [{"id": 1}]
    return bot


def pasarguardbot(people: int) -> OldBot:
    bot = OldBot({}, Moved())
    users: Rows = []
    services: Rows = []
    transactions: Rows = []
    for index in range(1, people + 1):
        tid = FIRST_ID + index
        balance = _balance(index)
        users.append({
            "id": tid, "status": "ban" if index % 41 == 0 else "active", "time_s": 1_690_000_000 + index,
            "ref": tid - 1 if index % 5 == 0 else None, "number": f"98912{index:07d}" if index % 3 else None, "amount": balance,
            "tested": index % 2,
        })
        transactions.append({
            "id": index, "user_id": tid, "amount": 1000, "method": "manual", "status": "approved" if index % 6 else "pending",
            "created_at": 1_700_000_000 + index,
        })
        bot.expected.people.add(tid)
        if balance > 0:
            bot.expected.balances[(tid, None)] = balance
        for number in range(index % 4):
            serial = index * 4 + number
            name = f"u{index}_{number}"
            services.append({
                "code": serial, "username": name, "enable": 1, "in_panel": 2 if serial % 29 == 0 else 1, "panel_userid": serial,
                "id": tid, "createtime": 1_700_000_000 + serial, "warning": 0, "low_volume_notified": 0, "expire_notified": 0,
                "data_limit_reset_strategy": "no_reset", "ip_limit": 0, "is_test": 0,
            })
            if serial % 29 and serial % 31:
                bot.panel_users[serial] = name
                bot.expected.services[name] = (tid, None, serial)
    texts = dict.fromkeys(("button_settings", "test_settings", "renewal_settings", "feature_settings"), "{}")
    bot.tables = {
        "user": users, "services": services, "transactions": transactions,
        "panels": [
            {"code": code, "name": name, "base_url": url, "username": "", "password": "", "cookie": "", "auth_type": "", **texts,
             "subscription_settings": f'{{"default_group_ids": [{GROUP}]}}', "panel_type": "pasarguard"}
            for code, name, url in ((1, "اصلی", PANEL_URL), (2, "دوم", "https://nl.example"))
        ],
        "plans": [{"id": 1, "price": 60000, "storage": 20, "duration": 30, "panel_code": 1, "plan_type": "", "ip_limit": 0,
                   "display_button_text": "", "data_limit_reset_strategy": "no_reset"}],
    }
    return bot


def _ddbot_services(bot: OldBot, tid: int, index: int, tables: dict[str, Rows]) -> None:
    for number in range(index % 4):
        serial = index * 4 + number
        name, is_elsewhere = f"u{index}_{number}", serial % 29 == 0
        tables["invoice"].append(dd.invoice(serial, tid, name, subscription_id=serial, status="unpaid" if serial % 23 == 0 else "paid"))
        if serial % 23 == 0:
            continue
        tables["subscription"].append(dd.subscription(serial, tid, name, server_id=dd.OTHER_PANEL if is_elsewhere else dd.PANEL))
        if not is_elsewhere and serial % 31:
            bot.panel_users[serial] = name
            bot.expected.services[name] = (tid, None, serial)


def ddbot(people: int) -> OldBot:
    """ddbot with the catalog of the small sample and no representatives."""
    bot = OldBot({}, Moved())
    sample = dd.ddbot_tables()
    tables: dict[str, Rows] = {"user": [], "subscription": [], "invoice": [], "payment": []}
    for index in range(1, people + 1):
        tid, balance = FIRST_ID + index, _balance(index)
        tables["user"].append(dd.user(
            tid, balance, user_status="blocked" if index % 41 == 0 else "active", reference_id=tid - 1 if index % 5 == 4 else None,
            blocking_reason=_NAMES[index % len(_NAMES)], given_name=_NAMES[index % len(_NAMES)] or None,
            phone_number=f"98912{index:07d}" if index % 3 else "none", test_acc_count=index % 2,
        ))
        tables["payment"].append(dd.payment(index, tid, 1000, payment_status="paid" if index % 6 else "unpaid"))
        bot.expected.people.add(tid)
        if balance > 0:
            bot.expected.balances[(tid, None)] = balance
        _ddbot_services(bot, tid, index, tables)
    catalog = ("user_group", "user_group_product", "panel", "service", "product_category", "product")
    bot.tables = {**tables, **{name: sample[name] for name in catalog}}
    return bot


BOTS = {"mirza": mirza_bot, "faoxima": lambda people: mirza_bot(people, is_faoxima=True), "pasarguardbot": pasarguardbot, "ddbot": ddbot}


def shop_files(bot: OldBot) -> Mapping[str, str]:
    """The wallet files of the representatives' bots, by their place in the export."""
    return {
        f"vpnbot/{rep}Shop{rep - FIRST_ID}Bot/data/{tid}/{tid}.json": f'{{"Balance": {amount}}}'
        for rep, purses in bot.shop_wallets.items() for tid, amount in purses.items()
    }


async def arrived(session: AsyncSession) -> Moved:
    """The same facts, read back from the database."""
    people = {uid: tid for uid, tid in (await session.execute(select(BotUser.id, BotUser.telegram_id))).all()}
    main = await session.execute(select(BotUser.telegram_id, BotUser.wallet_balance).where(BotUser.wallet_balance != 0))
    shops = await session.execute(select(ShopWallet.user_id, ShopWallet.reseller_id, ShopWallet.balance))
    services = (await session.execute(select(
        UserService.id, UserService.pg_username, UserService.bot_user_id, UserService.shop_id, UserService.pg_user_id))).all()
    names = {row.id: row.pg_username for row in services}
    links = await session.execute(select(OldServiceLink.token, OldServiceLink.service_id))
    return Moved(
        people=set(people.values()),
        balances={(tid, None): amount for tid, amount in main.all()}
        | {(people[uid], people[shop]): amount for uid, shop, amount in shops.all()},
        services={row.pg_username: (people[row.bot_user_id], people.get(row.shop_id), row.pg_user_id) for row in services},
        links={token: names[service_id] for token, service_id in links.all()},
    )


def differences(expected: Moved, found: Moved) -> list[str]:
    """One line per person, purse, service or link that is not as it must be; at most 20."""
    lines = [f"person {tid}" for tid in sorted(expected.people ^ found.people)]
    for title in ("balances", "services", "links"):
        want, have = getattr(expected, title), getattr(found, title)
        lines += [f"{title} {key}: {want.get(key)} != {have.get(key)}" for key in want.keys() | have.keys() if want.get(key) != have.get(key)]
    return lines[:20]
