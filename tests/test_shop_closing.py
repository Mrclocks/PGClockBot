"""Removing a representative loses nothing of its customers: panel user, service, open work or wallet."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select, update

from app.db.models import (
    AccountHold,
    Base,
    BotUser,
    BotUserShop,
    CashbackGrant,
    Order,
    PaygPanelSnapshot,
    Payment,
    PgAdminSubscription,
    Plan,
    ResellerPlan,
    ResellerProfile,
    ServiceAutomation,
    Setting,
    ShopWallet,
    Ticket,
    UserService,
    VolumeHold,
    WalletTransaction,
)
from app.services import shop_closing_rows as rows
from app.services.billing import GB, is_receiving_customers
from app.services.pasarguard import PasarGuardError
from app.services.pg_admin_subscription import _carried_after_renewal, _extend_period
from app.services.representative_shares import total_of
from app.services.resellers import revoke_reseller
from app.services.shop_closing import assert_may_close, handed_over_note, put_back_abandoned
from app.services.shop_closing_errors import CLOSING_KEY, ShopNotClosed
from app.services.users import delete_bot_user
from app.services.wallet import credit_wallet, get_wallet_balance
from tests.fake_family_panel import FakeFamilyPanel
from tests.postgres_support import PostgresTestCase
from tests.representative_family import Member, add_member

ALLOW_CHECK = "app.services.resellers.assert_platform_may_delete_pg_admins"
SHOP_COLUMN_HINTS = ("shop", "reseller")


def _names_a_shop(table: object) -> bool:
    return any(
        any(hint in column.name for hint in SHOP_COLUMN_HINTS) or column.name in ("pg_username", "pg_admin_username")
        for column in table.columns
    )


def test_every_table_that_names_a_shop_has_a_declared_fate() -> None:
    declared = [set(rows.FOLLOWS_CUSTOMER), set(rows.MOVED_BY_RULE), set(rows.ENDS_WITH_REPRESENTATIVE), set(rows.STAYS_WITH_SHOP)]
    known = set().union(*declared)
    assert len(known) == sum(map(len, declared)), "a table has two fates"
    shop_tables = {table.name for table in Base.metadata.tables.values() if _names_a_shop(table)}
    assert shop_tables - known == set(), "say in shop_closing_rows.py what happens to these when a shop is closed"
    assert known - set(Base.metadata.tables) == set()


class ClosingCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakeFamilyPanel()
        for patcher in (patch("app.services.pasarguard.get_pg", return_value=self.panel), patch(ALLOW_CHECK, AsyncMock())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.rep = await self.representative("rep")

    async def representative(self, name: str, **options: object) -> Member:
        async with self.Session() as session:
            member = await add_member(session, name, **options)
            await session.commit()
        self.panel.add(name, gb=100)
        return member

    async def customer(self, shop: Member, user_id: int, *, balance: int = 0, status: str = "active") -> int:
        """A customer of the shop with one service (panel id = the customer's id); the service's id."""
        async with self.Session() as session:
            user = BotUser(id=user_id, telegram_id=user_id, referral_code=f"c{user_id}", reseller_id=shop.shop_id)
            session.add(user)
            await session.flush()
            session.add(BotUserShop(bot_user_id=user_id, shop_id=shop.shop_id))
            service = UserService(
                bot_user_id=user_id, shop_id=shop.shop_id, pg_user_id=user_id, pg_username=f"u{user_id}",
                quota_data_limit_bytes=10 * GB,
            )
            session.add(service)
            await session.commit()
            if balance:
                await credit_wallet(session, user, balance, "top-up", shop_id=shop.shop_id)
            service_id = int(service.id)
        self.panel.add_customer(shop.pg_username, user_id, gb=10, used_gb=4, status=status)
        return service_id

    async def close(self, member: Member) -> dict:
        async with self.Session() as session:
            return await revoke_reseller(session, member.shop_id, reason="test")

    async def add(self, *items: object) -> None:
        async with self.Session() as session:
            session.add_all(items)
            await session.commit()

    async def one(self, model: type, key: int) -> object:
        async with self.Session() as session:
            return await session.get(model, key)

    async def all_money(self) -> int:
        async with self.Session() as session:
            platform = await session.scalar(select(func.coalesce(func.sum(BotUser.wallet_balance), 0)))
            shops = await session.scalar(select(func.coalesce(func.sum(ShopWallet.balance), 0)))
            return int(platform) + int(shops)

    async def assert_shop_is_as_before(self, member: Member, *, status: str = "active", gb: int = 100) -> None:
        profile = await self.one(ResellerProfile, member.profile_id)
        assert profile is not None and profile.is_active
        admin = self.panel.admins[member.pg_username]
        assert (admin["status"], self.panel.gb(member.pg_username)) == (status, gb)
        async with self.Session() as session:
            left = await session.scalar(select(func.count()).select_from(Setting).where(Setting.key.startswith(CLOSING_KEY)))
        assert left == 0


class HandOverTests(ClosingCase):
    async def test_customers_services_and_wallets_go_to_the_main_shop(self) -> None:
        first, _second = await self.customer(self.rep, 501, balance=70_000), await self.customer(self.rep, 502)
        before, money = dict(self.panel.customer(501)), await self.all_money()

        info = await self.close(self.rep)

        assert "rep" not in self.panel.admins
        after = self.panel.customer(501)
        assert after["admin"] == "root" and self.panel.customer(502)["admin"] == "root"
        assert {k: v for k, v in after.items() if k != "admin"} == {k: v for k, v in before.items() if k != "admin"}
        assert (await self.one(UserService, first)).shop_id is None
        user = await self.one(BotUser, 501)
        assert (user.reseller_id, user.wallet_balance) == (None, 70_000)
        assert await self.all_money() == money
        async with self.Session() as session:
            assert await get_wallet_balance(session, user, shop_id=self.rep.shop_id) == 0
            moves = (await session.scalars(select(WalletTransaction.amount).where(
                WalletTransaction.user_id == 501, WalletTransaction.reason.like("انتقال موجودی%"),
            ))).all()
        assert sorted(moves) == [-70_000, 70_000]
        assert (info["moved_services"], info["moved_wallets"], info["moved_wallet_amount"]) == (2, 1, 70_000)
        assert "تسویه" in handed_over_note(info)

    async def test_users_made_directly_on_the_panel_move_too(self) -> None:
        self.panel.add_customer("rep", 900, gb=5)
        await self.close(self.rep)
        assert self.panel.customer(900)["admin"] == "root"

    async def test_open_work_follows_and_automatic_purchases_stop(self) -> None:
        service = await self.customer(self.rep, 501)
        shop = self.rep.shop_id
        async with self.Session() as session:
            plan = Plan(name="P", price=1000, duration_days=30, owner_reseller_id=shop, is_active=True)
            session.add(plan)
            await session.flush()
            session.add_all([
                ServiceAutomation(service_id=service, shop_id=shop, renew_enabled=True, renew_plan_id=plan.id),
                Ticket(user_id=501, reseller_id=shop, subject="x"),
                CashbackGrant(shop_id=shop, user_id=501, base_amount=10, amount=5, available_at=datetime.now(timezone.utc)),
            ])
            await session.commit()
            plan_id = int(plan.id)

        await self.close(self.rep)

        async with self.Session() as session:
            automation = await session.get(ServiceAutomation, service)
            assert (automation.shop_id, automation.renew_enabled) == (None, False)
            assert await session.scalar(select(Ticket.reseller_id)) is None
            assert await session.scalar(select(CashbackGrant.shop_id)) is None
            assert (await session.get(Plan, plan_id)).is_active is False

    async def test_customers_cut_with_the_shop_come_back(self) -> None:
        await self.customer(self.rep, 501, status="disabled")
        await self.customer(self.rep, 502, status="disabled")
        self.panel.admins["rep"].update(status="disabled")
        async with self.Session() as session:
            await session.execute(update(PgAdminSubscription).values(expiry_disabled_user_ids="[501]"))
            await session.commit()
        await self.close(self.rep)
        assert self.panel.customer(501)["status"] == "active"
        assert self.panel.customer(502)["status"] == "disabled", "somebody turned this one off on purpose"

    async def test_sub_representatives_are_closed_with_their_parent(self) -> None:
        child = await self.representative("child", parent_id=self.rep.principal_id)
        service = await self.customer(child, 601, balance=5_000)
        await self.close(self.rep)
        assert self.panel.admins == {}
        assert self.panel.customer(601)["admin"] == "root"
        assert (await self.one(UserService, service)).shop_id is None
        assert (await self.one(BotUser, 601)).wallet_balance == 5_000

    async def test_an_admin_already_deleted_on_the_panel_still_hands_its_customers_over(self) -> None:
        service = await self.customer(self.rep, 501, balance=100)
        await self.panel.delete_admin("rep")
        assert self.panel.customer(501)["admin"] is None
        await self.close(self.rep)
        assert self.panel.customer(501)["admin"] == "root"
        assert (await self.one(UserService, service)).shop_id is None

    async def test_deleting_the_person_hands_the_shop_over_first(self) -> None:
        await self.customer(self.rep, 501, balance=70_000)
        async with self.Session() as session:
            info = await delete_bot_user(session, self.rep.shop_id)
        assert await self.one(BotUser, self.rep.shop_id) is None
        assert (await self.one(BotUser, 501)).wallet_balance == 70_000
        assert self.panel.customer(501)["admin"] == "root"
        assert info["moved_wallet_amount"] == 70_000


class RefusalTests(ClosingCase):
    async def refuse(self, words: str) -> None:
        with pytest.raises(ShopNotClosed, match=words):
            await self.close(self.rep)
        assert self.panel.customer(501)["admin"] == "rep"
        await self.assert_shop_is_as_before(self.rep)

    async def test_a_receipt_waiting_for_staff_stops_it(self) -> None:
        await self.customer(self.rep, 501)
        await self.add(Payment(
            user_id=501, amount=10, method="card", status="pending", wallet_shop_id=self.rep.shop_id,
            receipt_at=datetime.now(timezone.utc),
        ))
        await self.refuse("پرداخت")
        async with self.Session() as session:
            with pytest.raises(ShopNotClosed):
                await assert_may_close(session, self.rep.shop_id)

    async def test_a_paid_order_not_delivered_stops_it(self) -> None:
        await self.customer(self.rep, 501)
        await self.add(Order(user_id=501, amount=10, status="paid", reseller_id=self.rep.shop_id))
        await self.refuse("تحویل")

    async def test_a_held_shop_is_released_first(self) -> None:
        await self.customer(self.rep, 501)
        await self.add(AccountHold(
            kind="shop", target_user_id=self.rep.shop_id, scope_shop_id=self.rep.shop_id, placed_by_shop_id=0, status="held", restore_shop_active=False,
            reason="x", actor="x",
        ))
        await self.refuse("غیرفعال‌سازی")

    async def test_an_order_nobody_paid_is_closed_not_moved(self) -> None:
        await self.customer(self.rep, 501)
        order = Order(user_id=501, amount=10, status="awaiting_receipt", reseller_id=self.rep.shop_id)
        await self.add(order)
        await self.add(Payment(user_id=501, order_id=order.id, amount=10, method="card", status="pending"))
        await self.close(self.rep)
        assert (await self.one(Order, order.id)).status == "cancelled"
        async with self.Session() as session:
            assert await session.scalar(select(Payment.status)) == "rejected"

    async def test_a_refused_order_cannot_be_paid_later_and_frees_its_chosen_name(self) -> None:
        await self.customer(self.rep, 501)
        refused = Order(user_id=501, amount=10, status="rejected", reseller_id=self.rep.shop_id, requested_username="ali")
        await self.add(refused, Order(user_id=501, amount=10, status="pending", requested_username="ali"))
        await self.close(self.rep)
        assert (await self.one(Order, refused.id)).status == "cancelled"


class FailureTests(ClosingCase):
    async def test_a_panel_that_refuses_the_move_leaves_the_representative_working(self) -> None:
        service = await self.customer(self.rep, 501, balance=9)
        self.panel.refuse["root"] = PasarGuardError("no", 403)
        with pytest.raises(ShopNotClosed):
            await self.close(self.rep)
        assert (await self.one(UserService, service)).shop_id == self.rep.shop_id
        async with self.Session() as session:
            assert await get_wallet_balance(session, await session.get(BotUser, 501), shop_id=self.rep.shop_id) == 9
        await self.assert_shop_is_as_before(self.rep)

    async def test_an_unreadable_user_list_is_never_an_empty_one(self) -> None:
        await self.customer(self.rep, 501)
        for answer in (None, {}, {"detail": "x"}, []):
            with patch.object(self.panel, "list_users_of_admin", AsyncMock(return_value=answer)), pytest.raises(ShopNotClosed):
                await self.close(self.rep)
            assert "rep" in self.panel.admins

    async def test_a_failed_removal_puts_a_used_up_account_back_and_the_next_try_finishes(self) -> None:
        await self.customer(self.rep, 501, balance=70_000)
        self.panel.admins["rep"].update(used_traffic=100 * GB, status="limited")
        self.panel.refuse["delete rep"] = PasarGuardError("no", 500)
        money = await self.all_money()
        with pytest.raises(ShopNotClosed):
            await self.close(self.rep)
        assert self.panel.customer(501)["admin"] == "root"
        await self.assert_shop_is_as_before(self.rep)
        del self.panel.refuse["delete rep"]
        await self.close(self.rep)
        assert "rep" not in self.panel.admins
        assert await self.all_money() == money
        assert (await self.one(BotUser, 501)).wallet_balance == 70_000

    async def test_a_user_missing_on_the_panel_does_not_stop_the_others(self) -> None:
        await self.customer(self.rep, 501)
        await self.customer(self.rep, 502)
        listed = await self.panel.list_users_of_admin("rep", limit=200, offset=0)
        self.panel.customers = [user for user in self.panel.customers if user["id"] != 502]
        real = self.panel.list_users_of_admin
        with patch.object(self.panel, "list_users_of_admin", AsyncMock(side_effect=[listed, await real("rep", limit=1, offset=5), {"users": []}, {"users": []}])):
            await self.close(self.rep)
        assert self.panel.customer(501)["admin"] == "root"

    async def test_a_closing_cut_off_by_a_restart_is_put_back_by_the_job(self) -> None:
        saved = {"is_active": True, "admin": "rep", "status": "active", "data_limit": 100 * GB}
        await self.add(Setting(key=f"{CLOSING_KEY}{self.rep.shop_id}", value=json.dumps(saved)))
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).values(is_active=False))
            await session.commit()
        self.panel.admins["rep"].update(status="disabled", data_limit=0)
        self.panel.refuse["rep"] = PasarGuardError("down")
        async with self.Session() as session:
            await put_back_abandoned(session, self.panel)
        assert not (await self.one(ResellerProfile, self.rep.profile_id)).is_active, "kept for the next pass"
        del self.panel.refuse["rep"]
        async with self.Session() as session:
            assert await put_back_abandoned(session, self.panel) == 1
        await self.assert_shop_is_as_before(self.rep)

    async def test_another_shops_customers_are_never_touched(self) -> None:
        other = await self.representative("other")
        service = await self.customer(other, 701, balance=11)
        await self.customer(self.rep, 501)
        await self.close(self.rep)
        assert self.panel.customer(701)["admin"] == "other"
        assert (await self.one(UserService, service)).shop_id == other.shop_id
        assert (await self.one(BotUser, 701)).reseller_id == other.shop_id
        async with self.Session() as session:
            assert await get_wallet_balance(session, await session.get(BotUser, 701), shop_id=other.shop_id) == 11
        await self.assert_shop_is_as_before(other)


class SubClosingTests(ClosingCase):
    """A family of 100 GB: the parent keeps 60, the sub-representative has 40."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.child = await self.representative("child", parent_id=self.rep.principal_id)
        async with self.Session() as session:
            await session.execute(
                update(PgAdminSubscription).where(PgAdminSubscription.pg_username == "child").values(base_gb=40)
            )
            await session.commit()
        self.set_panel("rep", gb=60, used_gb=10)
        self.set_panel("child", gb=40, used_gb=20)

    def set_panel(self, name: str, *, gb: int, used_gb: int) -> None:
        self.panel.admins[name].update(data_limit=gb * GB, used_traffic=used_gb * GB)

    async def carried(self, name: str = "rep") -> int:
        async with self.Session() as session:
            return int(await session.scalar(
                select(PgAdminSubscription.carried_gb).where(PgAdminSubscription.pg_username == name)
            ) or 0)

    async def holds(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(VolumeHold)) or 0)

    def panel_numbers(self, name: str) -> tuple[int, int]:
        return self.panel.gb(name), self.panel.admins[name]["used_traffic"] // GB

    async def test_customers_and_wallets_go_to_the_parent_with_the_volume_they_need(self) -> None:
        service = await self.customer(self.child, 601, balance=5_000)  # 4 of 10 GB used; 16 used by gone customers
        info = await self.close(self.child)
        assert "child" not in self.panel.admins and self.panel.customer(601)["admin"] == "rep"
        assert (await self.one(UserService, service)).shop_id == self.rep.shop_id
        user = await self.one(BotUser, 601)
        assert (user.reseller_id, user.wallet_balance) == (self.rep.shop_id, 0)
        async with self.Session() as session:
            assert await get_wallet_balance(session, user, shop_id=self.rep.shop_id) == 5_000
            assert await session.scalar(select(func.count()).select_from(BotUserShop).where(
                BotUserShop.bot_user_id == 601, BotUserShop.shop_id == self.rep.shop_id
            )) == 1
        # The family bought 100 and used 30: 70 are left, as before.
        assert self.panel_numbers("rep") == (84, 14)
        assert await self.carried() == -16
        assert "بالادست" in handed_over_note(info)
        await self.assert_shop_is_as_before(self.rep, gb=84)
        assert await self.holds() == 0

    async def test_making_using_up_and_deleting_a_sub_representative_gives_no_volume(self) -> None:
        self.set_panel("child", gb=40, used_gb=39)
        await self.close(self.child)
        limit, used = self.panel_numbers("rep")
        assert limit - used == 100 - 10 - 39

    async def test_the_correction_ends_with_the_period(self) -> None:
        await self.close(self.child)
        assert await self.carried() == -20
        async with self.Session() as session:
            sub = await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep"))
            plan = ResellerPlan(id=1, name="p", included_gb=100, included_users=0, duration_days=30, price=0)
            carried = await _carried_after_renewal(session, sub, plan)
            _extend_period(sub, plan, datetime.now(timezone.utc), carried_gb=carried)
            assert total_of(sub).gb == 100

    async def test_a_full_parent_is_never_cut_by_the_arriving_traffic(self) -> None:
        self.set_panel("rep", gb=60, used_gb=59)
        await self.customer(self.child, 601)
        self.panel.customer(601)["used_traffic"] = 10 * GB
        lowest = []
        real = self.panel.set_owner_in_bulk

        async def look(ids: list[int], admin: str) -> None:
            await real(ids, admin)
            lowest.append(self.panel.gb("rep") * GB - self.panel.admins["rep"]["used_traffic"])

        with patch.object(self.panel, "set_owner_in_bulk", look):
            await self.close(self.child)
        limit, used = self.panel_numbers("rep")
        assert min(lowest) > 0 and (limit, used) == (90, 69)

    async def test_volume_added_by_hand_to_either_stays(self) -> None:
        self.set_panel("rep", gb=70, used_gb=10)
        self.set_panel("child", gb=45, used_gb=0)
        await self.close(self.child)
        assert self.panel.gb("rep") == 115

    async def test_a_stopped_parent_is_told_before_anything_changes(self) -> None:
        await self.customer(self.child, 601)
        self.panel.admins["rep"]["status"] = "disabled"
        with pytest.raises(ShopNotClosed, match="بالادست"):
            await self.close(self.child)
        assert self.panel.customer(601)["admin"] == "child"
        assert (self.panel.gb("rep"), self.panel.gb("child"), await self.carried(), await self.holds()) == (60, 40, 0, 0)

    async def test_a_closing_that_stops_half_way_shares_the_volume_out_right_and_can_be_repeated(self) -> None:
        for user_id in (601, 602):
            await self.customer(self.child, user_id)
        real = self.panel.set_owner_in_bulk

        async def only_first(ids: list[int], admin: str) -> None:
            await real([601], admin)
            raise PasarGuardError("down", 500)

        with patch.object(self.panel, "set_owner_in_bulk", only_first), pytest.raises(ShopNotClosed):
            await self.close(self.child)
        assert [self.panel.customer(user_id)["admin"] for user_id in (601, 602)] == ["rep", "child"]
        # 601 took 4 used and 6 unused along: its ten are the parent's now.
        assert self.panel_numbers("rep") == (70, 14) and self.panel_numbers("child") == (30, 16)
        assert (await self.carried(), await self.carried("child"), await self.holds()) == (0, -10, 0)
        profile = await self.one(ResellerProfile, self.child.profile_id)
        assert profile.is_active

        await self.close(self.child)
        assert self.panel_numbers("rep") == (88, 18)
        assert await self.carried() == -12

    async def test_a_removal_refused_after_everybody_moved_gives_no_volume(self) -> None:
        await self.customer(self.child, 601)
        self.panel.refuse["delete child"] = PasarGuardError("no", 500)
        for _try in range(2):
            with pytest.raises(ShopNotClosed):
                await self.close(self.child)
        assert self.panel_numbers("rep") == (70, 14) and self.panel_numbers("child") == (30, 16)
        del self.panel.refuse["delete child"]
        await self.close(self.child)
        assert self.panel_numbers("rep") == (84, 14)

    async def test_a_stop_right_after_the_removal_is_settled_by_the_job(self) -> None:
        await self.customer(self.child, 601)
        with patch("app.services.shop_closing._settle_removed", AsyncMock(side_effect=RuntimeError("killed"))), \
                patch("app.services.shop_closing._put_all_back", AsyncMock()), pytest.raises(RuntimeError):
            await self.close(self.child)
        async with self.Session() as session:
            assert await put_back_abandoned(session, self.panel) == 1
        assert self.panel_numbers("rep") == (84, 14)
        assert (await self.carried(), await self.holds()) == (-16, 0)
        await self.assert_shop_is_as_before(self.rep, gb=84)

    async def test_a_child_admin_already_deleted_on_the_panel(self) -> None:
        await self.customer(self.child, 601)
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.id == self.child.profile_id).values(
                committed_volume_bytes=26 * GB
            ))
            await session.commit()
        await self.panel.delete_admin("child")
        await self.close(self.child)
        # The panel adds nothing for a user without an owner, so all 20 used gigabytes are taken off the limit.
        assert self.panel_numbers("rep") == (80, 10)

    async def test_a_payg_parent_never_pays_again_for_traffic_that_arrives(self) -> None:
        async with self.Session() as session:
            await session.execute(update(ResellerProfile).where(ResellerProfile.id == self.rep.profile_id).values(
                billing_mode="payg", billing_watermark_bytes=10 * GB
            ))
            await session.execute(update(PgAdminSubscription).where(PgAdminSubscription.pg_username == "rep").values(base_gb=0))
            await session.commit()
        self.set_panel("rep", gb=0, used_gb=10)
        await self.customer(self.child, 601)
        await self.close(self.child)
        profile = await self.one(ResellerProfile, self.rep.profile_id)
        assert profile.billing_watermark_bytes == self.panel.admins["rep"]["used_traffic"] == 14 * GB
        assert self.panel.gb("rep") == 0
        async with self.Session() as session:
            assert await session.scalar(select(PaygPanelSnapshot.pg_user_id)) == 601

    async def test_billing_waits_while_users_arrive(self) -> None:
        await self.customer(self.child, 601)
        seen = []
        real = self.panel.set_owner_in_bulk

        async def look(ids: list[int], admin: str) -> None:
            await real(ids, admin)
            async with self.Session() as session:
                seen.append((await is_receiving_customers(session, self.rep.shop_id),
                             await is_receiving_customers(session, self.child.shop_id)))

        with patch.object(self.panel, "set_owner_in_bulk", look):
            await self.close(self.child)
        async with self.Session() as session:
            seen.append(await is_receiving_customers(session, self.rep.shop_id))
        assert seen == [(True, False), False]
