"""Reading another bot's export: its SQL text, the three bots' tables, and files that must be refused."""

from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.services.bot_migration.bundle import BundleError, read_bundle
from app.services.bot_migration.mysql_dump import DumpError, read_tables
from app.services.bot_migration.panel_snapshot import PanelSnapshot
from app.services.bot_migration.planning import Choices, build_plan
from app.services.bot_migration.report import group_issues
from app.services.bot_migration.shop_files import missing_shops
from app.services.bot_migration.source_data import SourceData
from tests.bot_migration_support import (
    BUYER,
    CREDIT_REP,
    MAIN_TOKEN,
    OWNER,
    REP,
    SHOP_BUYER,
    dump,
    mirza_tables,
    pasarguardbot_tables,
    write_mirza_archive,
    write_zip,
)

WANTED = {"t": {"a", "b"}}


def read(text: str) -> list[dict[str, str | None]]:
    return read_tables(io.StringIO(text), WANTED).get("t", [])


class DumpReaderTests(unittest.TestCase):
    def test_quotes_escapes_and_separators_inside_text_do_not_cut_a_row(self) -> None:
        rows = read(r"""INSERT INTO `t` (`a`,`b`) VALUES (1,'it\'s; a ''quote''),(2'),(NULL,0x6162),(-2.5,'x\\');""")
        self.assertEqual(rows, [{"a": "1", "b": "it's; a 'quote'),(2"}, {"a": None, "b": "ab"}, {"a": "-2.5", "b": "x\\"}])

    def test_rows_without_column_names_follow_the_table_structure(self) -> None:
        text = "CREATE TABLE `t` (\n  `b` int(11) NOT NULL,\n  `skip` text,\n  `a` text,\n  PRIMARY KEY (`b`)\n);\nINSERT INTO `t` VALUES (1,'s','x');"
        self.assertEqual(read(text), [{"b": "1", "a": "x"}])

    def test_a_statement_longer_than_one_read_is_kept_whole(self) -> None:
        long = "x" * 3_000_000
        self.assertEqual(read(f"INSERT INTO t (a,b) VALUES (1,'{long}');\n")[0]["b"], long)

    def test_a_dump_that_stops_in_the_middle_is_refused(self) -> None:
        for text in ("INSERT INTO `t` (`a`,`b`) VALUES (1,'x'),(2,'y", "INSERT INTO `t` (`a`,`b`) VALUES (1,'x'),(2"):
            with self.subTest(text=text), self.assertRaises(DumpError):
                read(text)


class BundleTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_a_mirza_export_gives_people_balances_services_and_representatives(self) -> None:
        bundle = read_bundle(write_mirza_archive(self.folder / "e.tar.gz"))
        data = bundle.data
        self.assertEqual(data.kind, "mirza")
        self.assertEqual((bundle.identity.token, bundle.identity.username, bundle.identity.admin_ids), (MAIN_TOKEN, "OldShopBot", [OWNER]))
        self.assertEqual({tid: user.balance for tid, user in data.users.items()},
                         {OWNER: 1000, BUYER: 25000, REP: 700000, SHOP_BUYER: 0, CREDIT_REP: -30000, 1006: -500})
        self.assertEqual(data.users[BUYER].referrer_id, OWNER)
        self.assertTrue(data.users[BUYER].trial_used)
        self.assertEqual(data.users[1006].block_reason, "اسپم' <b>")
        self.assertEqual([s.username for s in data.services], ["Buyer_1", "shop_1", "gone_1", "other_1", "trial_1"])
        self.assertEqual(data.services[1].shop_owner_id, REP)
        self.assertEqual(sorted(o.kind for o in data.orders), ["addon", *["purchase"] * 4, "renewal"])
        # The old bot writes Tehran time.
        self.assertEqual(data.topups[0].at, datetime(2024, 3, 1, 6, 30, tzinfo=timezone.utc))
        self.assertEqual(data.representatives[REP].shop_balances, {SHOP_BUYER: 15000})
        self.assertEqual(data.representatives[REP].gb_price, 2500)
        self.assertEqual(data.representatives[CREDIT_REP].credit_limit, 100000)
        self.assertEqual([issue.kind for issue in data.issues], ["pending_payment", "unpaid_orders"])

    def test_the_wallets_of_a_representative_bot_are_reported_when_the_file_lacks_them(self) -> None:
        data = self.read_sql(mirza_tables())
        self.assertEqual([shop["id"] for shop in missing_shops(data)], [REP])
        plan = build_plan(data, PanelSnapshot(), Choices())
        self.assertIn("shop_balances_missing", [issue.kind for issue in plan.issues])

    def test_faoxima_is_recognised_by_its_ledgers_and_read_from_its_backup(self) -> None:
        text = dump({**mirza_tables(), "wallet_ledger": [{"id": 1}]})
        path = write_zip(self.folder / "f.zip", {"backup.sql": text, ".env": f"TELEGRAM_BOT_TOKEN={MAIN_TOKEN}\nTELEGRAM_ADMIN_ID={OWNER}\n"})
        bundle = read_bundle(path)
        self.assertEqual((bundle.data.kind, len(bundle.data.users), bundle.identity.token), ("faoxima", 6, MAIN_TOKEN))

    def test_a_pasarguardbot_backup_gives_panel_ids_and_representatives(self) -> None:
        path = write_zip(self.folder / "p.zip", {"database.sql": dump(pasarguardbot_tables()), ".env": f"BOT_TOKEN='{MAIN_TOKEN}'\nADMIN_ID=1,2\n"})
        bundle = read_bundle(path)
        data = bundle.data
        self.assertEqual((data.kind, bundle.identity.admin_ids), ("pasarguardbot", [1, 2]))
        self.assertEqual((data.services[0].panel_user_id, data.users[BUYER].balance), (11, 40000))
        self.assertEqual((data.representatives[REP].gb_price, data.representatives[REP].panel_users), (1800, [("5", 12)]))
        self.assertEqual(data.representatives[1009].panel_admins, ["rep_admin"])
        self.assertEqual(data.plans[0].name, "۲۰ گیگ ۳۰ روزه")

    def read_sql(self, tables: dict) -> SourceData:
        path = self.folder / "tables.sql"
        path.write_text(dump(tables), encoding="utf-8")
        return read_bundle(path).data

    def test_every_mirza_payment_is_moved_or_listed(self) -> None:
        tables = {**mirza_tables(), "wallet_ledger": [{"id": 1}]}
        paid = tables["Payment_report"][0]
        waiting = ("waiting", "pending", "AwaitingHash", "processing", "reconciling", "manual_review", "ManualPending")
        failed = ("Unpaid", "reject", "expire", "cancelled")
        statuses = [*waiting, *failed, "something_new"]
        tables["Payment_report"] = [
            paid, {**paid, "id": 50, "Payment_Method": "low balance by admin"}, {**paid, "id": 51, "id_user": "x"},
            *({**paid, "id": index, "id_order": f"o{index}", "payment_Status": status} for index, status in enumerate(statuses, start=60)),
        ]
        data = self.read_sql(tables)
        counts = {group.kind: group.count for group in group_issues(data.issues)}
        self.assertEqual(len(data.topups), 1)
        self.assertEqual(
            {kind: counts[kind] for kind in ("pending_payment", "failed_payments", "unknown_status", "admin_adjustments", "orphan_history")},
            {"pending_payment": 7, "failed_payments": 4, "unknown_status": 1, "admin_adjustments": 1, "orphan_history": 1},
        )

    def test_mirza_orders_that_were_never_settled_are_listed(self) -> None:
        tables = mirza_tables()
        order = tables["invoice"][0]
        tables["invoice"] = [
            order, {**order, "id_invoice": "r1", "username": "refund_1", "Status": "nm_refund_pending"},
            {**order, "id_invoice": "n1", "username": "new_1", "Status": "brand_new"},
            {**order, "id_invoice": "b1", "username": ""}, {**order, "id_invoice": "u1", "Status": "Unpaid"},
        ]
        tables["service_other"].append({**tables["service_other"][0], "id": 9, "type": "change_location"})
        tables["cancel_service"] = [{"id_user": BUYER, "username": "Buyer_1", "status": "waiting"},
                                    {"id_user": BUYER, "username": "done_1", "status": "accept"}]
        tables["queued_renewal"] = [{"id": 1, "id_user": BUYER, "username": "Buyer_1", "price": 40000, "status": "pending"},
                                    {"id": 2, "id_user": BUYER, "username": "Buyer_1", "price": 40000, "status": "applied"}]
        data = self.read_sql(tables)
        counts = {group.kind: group.count for group in group_issues(data.issues)}
        self.assertEqual([service.username for service in data.services], ["Buyer_1", "refund_1", "new_1"])
        self.assertEqual([order.is_refunded for order in data.orders if order.kind == "purchase"], [False] * 3)
        for kind in ("order_in_doubt", "unknown_status", "bad_service", "unpaid_orders", "service_events", "open_request", "queued_renewal"):
            with self.subTest(kind=kind):
                self.assertEqual(counts.get(kind), 1)

    def test_a_representative_the_old_bot_stopped_is_marked(self) -> None:
        tables = mirza_tables()
        for user, expire in ((tables["user"][2], 1700000000), (tables["user"][4], 4000000000)):
            user["expire"] = expire
        tables["user"][0]["expire"] = None
        reps = self.read_sql(tables).representatives
        self.assertTrue(reps[REP].hold_reason)
        self.assertEqual((reps[CREDIT_REP].hold_reason, reps[CREDIT_REP].expires_at is None), ("", True), "an absurd date is none")
        self.assertNotIn(reps[REP].bot_token, repr(reps[REP]))
        for status, is_held in (("active", False), ("frozen", True), ("suspended", True), ("odd", True)):
            old = pasarguardbot_tables()
            old["bot_resellers"][0]["status"] = status
            with self.subTest(status=status):
                self.assertEqual(bool(self.read_sql(old).representatives[REP].hold_reason), is_held)

    def test_a_refunded_order_is_kept_but_is_no_sale(self) -> None:
        tables = mirza_tables()
        tables["invoice"] = [{**tables["invoice"][0], "Status": "refunded"}]
        self.assertTrue(self.read_sql(tables).orders[0].is_refunded)

    def test_payments_keep_how_they_were_paid_and_a_gift_of_the_admin_is_none(self) -> None:
        tables = mirza_tables()
        paid = tables["Payment_report"][0]
        names = ("cart to cart", "Star Telegram", "plisio", "zarinpal", "Currency Rial 2", "add balance by admin")
        tables["Payment_report"] = [{**paid, "id": i, "id_order": f"o{i}", "Payment_Method": name} for i, name in enumerate(names)]
        self.assertEqual([top.method for top in self.read_sql(tables).topups], ["card", "stars", "crypto", "psp", "psp"])

    def test_nobody_with_no_test_left_gets_a_new_one(self) -> None:
        tables = mirza_tables()
        for user in tables["user"]:
            user["limit_usertest"] = 0 if user["id"] in {REP, OWNER} else 1
        users = self.read_sql(tables).users
        self.assertEqual({tid for tid, user in users.items() if user.trial_used}, {REP, OWNER, BUYER})
        for user in tables["user"]:
            user["limit_usertest"] = 0
        self.assertEqual({tid for tid, user in self.read_sql(tables).users.items() if user.trial_used}, {BUYER})

    def test_pasarguardbot_sales_come_from_its_ledger(self) -> None:
        tables = pasarguardbot_tables()
        service = tables["services"][0]
        tables["services"] = [service, {**service, "code": 2, "username": "old_1", "panel_userid": 13}]
        entry = {"user_id": BUYER, "ref_id": "PG_1", "created_at": 1710000000}
        rows = [("purchase", -60000), ("renew", -50000), ("refund", 50000), ("extra_volume", -9000), ("gift_code", 5000),
                ("topup_card", 60000), ("reseller_billing", -700)]
        tables["wallet_ledger"] = [{"id": i, "reason": reason, "delta": delta, **entry} for i, (reason, delta) in enumerate(rows, 1)]
        data = self.read_sql(tables)
        self.assertEqual([(o.kind, o.amount, o.service_ref) for o in data.orders],
                         [("purchase", 60000, "1"), ("addon", 9000, "1"), ("unpriced", 0, "2")])
        counts = {group.kind: group.count for group in group_issues(data.issues)}
        for kind in ("refunded_orders", "admin_adjustments", "rep_charges", "unpriced_orders"):
            with self.subTest(kind=kind):
                self.assertEqual(counts.get(kind), 1)

    def test_every_way_of_paying_in_pasarguardbot_is_moved_or_listed(self) -> None:
        tables = pasarguardbot_tables()
        online = {"user_id": BUYER, "amount": 70000, "created_at": 1705000000, "paid_at": 1705000100}
        tables["transactions"].append({**tables["transactions"][0], "id": 10, "status": "needs_fix"})
        tables["cryptopayments"] = [
            {"order_id": 1, "user_id": BUYER, "amount_irt": 90000, "status": "Paid", "createtime": 1705000000, "paytime": 1705000100},
            {"order_id": 2, "user_id": BUYER, "amount_irt": 90000, "status": "Pending", "createtime": 1705000000, "paytime": None},
        ]
        tables["stars_transactions"] = [{"id": 1, "status": "approved", **online}]
        tables["tonpays_invoices"] = [{"id": 1, "status": "completed", **online}, {"id": 2, "status": "need_action", **online}]
        tables["ir_gateway_payments"] = [
            {"id": 1, "status": "completed", "sandbox": 0, **online}, {"id": 2, "status": "completed", "sandbox": 1, **online},
            {"id": 3, "status": "canceled", "sandbox": 0, **online},
        ]
        # A paid automatic card payment is in ``transactions`` too, so it must not count twice.
        tables["auto_cart"] = [{"code": 1, "id": BUYER, "first_amount": 60000, "status": 1}, {"code": 2, "id": BUYER, "first_amount": 1, "status": 0}]
        tables["referral_rewards"] = [
            {"referrer_id": OWNER, "reward_amount": 3000, "status": "available"},
            {"referrer_id": OWNER, "reward_amount": 2000, "status": "requested"},
            {"referrer_id": OWNER, "reward_amount": 9000, "status": "paid"},
        ]
        data = self.read_sql(tables)
        counts = {group.kind: group.count for group in group_issues(data.issues)}
        self.assertEqual([top.ref for top in data.topups], ["9", "crypto-1", "stars-1", "tonpays-1", "gateway-1"])
        self.assertEqual(
            counts, {"pending_payment": 2, "open_invoices": 2, "test_payments": 1, "failed_payments": 1, "referral_income": 1,
                     "unpriced_orders": 1})
        (income,) = [issue for issue in data.issues if issue.kind == "referral_income"]
        self.assertIn("۵,۰۰۰", income.detail)

    def test_a_counted_line_shows_how_many_rows_it_stands_for(self) -> None:
        tables = {**mirza_tables(), "support_message": [{"Tracking": n, "status": "Unseen"} for n in range(3)]}
        groups = {group.kind: group for group in group_issues(self.read_sql(tables).issues)}
        self.assertEqual(groups["open_tickets"].count, 3)
        self.assertTrue(groups["open_tickets"].example)

    def test_only_a_file_of_the_export_command_says_if_the_bot_was_stopped(self) -> None:
        for note, expected in (({"bot_stopped": True}, True), ({"bot_stopped": False}, False), ({"bot_stopped": "yes"}, None), ({}, None)):
            path = write_zip(self.folder / "n.zip", {"database.sql": dump(mirza_tables()), "pgclock_source.json": json.dumps(note)})
            with self.subTest(note=note):
                self.assertIs(read_bundle(path).export.is_bot_stopped, expected)

    def test_faoxima_plans_name_several_panels_customers_and_devices(self) -> None:
        tables = {**mirza_tables(), "wallet_ledger": [{"id": 1}]}
        plan = {**tables["product"][0], "hwid_limit": 2, "hide_panel": "[]"}
        tables["product"] = [
            {**plan, "Location": "آلمان,هلند", "agent": "f,n", "category": "الف,ب"},
            {**plan, "Location": "/all", "hide_panel": '["هلند"]'},
            {**plan, "agent": "n,n2"},
        ]
        several, hidden, representatives = self.read_sql(tables).plans
        self.assertEqual((several.panel_codes, several.categories, several.device_limit), ({"p1", "p2"}, ("الف", "ب"), 2))
        self.assertFalse(several.is_for_representatives)
        self.assertEqual(hidden.panel_codes, {"p1"})
        self.assertEqual((representatives.is_for_representatives, representatives.categories), (True, ()))

    def test_the_volume_of_a_test_service_is_in_megabytes(self) -> None:
        tables = mirza_tables()
        order = {**tables["invoice"][0], "Service_time": 1}
        tables["invoice"] = [
            {**order, "Volume": 30, "Volume_unit": "GB"},
            {**order, "id_invoice": "t", "name_product": "سرویس تست", "Volume": 512, "Volume_unit": "MB"},
        ]
        self.assertEqual([(s.volume_gb, s.duration_days) for s in self.read_sql(tables).services], [(30, 1), (0.5, 1)])

    def test_a_zero_limit_means_no_limit_only_in_faoxima(self) -> None:
        tables = mirza_tables()
        tables["Discount"][0]["limituse"] = 0
        mirza = self.read_sql(tables)
        self.assertEqual([code.code for code in mirza.codes], ["off20"])
        self.assertIn("code_skipped", [issue.kind for issue in mirza.issues])
        gift = self.read_sql({**tables, "wallet_ledger": [{"id": 1}]}).codes[0]
        self.assertEqual((gift.code, gift.max_uses), ("gift10", None))

    def test_faoxima_codes_this_panel_cannot_keep_are_listed(self) -> None:
        tables = {**mirza_tables(), "wallet_ledger": [{"id": 1}], "Discount": []}
        sale = {**tables["DiscountSell"][0], "value_type": "percent", "target_user": None, "status": "active", "section": "all"}
        tables["DiscountSell"] = [
            {**sale, "codeDiscount": "keep", "section": "buy,time"}, {**sale, "codeDiscount": "free", "value_type": "free"},
            {**sale, "codeDiscount": "amount", "value_type": "amount", "price": 5000}, {**sale, "codeDiscount": "own", "target_user": BUYER},
            {**sale, "codeDiscount": "off", "status": "disabled"}, {**sale, "codeDiscount": "charge", "section": "charge"},
        ]
        use = {"id": 1, "code": "keep", "id_user": BUYER, "kind": "sell", "consumed_at": 1710000000, "released": 0}
        tables["Giftcodeconsumed"] = [use, {**use, "id": 2, "released": 1}, {**use, "id": 3, "kind": "gift"}]
        data = self.read_sql(tables)
        keep, free = data.codes
        self.assertEqual((keep.purchase_types, len(keep.uses), free.percent), ({"new", "duration"}, 1, 100))
        skipped = {issue.subject for issue in data.issues if issue.kind == "code_skipped"}
        self.assertEqual(skipped, {"amount", "own", "off", "charge"})

    def test_a_pasarguardbot_code_keeps_its_limits_and_uses(self) -> None:
        tables = pasarguardbot_tables()
        code = {"id": 4, "code": "spring", "discount_percentage": 10, "expiration_date": None, "usage_limit": 5, "times_used": 2,
                "user_id": None, "is_public": 1, "per_user_limit": 2}
        tables["discount_codes"] = [code, {**code, "id": 5, "code": "mine", "user_id": BUYER}]
        tables["discount_code_uses"] = [{"id": 1, "code_id": 4, "user_id": BUYER, "times_used": 2}]
        tables["services"][0].update(package_size=20 * 1024**3, period_start=1710000000, expiration_time=1710000000 + 30 * 86400)
        data = self.read_sql(tables)
        [moved] = data.codes
        self.assertEqual((moved.max_uses, moved.max_uses_per_user, [tid for tid, _ in moved.uses]), (5, 2, [BUYER, BUYER]))
        self.assertEqual([issue.subject for issue in data.issues if issue.kind == "personal_code"], ["mine"])
        self.assertEqual((data.services[0].volume_gb, data.services[0].duration_days), (20, 30))

    def test_the_kind_of_a_pasarguardbot_panel_is_read(self) -> None:
        tables = pasarguardbot_tables()
        self.assertEqual(self.read_sql(tables).panels[0].kind, "pasarguard")
        tables["panels"][0]["panel_type"] = "xui"
        self.assertEqual(self.read_sql(tables).panels[0].kind, "xui")

    def test_a_packed_sql_file_is_read(self) -> None:
        path = self.folder / "db.sql.gz"
        path.write_bytes(gzip.compress(dump(mirza_tables()).encode()))
        self.assertEqual(len(read_bundle(path).data.users), 6)

    def test_a_digit_like_sign_in_an_id_is_reported_not_a_crash(self) -> None:
        tables = mirza_tables()
        tables["user"].append({**tables["user"][0], "id": "12²"})
        path = self.folder / "odd.sql"
        path.write_text(dump(tables), encoding="utf-8")
        data = read_bundle(path).data
        self.assertEqual((len(data.users), [i.subject for i in data.issues if i.kind == "bad_user"]), (6, ["12²"]))

    def test_files_that_are_not_an_export_are_refused_with_a_message(self) -> None:
        broken = write_mirza_archive(self.folder / "cut.tar.gz").read_bytes()[:-400]
        cases = {
            "text.sql": b"hello", "empty.sql": b"", "cut.tar.gz": broken, "other.sql": dump({"wp_posts": [{"id": 1}]}).encode(),
        }
        for name, raw in cases.items():
            path = self.folder / f"case-{name}"
            path.write_bytes(raw)
            with self.subTest(name=name), self.assertRaises(BundleError) as caught:
                read_bundle(path)
            self.assertNotIn(str(self.folder), str(caught.exception))
        with self.assertRaises(BundleError):
            read_bundle(write_zip(self.folder / "no-sql.zip", {"a.txt": "x"}))


if __name__ == "__main__":
    unittest.main()
