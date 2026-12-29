"""Small made-up exports of the supported bots, and a panel that answers from memory."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.services.pasarguard import PasarGuardError

SHOP_TOKEN = "222222222:" + "B" * 35
MAIN_TOKEN = "111111111:" + "A" * 35
PANEL_URL = "https://panel.example:8443"
OWNER, BUYER, REP, SHOP_BUYER, CREDIT_REP = 1001, 1002, 1003, 1004, 1005

Table = Sequence[Mapping[str, object]]


def _cell(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, int):
        return str(value)
    text = str(value).replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
    return f"'{text}'"


def dump(tables: Mapping[str, Table]) -> str:
    """What mysqldump writes: the structure, then rows without column names."""
    parts = ["-- MySQL dump 10.13\n/*!40101 SET NAMES utf8mb4 */;\n"]
    for name, rows in tables.items():
        columns = list(rows[0]) if rows else ["id"]
        lines = ",\n".join(f"  `{column}` varchar(500) DEFAULT NULL" for column in columns)
        parts.append(f"DROP TABLE IF EXISTS `{name}`;\nCREATE TABLE `{name}` (\n{lines},\n  KEY `k` (`{columns[0]}`)\n) ENGINE=InnoDB;\n")
        if rows:
            values = ",".join("(" + ",".join(_cell(row.get(column)) for column in columns) + ")" for row in rows)
            parts.append(f"INSERT INTO `{name}` VALUES {values};\n")
    return "".join(parts) + "-- Dump completed\n"


def _user(tid: int, balance: object = 0, **extra: object) -> dict[str, object]:
    return {
        "id": tid, "username": f"user{tid}", "number": "none", "Balance": balance, "User_Status": "Active",
        "description_blocking": "", "agent": "f", "affiliates": "0", "register": 1700000000, "maxbuyagent": 0,
        "bottype": "", **extra,
    }


def _invoice(ref: str, owner: int, username: str, **extra: object) -> dict[str, object]:
    return {
        "id_invoice": ref, "id_user": owner, "username": username, "Service_location": "آلمان", "time_sell": 1710000000,
        "name_product": "یک ماهه", "price_product": 50000, "bottype": "", "Status": "active", **extra,
    }


def mirza_tables() -> dict[str, list[dict[str, object]]]:
    return {
        "user": [
            _user(OWNER, 1000),
            _user(BUYER, 25000, number="09121234567", affiliates=str(OWNER)),
            _user(REP, 700000, agent="n"),
            _user(SHOP_BUYER, 0, bottype=SHOP_TOKEN),
            _user(CREDIT_REP, -30000, agent="n2", maxbuyagent=100000),
            _user(1006, -500, User_Status="block", description_blocking="اسپم' <b>"),
        ],
        "invoice": [
            _invoice("inv1", BUYER, "Buyer_1"),
            _invoice("inv2", SHOP_BUYER, "shop_1", bottype=SHOP_TOKEN),
            _invoice("inv3", BUYER, "gone_1"),
            _invoice("inv4", BUYER, "other_1", Service_location="هلند"),
            _invoice("inv5", BUYER, "never_paid", Status="unpaid"),
            _invoice("inv6", BUYER, "trial_1", name_product="سرویس تست", price_product=0),
        ],
        "service_other": [
            {"id": 1, "id_user": BUYER, "username": "Buyer_1", "type": "extend_user", "time": "2024/05/01 10:00:00",
             "price": 40000, "status": "paid"},
            {"id": 2, "id_user": BUYER, "username": "Buyer_1", "type": "extra_user", "time": "2024/05/02 10:00:00",
             "price": 9000, "status": "paid"},
        ],
        "Payment_report": [
            {"id": 1, "id_user": BUYER, "id_order": "p1", "time": "2024/03/01 10:00:00", "price": 124000,
             "Payment_Method": "cart to cart", "payment_Status": "paid", "bottype": ""},
            {"id": 2, "id_user": BUYER, "id_order": "p2", "time": "2024/03/02 10:00:00", "price": 77000,
             "Payment_Method": "cart to cart", "payment_Status": "waiting", "bottype": ""},
        ],
        "product": [
            {"code_product": "a1", "name_product": "یک ماهه", "price_product": 50000, "Volume_constraint": 30,
             "Location": "آلمان", "Service_time": 30, "agent": "f", "data_limit_reset": "no_reset",
             "inbounds": '["7"]', "category": "اقتصادی"},
            {"code_product": "a2", "name_product": "بدون گروه", "price_product": 9000, "Volume_constraint": 5,
             "Location": "/all", "Service_time": 10, "agent": "f", "data_limit_reset": "no_reset", "inbounds": None,
             "category": None},
        ],
        "marzban_panel": [
            {"code_panel": "p1", "name_panel": "آلمان", "url_panel": PANEL_URL, "type": "pasarguard", "inbounds": None},
            {"code_panel": "p2", "name_panel": "هلند", "url_panel": "https://nl.example", "type": "x-ui_single", "inbounds": None},
        ],
        "botsaz": [{"id_user": REP, "bot_token": SHOP_TOKEN, "username": "RepShopBot", "setting": '{"minpricevolume": 2500}'}],
        "Discount": [{"code": "gift10", "price": 10000, "limituse": 5, "limitused": 2}],
        "DiscountSell": [{"codeDiscount": "off20", "price": 20, "limitDiscount": 10, "usedDiscount": 0, "usefirst": 1, "time": 0}],
        "card_number": [{"cardnumber": "6037991234567893", "namecard": "علی"}],
    }


def write_mirza_archive(path: Path, tables: Mapping[str, Table] | None = None) -> Path:
    """The archive that scripts/migration_export.sh makes."""
    files = {
        "./database.sql": dump(tables or mirza_tables()),
        "./pgclock_source.json": json.dumps({"bot_token": MAIN_TOKEN, "bot_username": "@OldShopBot", "admin_ids": str(OWNER), "bot_stopped": True}),
        f"./vpnbot/{REP}RepShopBot/data/{SHOP_BUYER}/{SHOP_BUYER}.json": '{"Balance": 15000}',
    }
    with tarfile.open(path, "w:gz") as archive:
        for name, text in files.items():
            raw = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            archive.addfile(info, io.BytesIO(raw))
    return path


def pasarguardbot_tables() -> dict[str, list[dict[str, object]]]:
    return {
        "user": [
            {"id": BUYER, "status": "active", "time_s": 1700000000, "ref": OWNER, "number": None, "amount": 40000, "tested": 1},
            {"id": OWNER, "status": "ban", "time_s": 1700000000, "ref": None, "number": None, "amount": 0, "tested": 0},
        ],
        "services": [
            {"code": 1, "username": "pg_1", "in_panel": 5, "panel_userid": 11, "id": BUYER, "createtime": 1710000000, "is_test": 0},
        ],
        "panels": [{"code": 5, "name": "اصلی", "base_url": PANEL_URL, "subscription_settings": '{"default_group_ids": [7]}'}],
        "plans": [{"id": 1, "price": 60000, "storage": 20, "duration": 30, "panel_code": 5, "ip_limit": 0,
                   "display_button_text": "", "data_limit_reset_strategy": "no_reset"}],
        "transactions": [{"id": 9, "user_id": BUYER, "amount": 60000, "method": "manual", "status": "approved",
                          "created_at": 1705000000, "completed_at": None}],
        "bot_resellers": [{"id": 1, "telegram_id": REP, "status": "active"}],
        "bot_reseller_services": [{"id": 3, "price_per_gb": 1800}],
        "bot_reseller_grants": [{"reseller_id": 1, "service_id": 3, "status": "approved", "price_per_gb": None}],
        "bot_reseller_users": [{"reseller_id": 1, "panel_code": 5, "panel_user_id": 12, "deleted_at": None}],
        "reseller_accounts": [{"telegram_id": 1009, "panel_code": 5, "username": "rep_admin", "status": "active"}],
    }


def write_zip(path: Path, files: Mapping[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path


class FakePanel:
    """The panel calls the migration makes, answered from a list of users."""

    def __init__(self, *usernames: str, groups: Mapping[int, str] | None = None) -> None:
        self.users: list[dict[str, Any]] = [panel_row(index, name) for index, name in enumerate(usernames, start=11)]
        self.groups = dict(groups if groups is not None else {7: "vip"})
        self.owners: dict[int, str] = {}
        self.admin: dict[str, Any] = {"username": "owner", "role": {"id": 1, "is_owner": True}}

    async def get_current_admin(self) -> dict[str, Any]:
        return self.admin

    async def get_users(self, *, limit: int, offset: int, **_params: Any) -> dict[str, Any]:
        return {"users": self.users[offset : offset + limit], "total": len(self.users)}

    async def get_groups_simple(self, **_params: Any) -> list[dict[str, Any]]:
        return [{"id": gid, "name": name} for gid, name in self.groups.items()]

    async def list_users_by_ids(self, ids: Sequence[int]) -> dict[str, Any]:
        return {"users": [user for user in self.users if user["id"] in ids], "total": len(self.users)}

    async def get_user_by_id(self, user_id: int, **_params: Any) -> dict[str, Any]:
        for user in self.users:
            if user["id"] == user_id:
                return user
        raise PasarGuardError("not found", status_code=404)

    async def set_owner_by_id(self, user_id: int, admin_username: str) -> dict[str, Any]:
        self.owners[user_id] = admin_username
        return {}


def panel_row(panel_id: int, username: str) -> dict[str, Any]:
    return {
        "id": panel_id, "username": username, "status": "active", "data_limit": 30 * 1024**3, "used_traffic": 1024**3,
        "expire": "2027-03-01T00:00:00Z", "subscription_url": f"{PANEL_URL}/sub/token{panel_id}",
    }
