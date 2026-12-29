"""Moving another bot into an empty install: who owns what, exact balances, shop isolation, all or nothing."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.db.models import (
    BotUser,
    BotUserShop,
    ChargeCode,
    ChargeCodeUse,
    Order,
    Payment,
    Plan,
    ResellerApplication,
    ResellerPlan,
    Role,
    Setting,
    ShopCreditAccount,
    ShopWallet,
    TrialClaim,
    UserService,
    WalletTransaction,
)
from app.services.bot_migration.bundle import read_bundle
from app.services.bot_migration.panel_access import PanelAccessError, check_panel_access
from app.services.bot_migration.panel_snapshot import PanelReadError, PanelSnapshot, read_panel
from app.services.bot_migration.planning import Choices, MigrationPlan, build_plan
from app.services.bot_migration.report import issues_csv
from app.services.bot_migration.source_data import Issue, SourceData
from app.services.bot_migration.writer import MOVED_PLAN_NAME, MigrationRefused, _Writer, write_plan
from app.services.customer_orders import KIND_ADDON, KIND_RENEWAL, order_kind
from app.services.gift_codes import check_first_purchase
from app.services.moved_purchases import bought_in_old_bot
from app.services.wallet import OpeningBalance, set_opening_balances
from tests.bot_migration_support import (
    BUYER,
    CREDIT_REP,
    OWNER,
    PANEL_URL,
    REP,
    SHOP_BUYER,
    FakePanel,
    dump,
    mirza_tables,
    pasarguardbot_tables,
    write_mirza_archive,
)
from tests.postgres_support import PostgresTestCase

SECRET = "phone-hash-secret"


def source(tables: dict | None = None) -> SourceData:
    with tempfile.TemporaryDirectory() as folder:
        return read_bundle(write_mirza_archive(Path(folder) / "e.tar.gz", tables)).data


async def plan_for(data: SourceData, panel: FakePanel, choices: Choices | None = None) -> MigrationPlan:
    return build_plan(data, await read_panel(panel), choices or Choices(gb_price=2000), panel_url=PANEL_URL)


def kinds(plan: MigrationPlan) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for issue in plan.issues:
        found.setdefault(issue.kind, []).append(issue.subject)
    return found


class PlanningTests(unittest.IsolatedAsyncioTestCase):
    async def test_rows_that_lost_their_person_are_counted_not_dropped(self) -> None:
        tables = mirza_tables()
        tables["user"][1]["affiliates"] = "987654"
        tables["Payment_report"].append({**tables["Payment_report"][0], "id": 7, "id_user": 555555})
        tables["invoice"].append({**tables["invoice"][0], "id_invoice": "old", "time_sell": 1600000000})
        tables["invoice"].append({**tables["invoice"][0], "id_invoice": "rm", "username": "rm_1", "Status": "removebyadmin"})
        found = kinds(await plan_for(source(tables), FakePanel("buyer_1", "shop_1")))
        for kind in ("orphan_history", "lost_referrer", "merged_services", "removed_services"):
            with self.subTest(kind=kind):
                self.assertEqual(found.get(kind), ["1"])

    async def test_services_are_linked_by_name_and_the_rest_is_listed_with_a_reason(self) -> None:
        plan = await plan_for(source(), FakePanel("buyer_1", "shop_1", "stranger"))
        self.assertEqual([(s.source.ref, s.panel_user["id"], s.shop) for s in plan.services], [("inv1", 11, None), ("inv2", 12, REP)])
        self.assertEqual(kinds(plan)["not_on_panel"], ["gone_1", "trial_1"])
        self.assertEqual(kinds(plan)["other_panel"], ["other_1"])

    async def test_a_panel_user_with_two_owners_is_never_given_to_either(self) -> None:
        tables = mirza_tables()
        tables["invoice"].append({**tables["invoice"][0], "id_invoice": "dup", "id_user": OWNER, "username": "BUYER_1"})
        plan = await plan_for(source(tables), FakePanel("Buyer_1"))
        self.assertEqual(plan.services, [])
        self.assertEqual(kinds(plan)["two_owners"], ["Buyer_1"])

    async def test_names_that_differ_only_in_letter_case_are_different_people(self) -> None:
        plan = await plan_for(source(), FakePanel("BUYER_1", "Buyer_1", "Shop_1", "SHOP_1"))
        self.assertEqual([(s.source.ref, s.panel_user["id"]) for s in plan.services], [("inv1", 12)])
        self.assertIn("shop_1", kinds(plan)["not_on_panel"])

    async def test_a_reused_panel_id_does_not_link_another_customers_service(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "p.sql"
            path.write_text(dump(pasarguardbot_tables()), encoding="utf-8")
            data = read_bundle(path).data
        # Panel id 11 now belongs to somebody else; the service's own name is under another id.
        plan = await plan_for(data, FakePanel("somebody_else", "pg_1"))
        self.assertEqual([s.panel_user["id"] for s in plan.services], [12])

    async def test_a_panel_is_chosen_by_its_address_or_by_the_services_found_on_it(self) -> None:
        data, panel = source(), await read_panel(FakePanel("buyer_1", "shop_1", "gone_1"))
        by_address = build_plan(data, PanelSnapshot(), Choices(), panel_url="https://PANEL.example/")
        self.assertEqual({p.code: p.selected for p in by_address.panels}, {"p1": True, "p2": False})
        by_match = build_plan(data, panel, Choices(), panel_url="https://10.0.0.1")
        self.assertEqual({p.code: (p.found, p.services, p.selected) for p in by_match.panels}, {"p1": (3, 4, True), "p2": (0, 1, False)})

    def panels(self, tables: dict, panel: PanelSnapshot, url: str = "https://10.0.0.1", choices: Choices | None = None) -> dict:
        plan = build_plan(source(tables), panel, choices or Choices(), panel_url=url)
        return {p.code: (p.is_supported, p.selected) for p in plan.panels}

    async def test_a_panel_of_other_software_is_never_taken_even_with_the_same_names(self) -> None:
        panel = await read_panel(FakePanel("buyer_1", "shop_1", "other_1"))
        for kind in ("x-ui_single", "Manualsale", "WGDashboard", "remnawave"):
            tables = mirza_tables()
            tables["marzban_panel"][1]["type"] = kind
            with self.subTest(kind=kind):
                everything = Choices(panel_codes=frozenset({"p1", "p2"}))
                self.assertEqual(self.panels(tables, panel, choices=everything), {"p1": (True, True), "p2": (False, False)})
        plan = build_plan(source(), panel, Choices(), panel_url=PANEL_URL)
        self.assertNotIn("other_1", [s.source.username for s in plan.services])

    async def test_two_panels_of_one_host_are_told_apart_by_port_or_left_to_the_operator(self) -> None:
        panel = await read_panel(FakePanel("buyer_1", "shop_1", "gone_1", "other_1"))
        tables = mirza_tables()
        tables["marzban_panel"][1].update(type="pasarguard", url_panel="https://panel.example:9443")
        self.assertEqual(self.panels(tables, panel, "https://panel.example:9443")["p1"], (True, False))
        self.assertEqual({chosen for _, chosen in self.panels(tables, panel).values()}, {False}, "both fit, so nobody guesses")

    async def test_a_marzban_entry_counts_only_with_the_same_address(self) -> None:
        panel = await read_panel(FakePanel("buyer_1", "shop_1", "gone_1"))
        tables = mirza_tables()
        tables["marzban_panel"][0]["type"] = "marzban"
        self.assertEqual(self.panels(tables, panel)["p1"], (True, False))
        self.assertEqual(self.panels(tables, panel, PANEL_URL)["p1"], (True, True))

    async def test_an_account_that_cannot_see_every_user_is_refused(self) -> None:
        panel = FakePanel()
        everything = {"users": {"read": True, "update": {"scope": 2}, "create": True, "set_owner": True}, "admins": {"create": True}}
        cases = {
            "own users only": ({"users": {**everything["users"], "read": {"scope": 1}}}, False),
            "no grants": ({}, False),
            "enough without representatives": ({"users": {"read": True, "update": True, "create": {"scope": 1}}}, True),
        }
        for name, (permissions, is_allowed) in cases.items():
            panel.admin = {"username": "a", "role": {"id": 3, "permissions": permissions}}
            with self.subTest(name=name):
                if is_allowed:
                    await check_panel_access(panel, has_representatives=False)
                    with self.assertRaises(PanelAccessError):
                        await check_panel_access(panel, has_representatives=True)
                else:
                    with self.assertRaises(PanelAccessError):
                        await check_panel_access(panel, has_representatives=False)
        panel.admin = {"username": "a", "role": {"id": 3, "permissions": everything}}
        await check_panel_access(panel, has_representatives=True)

    async def test_the_import_waits_for_a_panel_and_a_price(self) -> None:
        plan = build_plan(source(), PanelSnapshot(), Choices(), panel_url="https://10.0.0.1")
        self.assertEqual(len(plan.blockers), 1)
        tables = mirza_tables()
        tables["botsaz"] = []
        self.assertTrue((await plan_for(source(tables), FakePanel(), Choices())).blockers)

    async def test_a_list_that_shrinks_while_it_is_read_is_read_again(self) -> None:
        panel = FakePanel("a", "b")
        short = {"users": panel.users[:1], "total": 2}
        with patch.object(panel, "get_users", AsyncMock(side_effect=[short, {"users": panel.users, "total": 2}])):
            self.assertEqual(sorted((await read_panel(panel)).by_id), [11, 12])
        with patch.object(panel, "get_users", AsyncMock(return_value=short)), self.assertRaises(PanelReadError):
            await read_panel(panel)

    def test_report_cells_cannot_run_as_spreadsheet_formulas(self) -> None:
        text = issues_csv([Issue("not_on_panel", '=HYPERLINK("http://x")', "ok")])
        self.assertIn("'=HYPERLINK", text)


class ImportTests(PostgresTestCase):
    async def import_all(self, data: SourceData | None = None, panel: FakePanel | None = None) -> MigrationPlan:
        plan = await plan_for(data or source(), panel or FakePanel("buyer_1", "shop_1"))
        async with self.Session() as session:
            await write_plan(session, plan, phone_secret=SECRET)
        return plan

    async def ids(self) -> dict[int, int]:
        async with self.Session() as session:
            return dict((await session.execute(select(BotUser.telegram_id, BotUser.id))).all())

    async def test_every_balance_arrives_once_in_the_right_purse_with_a_ledger_row(self) -> None:
        await self.import_all()
        ids = await self.ids()
        async with self.Session() as session:
            main = dict((await session.execute(select(BotUser.telegram_id, BotUser.wallet_balance))).all())
            shops = (await session.execute(select(ShopWallet.user_id, ShopWallet.reseller_id, ShopWallet.balance))).all()
            ledger = (await session.scalars(select(WalletTransaction))).all()
        # A customer's debt is not carried over; a representative's is.
        self.assertEqual(main, {OWNER: 1000, BUYER: 25000, REP: 700000, SHOP_BUYER: 0, CREDIT_REP: -30000, 1006: 0})
        self.assertEqual(list(shops), [(ids[SHOP_BUYER], ids[REP], 15000)])
        self.assertEqual(sum(row.amount for row in ledger), 1000 + 25000 + 700000 - 30000 + 15000)
        self.assertEqual({row.reseller_id for row in ledger if row.user_id == ids[SHOP_BUYER]}, {ids[REP]})

    async def test_people_keep_their_referrer_shop_block_and_trial(self) -> None:
        await self.import_all()
        ids = await self.ids()
        async with self.Session() as session:
            users = {u.telegram_id: u for u in (await session.scalars(select(BotUser))).all()}
            members = set((await session.execute(select(BotUserShop.bot_user_id, BotUserShop.shop_id))).all())
            trials = (await session.execute(select(TrialClaim.user_id, TrialClaim.shop_key))).all()
        self.assertEqual((users[BUYER].referred_by_id, users[BUYER].referral_code), (ids[OWNER], str(BUYER)))
        self.assertEqual((users[SHOP_BUYER].reseller_id, users[BUYER].reseller_id), (ids[REP], None))
        self.assertTrue(users[1006].is_blocked)
        self.assertEqual({role for role in (u.role for u in users.values())}, {Role.USER.value})
        self.assertIn((ids[SHOP_BUYER], ids[REP]), members)
        self.assertNotIn((ids[SHOP_BUYER], None), members)
        self.assertNotIn((ids[BUYER], ids[REP]), members)
        self.assertEqual(list(trials), [(ids[BUYER], "platform")])

    async def test_services_and_history_belong_to_the_shop_that_sold_them(self) -> None:
        await self.import_all()
        ids = await self.ids()
        async with self.Session() as session:
            services = {s.pg_username: s for s in (await session.scalars(select(UserService))).all()}
            orders = (await session.scalars(select(Order).order_by(Order.id))).all()
            topup = await session.scalar(select(Payment).where(Payment.is_wallet_topup.is_(True)))
            unpaid = await session.scalar(select(func.count(Payment.id)).where(Payment.status != "approved"))
        self.assertEqual((services["buyer_1"].bot_user_id, services["buyer_1"].shop_id), (ids[BUYER], None))
        self.assertEqual((services["shop_1"].bot_user_id, services["shop_1"].shop_id), (ids[SHOP_BUYER], ids[REP]))
        self.assertEqual(services["buyer_1"].subscription_token, "token11")
        self.assertTrue(services["buyer_1"].notified_expire and services["buyer_1"].notified_traffic)
        self.assertEqual({o.reseller_id for o in orders if o.user_id == ids[SHOP_BUYER]}, {ids[REP]})
        self.assertEqual([order_kind(o) for o in orders][-2:], [KIND_RENEWAL, KIND_ADDON])
        self.assertEqual((topup.amount, topup.user_id, unpaid), (124000, ids[BUYER], 0))

    async def test_plans_keep_the_old_group_and_a_plan_without_one_is_off(self) -> None:
        await self.import_all()
        async with self.Session() as session:
            plans = {p.name: p for p in (await session.scalars(select(Plan))).all()}
        self.assertEqual((plans["یک ماهه"].pg_group_ids, plans["یک ماهه"].is_active, plans["یک ماهه"].price), ("7", True, 50000))
        self.assertFalse(plans["بدون گروه"].is_active)

    async def test_a_service_goes_to_the_plan_with_its_volume_and_never_to_a_guess(self) -> None:
        tables = mirza_tables()
        month = tables["product"][0]
        tables["product"] += [
            {**month, "code_product": "a3", "Volume_constraint": 60, "price_product": 90000},
            {**month, "code_product": "a4", "name_product": "دیگر", "Volume_constraint": 70},
        ]
        order = {**tables["invoice"][0], "Volume": 60, "Service_time": 30, "price_product": 90000}
        tables["invoice"] = [
            order,
            {**order, "id_invoice": "inv7", "username": "renamed_1", "name_product": "نام قدیمی", "Volume": 70},
            {**order, "id_invoice": "inv8", "username": "lost_1", "name_product": "نام قدیمی", "Volume": 5},
            tables["invoice"][5],
        ]
        await self.import_all(source(tables), FakePanel("buyer_1", "renamed_1", "lost_1", "trial_1"))
        async with self.Session() as session:
            volumes = dict((await session.execute(
                select(UserService.pg_username, Plan.data_limit_gb).join(Plan, Plan.id == UserService.plan_id)
            )).all())
            moved = await session.scalar(select(Plan).where(Plan.name == MOVED_PLAN_NAME))
            ordered = set((await session.scalars(select(Order.plan_id))).all())
        self.assertEqual(volumes, {"buyer_1": 60, "renamed_1": 70, "lost_1": None}, "a test service has no plan")
        self.assertEqual((moved.is_active, moved.is_trial, moved.category_id), (False, False, None))
        self.assertIn(moved.id, ordered)
        self.assertNotIn(None, ordered)

    async def test_a_used_code_stays_used_and_a_limited_code_stays_limited(self) -> None:
        tables = mirza_tables()
        sale = {**tables["DiscountSell"][0], "useuser": 1, "type": "buy", "agent": "allusers", "code_panel": "/all"}
        tables["DiscountSell"] = [
            {**sale, "code_product": "a1"},
            {**sale, "codeDiscount": "gone", "code_product": "deleted"},
            {**sale, "codeDiscount": "reps", "code_product": "all", "agent": "n"},
            {**sale, "codeDiscount": "never", "code_product": "all", "limitDiscount": 0},
        ]
        tables["giftcodeconsumed"] = [{"id": 1, "code": "off20", "id_user": BUYER}, {"id": 2, "code": "gift10", "id_user": BUYER}]
        plan = await plan_for(source(tables), FakePanel("buyer_1", "shop_1"))
        async with self.Session() as session:
            result = await write_plan(session, plan, phone_secret=SECRET)
        ids = await self.ids()
        async with self.Session() as session:
            code = await session.scalar(select(ChargeCode).where(ChargeCode.code == "OFF20"))
            plan_id = await session.scalar(select(Plan.id).where(Plan.name == "یک ماهه"))
            uses = (await session.execute(select(ChargeCodeUse.user_id, ChargeCodeUse.status))).all()
        self.assertEqual((code.plan_ids, code.max_uses_per_user, code.purchase_types), (str(plan_id), 1, "new"))
        self.assertEqual([tuple(use) for use in uses], [(ids[BUYER], "consumed")] * 2)
        self.assertEqual({issue.subject for issue in result.issues if issue.kind == "code_skipped"}, {"gone", "reps", "never"})

    async def test_a_refunded_order_is_cancelled_and_brings_no_payment(self) -> None:
        tables = mirza_tables()
        tables["invoice"] = [{**tables["invoice"][0], "Status": "refunded"}]
        tables["service_other"] = []
        await self.import_all(source(tables), FakePanel("buyer_1"))
        async with self.Session() as session:
            order = await session.scalar(select(Order))
            sales = await session.scalar(select(func.count(Payment.id)).where(Payment.is_wallet_topup.is_(False)))
        self.assertEqual((order.status, order.amount, sales), ("cancelled", 50000, 0))

    async def test_an_old_customer_of_unknown_price_has_no_first_purchase_left(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "p.sql"
            path.write_text(dump(pasarguardbot_tables()), encoding="utf-8")
            data = read_bundle(path).data
        await self.import_all(data, FakePanel("pg_1", "x"))
        buyer = (await self.ids())[BUYER]
        async with self.Session() as session:
            code = ChargeCode(code="FIRST", kind="discount", percent=10, first_purchase_only=True)
            order = Order(user_id=buyer, amount=1000, status="pending")
            session.add_all([code, order])
            await session.flush()
            self.assertTrue(await bought_in_old_bot(session, buyer, None))
            with self.assertRaises(ValueError):
                await check_first_purchase(session, code, order)

    async def test_two_wrong_wallets_that_cancel_out_stop_the_import(self) -> None:
        async def swapped(session, rows, reason) -> None:
            first, second, *rest = [row for row in rows if row.shop_id is None and row.amount > 0]
            swap = [replace(first, amount=second.amount), replace(second, amount=first.amount)]
            await set_opening_balances(session, [*swap, *rest, *(r for r in rows if r.shop_id is not None or r.amount < 0)], reason)

        with patch("app.services.bot_migration.writer.set_opening_balances", swapped), self.assertRaises(MigrationRefused):
            await self.import_all()
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(BotUser.id))), 0)

    async def test_representatives_wait_for_approval_with_their_rate_and_credit(self) -> None:
        plan = await self.import_all()
        ids = await self.ids()
        async with self.Session() as session:
            rows = (await session.execute(
                select(ResellerApplication.user_id, ResellerApplication.status, ResellerPlan.price_per_gb, ResellerPlan.price)
                .join(ResellerPlan, ResellerPlan.id == ResellerApplication.plan_id)
            )).all()
            credit = dict((await session.execute(select(ShopCreditAccount.shop_id, ShopCreditAccount.credit_limit))).all())
            handover = json.loads(await session.scalar(select(Setting.value).where(Setting.key == "bot_migration_handover")))
        self.assertEqual(set(rows), {(ids[REP], "awaiting_approval", 2500, 0), (ids[CREDIT_REP], "awaiting_approval", 2000, 0)})
        self.assertEqual(credit, {ids[CREDIT_REP]: 100000})
        self.assertEqual(handover, {str(ids[REP]): [12]})
        self.assertEqual(plan.blockers, [])

    async def test_codes_and_cards_arrive_switched_off(self) -> None:
        await self.import_all()
        async with self.Session() as session:
            codes = {c.code: c for c in (await session.scalars(select(ChargeCode))).all()}
            cards = json.loads(await session.scalar(select(Setting.value).where(Setting.key == "payment_cards")))
        self.assertEqual({c.is_active for c in codes.values()}, {False})
        self.assertEqual({key: (c.max_uses, c.used_count) for key, c in codes.items()}, {"GIFT10": (5, 2), "OFF20": (10, 0)})
        self.assertEqual((codes["OFF20"].purchase_types, codes["OFF20"].first_purchase_only), ("new,renew", True))
        self.assertEqual([card["enabled"] for card in cards], [False])

    async def test_a_second_import_is_refused_and_changes_nothing(self) -> None:
        await self.import_all()
        with self.assertRaises(MigrationRefused):
            await self.import_all()
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.sum(WalletTransaction.amount))), 711000)

    async def test_two_imports_at_the_same_moment_bring_the_data_in_once(self) -> None:
        results = await asyncio.gather(self.import_all(), self.import_all(), return_exceptions=True)
        self.assertEqual(sorted(type(r).__name__ for r in results), ["MigrationPlan", "MigrationRefused"])
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(BotUser.id))), 6)

    async def test_an_install_with_customers_is_refused(self) -> None:
        async with self.Session() as session:
            session.add(BotUser(telegram_id=5, referral_code=str(5), role=Role.USER.value))
            await session.commit()
        with self.assertRaises(MigrationRefused):
            await self.import_all()

    async def test_the_operators_own_account_is_reused(self) -> None:
        async with self.Session() as session:
            admin = BotUser(telegram_id=OWNER, referral_code="ADMIN123", role=Role.ADMIN.value)
            session.add_all([admin, BotUser(telegram_id=77, referral_code=str(77), role=Role.ADMIN.value)])
            await session.flush()
            session.add(BotUserShop(bot_user_id=admin.id, shop_id=None))
            await session.commit()
        await self.import_all()
        async with self.Session() as session:
            row = await session.scalar(select(BotUser).where(BotUser.telegram_id == OWNER))
        self.assertEqual((row.role, row.wallet_balance), (Role.ADMIN.value, 1000))
        self.assertEqual(row.referral_code, str(OWNER), "links shared from the old bot name the administrator too")

    async def test_a_failure_in_the_last_step_leaves_the_install_empty(self) -> None:
        with patch.object(_Writer, "verify", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            await self.import_all()
        async with self.Session() as session:
            for model in (BotUser, UserService, Order, Payment, ShopWallet, WalletTransaction, Setting):
                with self.subTest(model=model.__name__):
                    self.assertEqual(await session.scalar(select(func.count()).select_from(model)), 0)

    async def test_a_sum_that_does_not_match_rolls_everything_back(self) -> None:
        async def lose_one(writer: _Writer) -> None:
            writer.plan.balances.pop((BUYER, None))
            await original(writer)
            writer.plan.balances[(BUYER, None)] = 25000

        original = _Writer.balances
        with patch.object(_Writer, "balances", lose_one), self.assertRaises(MigrationRefused):
            await self.import_all()
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count(BotUser.id))), 0)

    async def test_an_opening_balance_never_lands_on_a_wallet_with_money(self) -> None:
        async with self.Session() as session:
            user = BotUser(telegram_id=9, referral_code=str(9), wallet_balance=10)
            session.add(user)
            await session.commit()
            with self.assertRaises(ValueError):
                await set_opening_balances(session, [OpeningBalance(user.id, None, 500)], "x")

    async def test_impossible_values_are_reported_not_stored(self) -> None:
        tables = mirza_tables()
        tables["user"].append({**tables["user"][0], "id": 1010, "Balance": 99999999999, "username": None})
        tables["user"].append({**tables["user"][0], "id": "abc"})
        plan = await self.import_all(source(tables))
        self.assertEqual((kinds(plan)["bad_balance"], kinds(plan)["bad_user"]), (["1010"], ["abc"]))
        self.assertEqual((await self.ids()).keys(), {OWNER, BUYER, REP, SHOP_BUYER, CREDIT_REP, 1006, 1010})


if __name__ == "__main__":
    unittest.main()
