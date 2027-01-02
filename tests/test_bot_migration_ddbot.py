"""Moving ddbot: what its tables become, what is listed instead, and who owns what after the import."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.db.models import (
    BotUser,
    ChargeCode,
    ChargeCodeUse,
    Order,
    Payment,
    Plan,
    PlanCategory,
    ResellerApplication,
    Setting,
    UserService,
)
from app.services.bot_migration.bundle import NO_USERS, BundleError, read_bundle
from app.services.bot_migration.ddbot_money import OTHER_CURRENCY
from app.services.bot_migration.panel_snapshot import read_panel
from app.services.bot_migration.planning import Choices, MigrationPlan, build_plan
from app.services.bot_migration.report import KINDS, group_issues, issues_csv
from app.services.bot_migration.source_data import SourceData
from app.services.bot_migration.writer import APPROVE_KEY, MOVED_PLAN_NAME, MigrationRefused, write_plan
from app.services.moved_purchases import bought_in_old_bot
from tests.bot_migration_support import BUYER, OWNER, PANEL_URL, REP, FakePanel, dump, write_zip
from tests.ddbot_support import (
    ADMIN_REP,
    BLOCKED,
    CARD,
    DEBTOR,
    GROUP,
    SHOP_TOKEN,
    VIP,
    VIP_BUYER,
    ddbot_tables,
    gift_code,
    group,
    invoice,
    money,
    payment,
    product,
    subscription,
    user,
    with_rows,
)
from tests.postgres_support import PostgresTestCase

ON_PANEL = ("buyer_1", "bulk_1", "bulk_2", "trial_1", "by_admin", "nl_1", "stranger")
AT = datetime(2024, 3, 1, 6, 30, tzinfo=timezone.utc)


def read(tables: dict[str, Any] | None = None) -> SourceData:
    with tempfile.TemporaryDirectory() as folder:
        return read_bundle(write_zip(Path(folder) / "ddbot.zip", {"ddbot.sql": dump(tables or ddbot_tables())})).data


def counts(data: SourceData) -> dict[str, int]:
    return {found.kind: found.count for found in group_issues(data.issues)}


def details(data: SourceData, kind: str) -> dict[str, str]:
    return {issue.subject: issue.detail for issue in data.issues if issue.kind == kind}


async def plan_of(data: SourceData, **choices: Any) -> MigrationPlan:
    panel = FakePanel(*ON_PANEL, groups={GROUP: "عادی", VIP: "ویژه"})
    return build_plan(data, await read_panel(panel), Choices(gb_price=2000, **choices), panel_url=PANEL_URL)


class PeopleTests(unittest.TestCase):
    def test_people_keep_their_balance_referrer_phone_name_and_block(self) -> None:
        users = read().users
        self.assertEqual({tid: found.balance for tid, found in users.items()},
                         {OWNER: 1000, BUYER: 25000, REP: 700000, BLOCKED: 0, DEBTOR: -500, VIP_BUYER: 0, ADMIN_REP: 10})
        buyer = users[BUYER]
        self.assertEqual((buyer.referrer_id, buyer.phone, buyer.full_name), (OWNER, "09121234567", "علی رضایی"))
        self.assertIsNone(users[OWNER].phone)
        self.assertEqual([tid for tid, found in users.items() if found.is_blocked], [BLOCKED])
        self.assertEqual(users[BLOCKED].block_reason, "اسپم' <b>")

    def test_times_are_read_as_utc_like_mysql_exports_them(self) -> None:
        data = read()
        self.assertEqual(data.users[BUYER].joined_at, datetime(2024, 1, 1, 10, tzinfo=timezone.utc))
        self.assertEqual((data.services[0].created_at, data.orders[0].at, data.topups[0].at), (AT, AT, AT))

    def test_an_unknown_status_is_listed_and_only_a_written_reason_blocks(self) -> None:
        data = read(with_rows("user", [
            user(1, user_status="odd"), user(2, user_status="odd", blocking_reason="اسپم"), user(3, blocking_reason="قدیمی"),
        ]))
        self.assertEqual([tid for tid, found in data.users.items() if found.is_blocked], [2])
        self.assertEqual(counts(data)["unknown_status"], 2 + 1)  # the two people, and one payment of the sample

    def test_a_test_account_is_used_up_by_a_count_a_zero_limit_or_a_test_service(self) -> None:
        tables = with_rows("user", [
            user(1), user(2, test_acc_count=1), user(3, test_acc_limit=0), user(4, test_acc_limit=3), user(5),
        ])
        tables["subscription"] = [subscription(1, 5, "t", is_test=1)]
        self.assertEqual([tid for tid, found in read(tables).users.items() if found.trial_used], [2, 3, 5])

    def test_rows_without_a_usable_owner_are_listed(self) -> None:
        tables = with_rows("user", [user(1), {**user(2), "id": "0"}])
        tables["subscription"] = [subscription(1, 1, ""), {**subscription(2, 1, "x"), "user_id": "abc"}]
        data = read(tables)
        self.assertEqual((list(data.users), data.services), ([1], []))
        self.assertEqual((counts(data)["bad_user"], counts(data)["bad_service"]), (1, 2))


class MoneyTests(unittest.TestCase):
    def paid_in(self, *payments: dict[str, Any], balance: float = 150000) -> SourceData:
        tables = with_rows("user", [user(BUYER, balance)])
        tables["payment"] = list(payments)
        return read(tables)

    def test_a_bot_that_counted_in_rials_is_turned_into_toman_everywhere(self) -> None:
        data = self.paid_in(payment(1, BUYER, 500000, currency="IRR"), payment(2, BUYER, 40000, currency="IRT", credit_amount=money(400000)))
        self.assertEqual(data.users[BUYER].balance, 15000)
        self.assertEqual([top.amount for top in data.topups], [50000, 40000])
        self.assertEqual(next(plan.price for plan in data.plans if plan.code == "1"), 5000)
        self.assertEqual(data.orders[0].amount, 5000)
        self.assertIn("money_unit", counts(data))

    def test_rial_payments_of_a_toman_bot_change_only_the_payment(self) -> None:
        data = self.paid_in(payment(1, BUYER, 500000, currency="IRR", credit_amount=money(50000)))
        self.assertEqual((data.users[BUYER].balance, data.topups[0].amount), (150000, 50000))
        self.assertNotIn("money_unit", counts(data))

    def test_a_bot_that_counted_in_dollars_is_refused(self) -> None:
        with self.assertRaisesRegex(BundleError, OTHER_CURRENCY):
            self.paid_in(payment(1, BUYER, 600000, credit_amount=money(10)))

    def test_a_dollar_bot_paid_only_in_crypto_is_refused_too(self) -> None:
        for currency in ("USDT", "TRON_USDT", "USD"):
            with self.subTest(currency=currency), self.assertRaisesRegex(BundleError, OTHER_CURRENCY):
                self.paid_in(payment(1, BUYER, 10, currency=currency, credit_amount=money(9.8)))

    def test_payments_that_disagree_or_say_nothing_leave_a_warning(self) -> None:
        for rows in ((), (payment(1, BUYER, 5000), payment(2, BUYER, 5000, credit_amount=money(50000)))):
            with self.subTest(rows=len(rows)):
                data = self.paid_in(*rows)
                self.assertEqual((data.users[BUYER].balance, counts(data)["money_unit"]), (150000, 1))

    def test_an_amount_no_column_could_hold_does_not_stop_the_reading(self) -> None:
        texts = {1: "1e999999", 2: "NaN", 3: "x", 4: "99999.50000000"}
        users = read(with_rows("user", [{**user(tid), "balance": text} for tid, text in texts.items()])).users
        self.assertGreater(users[1].balance, 2**31)
        self.assertEqual([users[tid].balance for tid in (2, 3, 4)], [0, 0, 100000])


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_products_become_plans_with_their_own_groups_and_categories(self) -> None:
        plan = await plan_of(read())
        plans = {found.source.code: found for found in plan.plans}
        self.assertEqual(sorted(plans), ["1", "2", "3", "4", "7"])
        self.assertEqual((plans["1"].group_ids, plans["2"].group_ids), ((GROUP,), (VIP,)))
        self.assertEqual(plans["1"].source.categories, ("اقتصادی / ماهانه",))
        # Ordinary customers had a price of their own for the second product.
        self.assertEqual((plans["1"].source.price, plans["2"].source.price), (50000, 80000))
        self.assertEqual({code for code, found in plans.items() if found.is_active}, {"1", "2"})

    async def test_what_ordinary_customers_could_not_buy_as_it_is_stays_off_with_a_reason(self) -> None:
        plan = await plan_of(read())
        reasons = {issue.subject: issue.kind for issue in plan.issues if issue.kind.startswith("plan_")}
        self.assertEqual(reasons, {
            "۱ گیگ ۲ روزه": "plan_off", "تمدید ارزان": "plan_off", "هلندی": "plan_other_panel", "ماهانه با ریست": "plan_resets"})

    async def test_an_order_of_a_deleted_product_does_not_take_the_plan_of_a_later_renewal(self) -> None:
        tables = ddbot_tables()
        tables["product"] = [row for row in tables["product"] if row["id"] != 1]
        plan = await plan_of(read(tables))
        orders = {order.ref: plan.plan_of(order) for order in plan.orders}
        self.assertIsNone(orders["1"])
        self.assertEqual(plan.plans[orders["2"]].source.code, "2")

    def test_a_period_of_full_days_in_hours_is_exact(self) -> None:
        plan = read(with_rows("product", [product(1, "x", 1000, 1, 72, product_expiry_unit="hour")])).plans[0]
        self.assertEqual((plan.duration_days, plan.off_reason), (3, ""))

    def test_a_product_whose_size_the_buyer_chose_is_listed_with_its_prices(self) -> None:
        data = read()
        self.assertNotIn("5", [plan.code for plan in data.plans])
        detail = details(data, "custom_plan")["دلخواه"]
        self.assertTrue(all(part in detail for part in ("۲,۰۰۰", "۵۰۰", "۵ تا ۱۰۰ گیگ")), detail)

    def test_products_hidden_from_the_ordinary_group_stay_off(self) -> None:
        tables = with_rows("user_group", [group(1, "عادی", is_default=1, product_categories="[1]")])
        reasons = {plan.code: plan.off_reason for plan in read(tables).plans}
        self.assertEqual(reasons["1"], "", "its category is inside the one they saw")
        self.assertIn("گروه کاربری عادی", reasons["2"])

    def test_products_of_a_closed_panel_stay_off(self) -> None:
        tables = ddbot_tables()
        tables["panel"][0]["panel_enabled"] = 0
        self.assertIn("بسته", read(tables).plans[0].off_reason)

    def test_categories_that_point_at_each_other_do_not_hang_the_reading(self) -> None:
        tables = ddbot_tables()
        tables["product_category"][0]["parent_id"] = 2
        first = next(plan for plan in read(tables).plans if plan.code == "1")
        self.assertEqual(first.categories, ("اقتصادی / ماهانه",))

    async def test_groups_that_cannot_be_read_are_asked_for_not_borrowed(self) -> None:
        for config in ("null", "[]", '{"inbounds": {"vless": ["a"]}}', "broken", '{"group_ids": [999]}'):
            with self.subTest(config=config):
                tables = ddbot_tables()
                tables["service"][0]["service_config"] = config
                plan = await plan_of(read(tables))
                first = next(found for found in plan.plans if found.source.code == "1")
                self.assertEqual((first.group_ids, first.is_active, plan.needs_groups), ((), False, True))

    def test_the_domain_of_the_links_is_listed_without_its_sign_in(self) -> None:
        tables = ddbot_tables()
        tables["panel"][0]["subscription_url_override"] = "https://me:secret@sub.example/x"
        detail = details(read(tables), "link_domain")["آلمان"]
        self.assertIn("sub.example", detail)
        self.assertNotIn("secret", detail)


class LedgerTests(unittest.TestCase):
    def test_paid_invoices_are_purchases_renewals_and_extras(self) -> None:
        orders = {order.ref: order for order in read().orders}
        self.assertEqual({ref: (order.kind, order.amount, order.service_ref, order.plan_code) for ref, order in orders.items()}, {
            "1": ("purchase", 50000, "1", "1"), "2": ("renewal", 80000, "1", "2"), "3": ("purchase", 90000, "2", "1"),
            "4": ("purchase", 50000, None, "1"), "service-4": ("unpriced", 0, "4", ""), "service-6": ("unpriced", 0, "6", ""),
        })

    def test_a_service_takes_the_terms_of_its_newest_invoice_and_bulk_services_share_one(self) -> None:
        services = {service.username: service for service in read().services}
        self.assertEqual((services["Buyer_1"].plan_code, services["Buyer_1"].volume_gb), ("2", 60.0))
        self.assertEqual((services["bulk_1"].plan_code, services["bulk_2"].plan_code, services["nl_1"].plan_code), ("1", "1", ""))

    def test_a_renewal_of_one_bulk_service_does_not_change_the_others(self) -> None:
        renewal = {"type": "subscription_renewal", "product_id": 2, "product_traffic": "60.000"}
        for renewed, name in ((2, "bulk_1"), (3, "bulk_2")):
            with self.subTest(renewed=name):
                rows = ddbot_tables()["invoice"] + [invoice(20, BUYER, name, subscription_id=renewed, **renewal)]
                services = {service.ref: service.plan_code for service in read(with_rows("invoice", rows)).services}
                self.assertEqual((services[str(renewed)], services[str(5 - renewed)]), ("2", "1"))

    def test_a_test_service_that_was_renewed_for_money_is_an_ordinary_one(self) -> None:
        rows = [invoice(1, VIP_BUYER, "trial_1", subscription_id=5, type="subscription_renewal")]
        data = read(with_rows("invoice", rows))
        service = next(service for service in data.services if service.ref == "5")
        self.assertEqual((service.is_trial, service.plan_code, data.users[VIP_BUYER].trial_used), (False, "1", True))

    def test_a_hand_made_product_does_not_replace_the_plan_of_a_service(self) -> None:
        bought = invoice(20, BUYER, "Buyer_1", subscription_id=1, type="custom_product", product_id=None, product_name="اپل آیدی")
        services = {service.ref: service for service in read(with_rows("invoice", [*ddbot_tables()["invoice"], bought])).services}
        self.assertEqual((services["1"].plan_code, services["1"].product_name), ("2", "یک ماهه"))

    def test_an_older_invoice_without_totals_counts_what_was_paid(self) -> None:
        old = {"total_amount": money(0), "balance_amount": money(0)}
        cases = (
            ({"payable_amount": money(50000)}, 50000),
            # The wallet paid the other part, which these releases left out.
            ({"payable_amount": money(20000)}, 50000),
            ({"payable_amount": money(45000), "discount": money(5000)}, 45000),
            ({"discount": money(50000)}, 0),
            ({"payable_amount": money(120000), "buy_quantity": 3}, 120000),
        )
        for columns, amount in cases:
            with self.subTest(columns=columns):
                data = read(with_rows("invoice", [invoice(1, BUYER, "Buyer_1", subscription_id=1, **old, **columns)]))
                self.assertEqual(data.orders[0].amount, amount)

    def test_every_invoice_moves_or_is_listed(self) -> None:
        data = read()
        found = counts(data)
        self.assertEqual({issue.subject for issue in data.issues if issue.kind == "order_in_doubt"}, {"half_done", "paid_then_closed", str(BUYER)})
        self.assertEqual({kind: found[kind] for kind in ("unpaid_orders", "admin_adjustments", "removed_services", "unpriced_orders")},
                         {"unpaid_orders": 1, "admin_adjustments": 1, "removed_services": 1, "unpriced_orders": 2})
        odd = read(with_rows("invoice", [invoice(1, BUYER, "a", type="brand_new"), invoice(2, BUYER, "b", status="odd"), invoice(3, None, "c")]))
        self.assertEqual((counts(odd)["unknown_status"], counts(odd)["orphan_history"]), (2 + 1, 1))

    def test_payments_keep_their_method_and_toman_value(self) -> None:
        self.assertEqual([(top.ref, top.method, top.amount) for top in read().topups],
                         [("payment-1", "card", 100000), ("payment-2", "crypto", 90000), ("payment-3", "psp", 50000)])

    def test_every_payment_that_was_not_settled_is_listed(self) -> None:
        data = read()
        waiting = [issue.detail for issue in data.issues if issue.kind == "pending_payment"]
        # Payment 4 is fresh, payment 9 has a receipt, payment 5 was left months ago.
        self.assertEqual([any(f"پرداخت {ref} " in detail for detail in waiting) for ref in (4, 9, 5)], [True, True, False])
        found = counts(data)
        self.assertEqual([found[kind] for kind in ("open_invoices", "failed_payments", "unknown_status", "unpriced_payments")], [1, 1, 1, 1])

    def test_paid_work_that_was_still_waiting_is_listed(self) -> None:
        data = read()
        self.assertIn("یک ماهه", details(data, "queued_renewal")["Buyer_1"])
        self.assertIn("صف", details(data, "order_in_doubt")[str(BUYER)])
        self.assertIn("by_admin", details(data, "open_request"))


class CodesAndCardsTests(unittest.TestCase):
    def test_codes_this_panel_can_keep_move_with_their_limits_and_uses(self) -> None:
        codes = {code.code: code for code in read().codes}
        self.assertEqual(sorted(codes), ["gift10", "off20"])
        gift, off = codes["gift10"], codes["off20"]
        self.assertEqual((gift.kind, gift.amount, gift.max_uses, gift.max_uses_per_user, gift.used_count, len(gift.uses)), ("wallet", 10000, 5, 1, 2, 2))
        self.assertEqual((off.kind, off.percent, off.max_uses, off.max_uses_per_user), ("discount", 20, None, 2))

    def test_codes_with_rules_this_panel_lacks_are_listed_with_the_reason(self) -> None:
        tables = ddbot_tables()
        tables["gift_code"] += [gift_code("half", "percentage", 12.5), gift_code("odd", "brand_new", 5)]
        self.assertEqual(sorted(details(read(tables), "code_skipped")), ["flat", "half", "odd", "ruled", "vip"])

    def test_cards_are_found_in_any_shape_once(self) -> None:
        shapes = (
            [{"card_number": CARD, "card_holder": "علی"}], {"cards": {"a": {"number": int(CARD), "name": "علی"}}},
            [{"bank_name": "ملی", "owner": "علی", "card": "۶۰۳۷ ۹۹۱۲ ۳۴۵۶ ۷۸۹۳"}],
        )
        for shape in shapes:
            with self.subTest(shape=shape):
                text = json.dumps(shape, ensure_ascii=False)
                data = read(with_rows("user_group", [group(1, "a", is_default=1, bank_accounts=text), group(2, "b", bank_accounts=text)]))
                self.assertEqual([(card.number, card.holder) for card in data.cards], [(CARD, "علی")])
        unreadable = read(with_rows("user_group", [group(1, "a", bank_accounts='[{"iban": "IR12"}]')]))
        self.assertEqual((unreadable.cards, counts(unreadable)["cards_skipped"]), ([], 1))


class RepresentativeTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_owner_of_a_reseller_bot_waits_for_a_decision_and_their_money_is_listed(self) -> None:
        data = read()
        rep = data.representatives[REP]
        self.assertEqual((rep.bot_username, rep.bot_token, rep.credit_limit), ("RepShopBot", SHOP_TOKEN, 0))
        self.assertTrue(rep.hold_reason)
        terms = [issue.detail for issue in data.issues if issue.kind == "rep_terms" and issue.subject == str(REP)]
        self.assertTrue(any("۴۰,۰۰۰" in text and "۱۰۰,۰۰۰" in text for text in terms), terms)
        self.assertTrue(any("۱۲,۰۰۰" in text for text in terms), terms)
        self.assertEqual(data.users[REP].balance, 700000, "the money of the bot is not mixed into the wallet by itself")

    async def test_the_buyer_of_a_panel_admin_is_connected_by_hand(self) -> None:
        plan = await plan_of(read())
        self.assertEqual([rep.telegram_id for rep in plan.representatives], [REP])
        self.assertEqual([issue.subject for issue in plan.issues if issue.kind == "rep_has_admin"], [str(ADMIN_REP)])

    def test_the_bot_of_a_panel_admin_is_named_in_the_report(self) -> None:
        tables = ddbot_tables()
        tables["reseller_bot"] = [{**tables["reseller_bot"][0], "owner_id": ADMIN_REP, "credit": "0", "balance": "0", "discount": 0}]
        terms = [issue.detail for issue in read(tables).issues if issue.kind == "rep_terms" and issue.subject == str(ADMIN_REP)]
        self.assertTrue(any("@RepShopBot" in text for text in terms), terms)

    def test_a_second_bot_of_one_owner_and_a_bot_without_an_owner_are_listed(self) -> None:
        tables = ddbot_tables()
        first = tables["reseller_bot"][0]
        tables["reseller_bot"] += [{**first, "id": 6, "bot_username": "Second"}, {**first, "id": 7, "owner_id": 0, "bot_username": "Lost"}]
        data = read(tables)
        self.assertEqual(data.representatives[REP].bot_username, "RepShopBot")
        self.assertTrue(any("@Second" in issue.detail for issue in data.issues if issue.kind == "rep_terms"))
        self.assertIn("@Lost", details(data, "shop_without_owner"))


class SafetyTests(unittest.TestCase):
    def test_no_secret_reaches_the_report(self) -> None:
        text = issues_csv(read().issues)
        for secret in (SHOP_TOKEN, "admin-secret", "secret-serial", CARD):
            self.assertNotIn(secret, text)

    def test_every_listed_kind_has_a_title(self) -> None:
        self.assertEqual({issue.kind for issue in read().issues} - KINDS.keys(), set())

    def test_discounts_of_people_and_groups_are_listed(self) -> None:
        self.assertEqual(sorted(details(read(), "customer_discount")), [str(VIP_BUYER), "ویژه"])

    def test_a_dump_without_rows_or_with_few_tables_is_handled(self) -> None:
        empty = {table: [] for table in ddbot_tables()}
        with self.assertRaisesRegex(BundleError, NO_USERS):
            read(empty)
        data = read({**empty, "user": [user(1, 5)]})
        self.assertEqual((data.users[1].balance, data.services, data.orders), (5, [], []))


class ImportTests(PostgresTestCase):
    async def move(self, tables: dict[str, Any] | None = None, **choices: Any) -> MigrationPlan:
        plan = await plan_of(await asyncio.to_thread(read, tables), **choices)
        async with self.Session() as session:
            await write_plan(session, plan, phone_secret="s")
        return plan

    async def test_services_balances_history_and_codes_arrive_with_their_owner(self) -> None:
        await self.move()
        async with self.Session() as session:
            people = {row.telegram_id: row for row in (await session.scalars(select(BotUser))).all()}
            plans = {row.id: row for row in (await session.scalars(select(Plan))).all()}
            services = (await session.scalars(select(UserService))).all()
            self.assertEqual({(row.pg_username, row.bot_user_id, plans[row.plan_id].data_limit_gb if row.plan_id else None) for row in services}, {
                ("buyer_1", people[BUYER].id, 60.0), ("bulk_1", people[BUYER].id, 30.0), ("bulk_2", people[BUYER].id, 30.0),
                ("trial_1", people[VIP_BUYER].id, None), ("by_admin", people[VIP_BUYER].id, None)})
            self.assertEqual((people[BUYER].wallet_balance, people[DEBTOR].wallet_balance, people[REP].wallet_balance), (25000, 0, 700000))
            self.assertEqual((people[BUYER].full_name, people[BUYER].referred_by_id, people[BUYER].referral_code),
                             ("علی رضایی", people[OWNER].id, str(BUYER)))
            self.assertTrue(people[BLOCKED].is_blocked)
            orders = {row.note: row for row in (await session.scalars(select(Order))).all()}
            # Each order names the plan it bought, also when the service was renewed onto another or is gone.
            self.assertEqual([plans[orders[note].plan_id].data_limit_gb for note in
                              ("migrated:purchase:1", "migrated:renewal:2", "migrated:purchase:4")], [30.0, 60.0, 30.0])
            self.assertEqual(plans[orders["migrated:unpriced:service-6"].plan_id].name, MOVED_PLAN_NAME)
            self.assertEqual(orders["migrated:renewal:2"].created_at, datetime(2024, 4, 1, 6, 30, tzinfo=timezone.utc))
            topups = (await session.scalars(select(Payment.amount).where(Payment.is_wallet_topup.is_(True)))).all()
            self.assertEqual(sorted(topups), [50000, 90000, 100000])
            self.assertTrue(await bought_in_old_bot(session, people[BUYER].id, None))
            self.assertFalse(await bought_in_old_bot(session, people[OWNER].id, None))
            codes = (await session.scalars(select(ChargeCode))).all()
            self.assertEqual([code.is_active for code in codes], [False, False])
            self.assertEqual(len((await session.scalars(select(ChargeCodeUse))).all()), 2)
            self.assertEqual(sorted((await session.scalars(select(PlanCategory.name))).all()), ["اقتصادی / ماهانه", "تمدیدی"])

    async def test_a_representative_without_customers_in_the_file_is_never_approved_by_itself(self) -> None:
        await self.move(approve_representatives=True)
        async with self.Session() as session:
            application = await session.scalar(select(ResellerApplication))
            self.assertEqual(application.status, "awaiting_approval")
            self.assertIn("در این فایل نبود", application.note)
            self.assertIsNone(await session.scalar(select(Setting).where(Setting.key == APPROVE_KEY)))
            self.assertNotIn(SHOP_TOKEN, " ".join((await session.scalars(select(Setting.value))).all()))

    async def test_a_second_import_is_refused(self) -> None:
        await self.move()
        with self.assertRaises(MigrationRefused):
            await self.move()


if __name__ == "__main__":
    unittest.main()
