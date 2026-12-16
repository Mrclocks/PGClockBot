"""The platform reaches every platform customer, including people a revoked shop handed over.

A person is attributed to the shop that saw them first (``BotUser.reseller_id``) and is a member
of every shop they buy from (``bot_user_shops``). The owner's bot search and customer card used to
check only the attribution, so a shop-attributed person who bought from the platform, or the former
owner of a revoked shop, could not be found or opened from the platform's own notices.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot import keyboards as kb
from app.bot.handlers import admin
from app.db import Base
from app.db.models import (
    BotUser,
    BotUserShop,
    Order,
    OrgPrincipal,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerPlan,
    ResellerProfile,
    ResellerSetting,
    Role,
    UserService,
)
from app.services.command_data_search import DataKind, DataScope, search_data
from app.services.resellers import revoke_reseller
from app.services.shop_membership import hand_account_to_platform, is_shop_customer, move_members_to_platform
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
OWNER_SCOPE = DataScope(shop_id=None, customers=True, resellers=True, orders=True)

PLATFORM_CUSTOMER = 1
SHOP = 2
OTHER_SHOP = 3
SHOP_ONLY_CUSTOMER = 4
PLATFORM_MEMBER = 5  # attributed to SHOP, also bought from the platform
FORMER_RESELLER = 6  # attributed to OTHER_SHOP, owned a shop that is revoked in the tests
FORMER_SHOP_MEMBER = 7  # attributed to OTHER_SHOP, member of FORMER_RESELLER's shop


def _callbacks(markup) -> set[str]:
    return {button.callback_data for row in markup.inline_keyboard for button in row}


class PlatformReachDb(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import app.db.models  # noqa: F401  (registers every table)

        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=PLATFORM_CUSTOMER, telegram_id=411001, referral_code="r1", full_name="Nima Platform"),
                BotUser(id=SHOP, telegram_id=411002, referral_code="r2", role=Role.RESELLER.value, full_name="Shop"),
                BotUser(id=OTHER_SHOP, telegram_id=411003, referral_code="r3", role=Role.RESELLER.value),
                BotUser(id=SHOP_ONLY_CUSTOMER, telegram_id=411004, referral_code="r4",
                        full_name="Nima ShopOnly", reseller_id=SHOP),
                BotUser(id=PLATFORM_MEMBER, telegram_id=411005, referral_code="r5",
                        full_name="Nima Member", reseller_id=SHOP),
                BotUser(id=FORMER_RESELLER, telegram_id=411114812, referral_code="r6", role=Role.RESELLER.value,
                        full_name="Nima Former", reseller_id=OTHER_SHOP),
                BotUser(id=FORMER_SHOP_MEMBER, telegram_id=411007, referral_code="r7",
                        full_name="Nima Follower", reseller_id=OTHER_SHOP),
                OrgPrincipal(id=90, depth=1),
            ])
            await session.flush()
            former = await session.get(BotUser, FORMER_RESELLER)
            former.owner_principal_id = 90  # mirrors the attribution to OTHER_SHOP
            session.add_all([
                ResellerProfile(user_id=SHOP, is_active=True),
                ResellerProfile(user_id=OTHER_SHOP, is_active=True),
                ResellerProfile(user_id=FORMER_RESELLER, is_active=True),
                BotUserShop(bot_user_id=PLATFORM_MEMBER, shop_id=None),
                BotUserShop(bot_user_id=FORMER_SHOP_MEMBER, shop_id=FORMER_RESELLER),
                Order(id=1087, user_id=FORMER_SHOP_MEMBER, amount=350_000, reseller_id=FORMER_RESELLER),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _revoke_former_reseller(self) -> None:
        with patch("app.services.reseller_bots.get_reseller_bot_manager", return_value=None):
            async with self.Session() as session:
                await revoke_reseller(session, FORMER_RESELLER, delete_pg_admin=False, reason="test")

    async def _platform_customers(self) -> set[int]:
        async with self.Session() as session:
            users = (await session.scalars(select(BotUser).order_by(BotUser.id))).all()
            return {int(u.id) for u in users if await is_shop_customer(session, u, None)}

    async def _guard(self, user_id: int, *, account: bool = False) -> str | None:
        async with self.Session() as session:
            _user, deny = await admin._platform_shop_user(session, user_id, account=account)
            return deny


class OwnerSearchTests(PlatformReachDb):
    async def test_the_owner_finds_a_shop_attributed_person_who_bought_from_the_platform(self) -> None:
        async with self.Session() as session:
            hits = await search_data(session, "Nima", OWNER_SCOPE)
        customers = {h.entity_id for h in hits if h.kind is DataKind.CUSTOMER}
        self.assertIn(PLATFORM_CUSTOMER, customers)
        self.assertIn(PLATFORM_MEMBER, customers)
        self.assertNotIn(SHOP_ONLY_CUSTOMER, customers)

    async def test_a_shop_still_finds_only_its_own_customers(self) -> None:
        async with self.Session() as session:
            hits = await search_data(session, "Nima", DataScope(shop_id=SHOP, customers=True))
        self.assertEqual({h.entity_id for h in hits}, {SHOP_ONLY_CUSTOMER, PLATFORM_MEMBER})

    async def test_a_revoked_reseller_is_found_by_telegram_id_after_the_revoke(self) -> None:
        await self._revoke_former_reseller()
        async with self.Session() as session:
            hits = await search_data(session, "411114812", OWNER_SCOPE)
        self.assertEqual([(h.kind, h.entity_id) for h in hits], [(DataKind.CUSTOMER, FORMER_RESELLER)])


class RevokeMembershipTests(PlatformReachDb):
    async def test_revoke_makes_the_owner_and_the_shop_members_platform_customers(self) -> None:
        await self._revoke_former_reseller()
        reach = await self._platform_customers()
        self.assertTrue({FORMER_RESELLER, FORMER_SHOP_MEMBER} <= reach)
        self.assertNotIn(SHOP_ONLY_CUSTOMER, reach)
        async with self.Session() as session:
            order = await session.get(Order, 1087)
        self.assertIsNone(order.reseller_id)

    async def test_revoke_hands_the_account_to_the_platform_and_the_first_shop_keeps_the_customer(self) -> None:
        async with self.Session() as session:
            created_at = (await session.get(BotUser, FORMER_RESELLER)).created_at
        self.assertEqual(await self._guard(FORMER_RESELLER, account=True), admin.SHOP_ACCOUNT_TEXT)
        await self._revoke_former_reseller()
        async with self.Session() as session:
            former = await session.get(BotUser, FORMER_RESELLER)
            kept = await session.scalar(select(BotUserShop).where(
                BotUserShop.bot_user_id == FORMER_RESELLER, BotUserShop.shop_id == OTHER_SHOP
            ))
            still_other_shops = await is_shop_customer(session, former, OTHER_SHOP)
        self.assertEqual(former.role, Role.USER.value)
        self.assertIsNone(former.reseller_id)
        self.assertIsNone(former.owner_principal_id)
        # The first shop keeps them, dated from their arrival (its entry-approval exemption holds).
        self.assertTrue(still_other_shops)
        self.assertEqual(kept.created_at, created_at)
        # Account-wide actions now belong to the platform.
        self.assertIsNone(await self._guard(FORMER_RESELLER, account=True))

    async def test_a_reseller_attributed_to_nobody_changes_nothing_else(self) -> None:
        async with self.Session() as session:
            user = await session.get(BotUser, PLATFORM_CUSTOMER)
            self.assertIsNone(await hand_account_to_platform(session, user))
            await session.commit()
            rows = await session.scalar(select(BotUserShop.id).where(BotUserShop.bot_user_id == PLATFORM_CUSTOMER))
        self.assertIsNone(rows)

    async def test_handing_over_twice_keeps_one_membership_in_the_first_shop(self) -> None:
        for _ in range(2):
            async with self.Session() as session:
                user = await session.get(BotUser, PLATFORM_MEMBER)
                user.reseller_id = SHOP  # a second hand-over of the same person
                await hand_account_to_platform(session, user)
                await session.commit()
        async with self.Session() as session:
            rows = (await session.scalars(select(BotUserShop.shop_id).where(
                BotUserShop.bot_user_id == PLATFORM_MEMBER
            ))).all()
        self.assertEqual(sorted(rows, key=lambda v: (v is not None, v)), [None, SHOP])

    async def test_moving_members_twice_keeps_one_platform_row_per_person(self) -> None:
        async with self.Session() as session:
            await move_members_to_platform(session, FORMER_RESELLER)
            await move_members_to_platform(session, FORMER_RESELLER)
            await session.commit()
            rows = (await session.execute(
                select(BotUserShop.bot_user_id).where(BotUserShop.shop_id.is_(None))
            )).scalars().all()
        self.assertEqual(sorted(rows), [PLATFORM_MEMBER, FORMER_RESELLER, FORMER_SHOP_MEMBER])


class OwnerCardGuardTests(PlatformReachDb):
    async def test_customer_work_opens_for_platform_customers_and_members_only(self) -> None:
        self.assertIsNone(await self._guard(PLATFORM_CUSTOMER))
        self.assertIsNone(await self._guard(PLATFORM_MEMBER))
        self.assertEqual(await self._guard(SHOP_ONLY_CUSTOMER), admin.SHOP_CUSTOMER_TEXT)
        self.assertEqual(await self._guard(999), admin.feedback.NOT_FOUND)

    async def test_account_wide_actions_stay_with_the_attributing_shop(self) -> None:
        self.assertIsNone(await self._guard(PLATFORM_CUSTOMER, account=True))
        self.assertEqual(await self._guard(PLATFORM_MEMBER, account=True), admin.SHOP_ACCOUNT_TEXT)

    async def test_the_platform_notice_user_button_opens_after_a_revoke(self) -> None:
        self.assertEqual(await self._guard(FORMER_RESELLER), admin.SHOP_CUSTOMER_TEXT)
        await self._revoke_former_reseller()
        self.assertIsNone(await self._guard(FORMER_RESELLER))
        self.assertIsNone(await self._guard(FORMER_SHOP_MEMBER))


class LinkLookupCardTests(PlatformReachDb):
    async def _buttons(self, owner_id: int) -> set[str]:
        from app.bot.handlers.subscription_lookup import build_result
        from app.services.subscription_lookup import SubscriptionMatch

        async with self.Session() as session:
            owner = await session.get(BotUser, owner_id)
            service = UserService(id=500 + owner_id, bot_user_id=owner_id, pg_username=f"svc{owner_id}")
            _text, markup = await build_result(
                session, SubscriptionMatch(service=service, owner=owner, plan_name=None), shop_id=None
            )
        return _callbacks(markup)

    async def test_a_platform_service_of_a_shop_attributed_member_opens_both_cards(self) -> None:
        buttons = await self._buttons(PLATFORM_MEMBER)
        self.assertIn(f"adm:users:view:{PLATFORM_MEMBER}", buttons)
        self.assertIn(f"adm:users:svc:{PLATFORM_MEMBER}:{500 + PLATFORM_MEMBER}", buttons)

    async def test_the_profile_is_not_offered_when_it_would_be_refused(self) -> None:
        buttons = await self._buttons(SHOP_ONLY_CUSTOMER)
        self.assertNotIn(f"adm:users:view:{SHOP_ONLY_CUSTOMER}", buttons)
        self.assertIn(f"adm:users:svc:{SHOP_ONLY_CUSTOMER}:{500 + SHOP_ONLY_CUSTOMER}", buttons)


class CardKeyboardTests(unittest.TestCase):
    def test_a_shop_attributed_card_has_no_block_or_delete_button(self) -> None:
        full = _callbacks(kb.admin_user_actions(5, is_blocked=False))
        member = _callbacks(kb.admin_user_actions(5, is_blocked=False, account_actions=False))
        self.assertIn("adm:users:block:5", full)
        self.assertIn("adm:users:delask:5", full)
        self.assertFalse({"adm:users:block:5", "adm:users:delask:5", "adm:users:del:5"} & member)
        self.assertIn("adm:users:msg:5", member)
        self.assertIn("adm:users:svcs:5", member)

    def test_confirm_delete_never_shows_for_a_shop_attributed_card(self) -> None:
        member = _callbacks(kb.admin_user_actions(5, is_blocked=False, account_actions=False, confirm_delete=True))
        self.assertNotIn("adm:users:del:5", member)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "platform_members_migration", ROOT / "alembic/versions/0174_platform_members_after_revoke.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RepairMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_repair_reach_and_keep_rows(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        import app.db.models  # noqa: F401  (registers every table)

        migration = _load_migration()
        engine = scoped_sync_engine(key="platform_members_migration")
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all([
                BotUser(id=uid, telegram_id=uid, referral_code=f"m{uid}", role=role, reseller_id=shop)
                for uid, role, shop in (
                    (2, Role.RESELLER.value, None), (3, Role.USER.value, None), (4, Role.USER.value, 2),
                    (5, Role.USER.value, 2), (6, Role.USER.value, 2), (7, Role.USER.value, 3),
                )
            ])
            session.flush()
            session.add_all([
                ResellerProfile(user_id=2, is_active=True),
                # 3 was a shop and is gone; 7 still has its membership there.
                BotUserShop(bot_user_id=7, shop_id=3),
                BotUserShop(bot_user_id=4, shop_id=2),
                Order(id=1, user_id=5, amount=1, reseller_id=None),
                Order(id=2, user_id=4, amount=1, reseller_id=2),
                UserService(id=1, bot_user_id=6, pg_username="review_me", shop_id=None, shop_needs_review=True),
            ])
            session.commit()
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                platform = set(conn.execute(text(
                    "SELECT bot_user_id FROM bot_user_shops WHERE shop_id IS NULL"
                )).scalars())
                self.assertEqual(platform, {3, 5, 7})
                migration.downgrade()
                self.assertEqual(conn.execute(text(
                    "SELECT count(*) FROM bot_user_shops WHERE shop_id IS NULL"
                )).scalar(), 3)
        engine.dispose()

    def test_former_resellers_are_handed_to_the_platform_and_kept_by_their_first_shop(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        import app.db.models  # noqa: F401  (registers every table)

        migration = _load_migration()
        engine = scoped_sync_engine(key="former_resellers_migration")
        Base.metadata.create_all(engine)
        users = (
            (2, Role.RESELLER.value, None),   # a shop that still exists
            (3, Role.USER.value, None),       # a shop that is gone
            (10, Role.USER.value, 2),         # former reseller: approved application
            (11, Role.USER.value, 2),         # former reseller: shop settings of their own
            (12, Role.USER.value, 3),         # former reseller: customers recorded in their shop
            (13, Role.USER.value, 12),        # customer of 12, never a reseller
            (14, Role.USER.value, 2),         # applied but was rejected: not a former reseller
            (15, Role.RESELLER.value, 2),     # still a reseller
        )
        with Session(engine) as session:
            session.add_all([
                BotUser(id=uid, telegram_id=uid, referral_code=f"f{uid}", role=role, reseller_id=shop)
                for uid, role, shop in users
            ] + [OrgPrincipal(id=90, depth=1), ResellerPlan(id=1, name="p", price=0)])
            session.flush()
            session.get(BotUser, 10).owner_principal_id = 90
            session.add_all([
                ResellerProfile(user_id=2, is_active=True),
                ResellerProfile(user_id=15, is_active=True),
                ResellerApplication(user_id=10, plan_id=1, status=ResellerApplicationStatus.APPROVED.value),
                ResellerApplication(user_id=14, plan_id=1, status=ResellerApplicationStatus.REJECTED.value),
                ResellerApplication(user_id=15, plan_id=1, status=ResellerApplicationStatus.APPROVED.value),
                ResellerSetting(reseller_user_id=11, key="welcome", value="hi"),
                BotUserShop(bot_user_id=13, shop_id=12),
            ])
            session.commit()
            arrived = {uid: session.get(BotUser, uid).created_at for uid in (10, 11)}

        def attribution(conn) -> dict[int, int | None]:
            return dict(conn.execute(text("SELECT id, reseller_id FROM bot_users")).all())

        def memberships(conn) -> set[tuple[int, int | None]]:
            return set(conn.execute(text("SELECT bot_user_id, shop_id FROM bot_user_shops")).all())

        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                first = (attribution(conn), memberships(conn))
                migration.upgrade()
                self.assertEqual((attribution(conn), memberships(conn)), first)
                owners, rows = first
                self.assertEqual({uid: owners[uid] for uid in (10, 11, 12)}, {10: None, 11: None, 12: None})
                self.assertEqual({uid: owners[uid] for uid in (13, 14, 15)}, {13: 12, 14: 2, 15: 2})
                self.assertTrue({(10, 2), (11, 2), (10, None), (11, None), (12, None)} <= rows)
                self.assertNotIn((12, 3), rows)  # shop 3 is gone: no membership there
                self.assertIsNone(conn.execute(text("SELECT owner_principal_id FROM bot_users WHERE id = 10")).scalar())
                kept_since = dict(conn.execute(text(
                    "SELECT bot_user_id, created_at FROM bot_user_shops WHERE shop_id = 2 AND bot_user_id IN (10, 11)"
                )).all())
                self.assertEqual(kept_since, arrived)
                migration.downgrade()
                self.assertEqual((attribution(conn), memberships(conn)), first)
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
