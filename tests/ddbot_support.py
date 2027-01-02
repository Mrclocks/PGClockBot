"""A small made-up ddbot shop: every table the move reads, with the columns and value formats of its MySQL database."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from tests.bot_migration_support import BUYER, OWNER, PANEL_URL, REP

GROUP, VIP = 7, 8
PANEL, OTHER_PANEL = 1, 2
BLOCKED, DEBTOR, VIP_BUYER, ADMIN_REP = 1006, 1007, 1008, 1009
SHOP_TOKEN = "333333333:" + "C" * 35
CARD = "6037991234567893"

Rows = list[dict[str, Any]]


def money(amount: float) -> str:
    """The way MySQL writes ``decimal(18,8)``."""
    return f"{amount:.8f}"


def user(tid: int, balance: float = 0, **extra: Any) -> dict[str, Any]:
    return {
        "id": tid, "test_acc_count": 0, "test_acc_limit": -1, "blocking_reason": None, "phone_number": "none",
        "balance": money(balance), "user_status": "active", "reference_id": None, "discount": 0, "given_name": None,
        "created_at": "2024-01-01 10:00:00", "group_id": 1, "commission_rewards": None, **extra,
    }


def product(pid: int, name: str | None, price: float, gigabytes: float, period: int, **extra: Any) -> dict[str, Any]:
    return {
        "id": pid, "enabled": 1, "product_name": name, "product_price": money(price), "product_expiry_price": None,
        "product_traffic": f"{gigabytes:.3f}", "product_expiry": period, "product_expiry_unit": "day", "server_id": PANEL,
        "service_id": 1, "sort_order": pid, "product_category_id": None, "limit_ip": 0, "data_limit_reset_strategy": "no_reset",
        "custom_traffic_min": None, "custom_traffic_max": None, "custom_expiry_min": None, "custom_expiry_max": None, **extra,
    }


def subscription(sid: int, owner: int, username: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": sid, "user_id": owner, "username": username, "server_id": PANEL, "insert_date": "2024-03-01 06:30:00",
        "bulk_code": None, "delete_requested": None, "is_test": 0, **extra,
    }


def invoice(iid: int, owner: int | None, username: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "id": iid, "user_id": owner, "username": username, "product_name": "یک ماهه", "product_price": money(50000),
        "product_traffic": "30.000", "product_expiry": 30, "product_expiry_unit": "day", "creation_date": "2024-03-01 06:25:00",
        "confirmation_time": "2024-03-01 06:30:00", "buy_quantity": 1, "subscription_id": None, "product_id": 1, "discount": None,
        "payable_amount": money(0), "type": "subscription_purchase", "status": "paid", "total_amount": money(50000),
        "balance_amount": money(50000), **extra,
    }


def payment(pid: int, owner: int, amount: float, **extra: Any) -> dict[str, Any]:
    return {
        "id": pid, "user_id": owner, "payment_time": "2024-03-01 06:30:00", "amount": money(amount), "payment_status": "paid",
        "invoice_id": None, "gw_type": "card_to_card", "currency": "IRT", "credit_amount": money(amount),
        "created_at": "2024-03-01 06:00:00", **extra,
    }


def group(gid: int, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": gid, "name": name, "is_default": 0, "panels": None, "product_categories": None, "discount": 0,
        "discount_on_custom": 0, "panel_discounts": None, "bank_accounts": None, **extra,
    }


def gift_code(code: str, kind: str, amount: float, **extra: Any) -> dict[str, Any]:
    return {
        "amount": money(amount), "gift_code": code, "type": kind, "limit": 0, "user_limit": 1, "use_count": 0, "group_id": None,
        "conditions": None, **extra,
    }


def _people() -> Rows:
    return [
        user(OWNER, 1000), user(BUYER, 25000.4, phone_number="09121234567", reference_id=OWNER, given_name="علی رضایی"),
        user(REP, 700000), user(BLOCKED, 0, user_status="blocked", blocking_reason="اسپم' <b>"), user(DEBTOR, -500),
        user(VIP_BUYER, 0, group_id=2, discount=5, test_acc_count=1), user(ADMIN_REP, 10),
    ]


def _catalog() -> dict[str, Rows]:
    return {
        "user_group": [
            group(1, "عادی", is_default=1, bank_accounts=json.dumps([{"card_number": "6037-9912-3456-7893", "bank_name": "ملی", "card_holder": "علی"}])),
            group(2, "ویژه", discount=10),
        ],
        "user_group_product": [
            {"id": 1, "user_group_id": 1, "product_id": 2, "price": money(80000)},
            {"id": 2, "user_group_id": 2, "product_id": 1, "price": money(40000)},
        ],
        "panel": [
            {"id": PANEL, "type": "pasarguard", "server_name": "آلمان", "server_url": PANEL_URL, "panel_visible": 1, "panel_enabled": 1,
             "subscription_url_override": None},
            {"id": OTHER_PANEL, "type": "sanaei", "server_name": "هلند", "server_url": "https://nl.example", "panel_visible": 1,
             "panel_enabled": 1, "subscription_url_override": "https://sub.nl.example"},
        ],
        "service": [
            {"id": 1, "panel_id": PANEL, "name": "اصلی", "service_config": json.dumps({"group_ids": [GROUP]})},
            {"id": 2, "panel_id": PANEL, "name": "ویژه", "service_config": json.dumps({"pasarguard": {"groups": [{"id": VIP, "name": "x"}]}})},
        ],
        "product_category": [
            {"id": 1, "name": "اقتصادی", "sort_order": 1, "type": "all", "parent_id": None},
            {"id": 2, "name": "ماهانه", "sort_order": 1, "type": "all", "parent_id": 1},
            {"id": 3, "name": "تمدیدی", "sort_order": 2, "type": "renewal", "parent_id": None},
        ],
        "product": [
            product(1, "یک ماهه", 50000, 30, 30, product_category_id=2),
            product(2, "یک ماهه", 90000, 60, 30, service_id=2),
            product(3, None, 9000, 1, 36, product_expiry_unit="hour"),
            product(4, "تمدید ارزان", 30000, 30, 30, product_category_id=3),
            product(5, "دلخواه", 2000, 0, 0, product_expiry_price=money(500), custom_traffic_min="5.000", custom_traffic_max="100.000"),
            product(6, "هلندی", 70000, 30, 30, server_id=OTHER_PANEL, service_id=None),
            product(7, "ماهانه با ریست", 70000, 30, 90, data_limit_reset_strategy="month", limit_ip=2),
        ],
    }


def _sales() -> dict[str, Rows]:
    return {
        "subscription": [
            subscription(1, BUYER, "Buyer_1"), subscription(2, BUYER, "bulk_1", bulk_code="b1"),
            subscription(3, BUYER, "bulk_2", bulk_code="b1"), subscription(4, BUYER, "nl_1", server_id=OTHER_PANEL),
            subscription(5, VIP_BUYER, "trial_1", is_test=1),
            subscription(6, VIP_BUYER, "by_admin", delete_requested="2024-06-01 00:00:00"),
        ],
        "invoice": [
            invoice(1, BUYER, "Buyer_1", subscription_id=1),
            invoice(2, BUYER, "Buyer_1", subscription_id=1, type="subscription_renewal", product_id=2, product_price=money(80000),
                    product_traffic="60.000", total_amount=money(80000), confirmation_time="2024-04-01 06:30:00"),
            # An older release: no totals, part of it paid from the wallet.
            invoice(3, BUYER, "bulk_1", subscription_id=2, buy_quantity=2, total_amount=money(0), balance_amount=money(0),
                    product_price=money(50000), discount=money(10000)),
            invoice(4, BUYER, "gone_1", subscription_id=None),
            invoice(5, BUYER, "never_paid", status="unpaid"),
            invoice(6, BUYER, "half_done", status="processing"),
            invoice(7, BUYER, None, type="wallet_topup", product_id=None, total_amount=money(100000)),
            invoice(8, REP, None, type="reseller_bot_subscription", product_id=None),
            invoice(9, BUYER, None, type="luck_prize", product_id=None, total_amount=money(0)),
            invoice(10, BUYER, "paid_then_closed", status="cancelled"),
        ],
        "payment": [
            payment(1, BUYER, 100000, invoice_id=7),
            payment(2, BUYER, 1.5, gw_type="plisio", currency="USDT", credit_amount=money(90000)),
            payment(3, BUYER, 500000, gw_type="custom", currency="IRR", credit_amount=money(50000), invoice_id=10),
            payment(4, BUYER, 77000, payment_status="unpaid", created_at="2024-06-01 10:00:00"),
            payment(5, BUYER, 66000, payment_status="unpaid", created_at="2024-02-01 10:00:00"),
            payment(6, BUYER, 55000, payment_status="rejected"), payment(7, BUYER, 44000, payment_status="unknown"),
            payment(8, BUYER, 3, gw_type="tgstars", currency="XTR", credit_amount=money(0)),
            payment(9, BUYER, 33000, payment_status="unpaid", created_at="2024-02-01 10:00:00"),
        ],
        "payment_ai_analysis": [{"id": 1, "payment_id": 9}],
        "reserve": [{"id": 1, "username": "Buyer_1", "product_id": 1, "invoice_id": 1}],
        "panel_queue": [{"id": 1, "user_id": BUYER, "type": "add_user"}, {"id": 2, "user_id": BUYER, "type": "send_message"}],
        "gift_code": [
            gift_code("gift10", "balance_topup", 10000, limit=5, use_count=1),
            gift_code("off20", "percentage", 20, user_limit=2, conditions=json.dumps({"min_amount": None, "products": []})),
            gift_code("flat", "fixed", 5000), gift_code("vip", "percentage", 20, group_id=2),
            gift_code("ruled", "percentage", 20, conditions=json.dumps({"min_amount": 100000})),
        ],
        "consumed_gift_code": [
            {"id": 1, "user_id": BUYER, "gift_code": "gift10", "use_date": "2024-03-05 10:00:00", "use_count": 2},
        ],
    }


def _resellers() -> dict[str, Rows]:
    return {
        "reseller_bot": [{
            "id": 5, "owner_id": REP, "bot_token": SHOP_TOKEN, "bot_username": "RepShopBot", "credit": money(100000), "balance": money(40000),
            "discount": 15, "subscription_fee": None, "suspension_reason": None,
        }],
        "reseller_invoice": [
            {"id": 1, "reseller_id": 5, "paid": 0, "amount": money(12000)}, {"id": 2, "reseller_id": 5, "paid": 1, "amount": money(9000)},
        ],
        "reseller_panel_product": [{"id": 1, "product_name": "پنل", "product_price": money(1), "product_traffic": "1.000", "server_id": PANEL}],
        "reseller_panel_subscription": [
            {"id": 1, "user_id": ADMIN_REP, "product_id": 1, "server_id": PANEL, "username": "rep_admin", "billing_mode": "payg",
             "traffic_limit": "500.000", "traffic_limit_override": None, "expires_at": "2030-01-01 00:00:00", "status": "suspended",
             "unbilled_amount": money(7000), "suspension_reason": "insufficient_balance",
             "credentials": json.dumps({"password": "admin-secret"})},
        ],
        "channels": [{"id": 1, "channel_link": "t.me/x", "channel_id": -1001}],
        "help": [{"id": 1, "title": "x", "media": "", "media_type": "", "caption": "y"}],
        "custom_product": [{"id": 1, "product_name": "اپل آیدی"}],
        "custom_product_stock": [{"id": 1, "custom_product_id": 1, "serial_code": "secret-serial", "is_used": 0},
                                 {"id": 2, "custom_product_id": 1, "serial_code": "sold-serial", "is_used": 1}],
    }


def ddbot_tables() -> dict[str, Rows]:
    return {"user": _people(), **_catalog(), **_sales(), **_resellers()}


def with_rows(table: str, rows: Sequence[dict[str, Any]]) -> dict[str, Rows]:
    return {**ddbot_tables(), table: list(rows)}
