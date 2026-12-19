"""Staff see every service of a customer, a page at a time, in their own shop only."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import admin
from app.bot.handlers import reseller_customer_services as shop_handler
from app.bot.list_pages import page_base, page_number
from app.db.models import Base, BotUser, Plan, ResellerProfile, Role, UserService
from app.services import bot_feedback_texts as feedback
from app.services import bot_user_admin
from app.services.bot_user_admin import ServiceSnapshot, page_service_snapshots
from app.services.staff_cards import STAFF_SERVICES_PAGE_SIZE
from tests.postgres_support import scoped_async_engine

CUSTOMER_ID = 4
FOREIGN_CUSTOMER_ID = 5
SHOP_ID = 2
OTHER_SHOP_ID = 3
SHOP_SERVICE_IDS = list(range(100, 119))  # 19 services: three pages of eight
OTHER_SHOP_SERVICE_IDS = [200, 201, 202]
PLATFORM_SERVICE_IDS = [300, 301]


def _snapshot(service: UserService) -> ServiceSnapshot:
    return ServiceSnapshot(
        service=service,
        pg=None,
        status_fa="فعال",
        used_text="0",
        limit_text="10 گیگ",
        volume_text="0 از 10 گیگ",
        remain_gb_text="10 گیگ",
        days_left=10,
        expire_text="—",
        subscription_url=None,
    )


class PageBaseTests(unittest.TestCase):
    def test_the_page_suffix_is_stripped_and_read(self) -> None:
        self.assertEqual(page_base("res:svcs:4:p:2"), "res:svcs:4")
        self.assertEqual(page_number("res:svcs:4:p:2"), 2)

    def test_a_plain_or_malformed_callback_is_left_alone(self) -> None:
        self.assertEqual(page_base("res:svcs:4"), "res:svcs:4")
        self.assertEqual(page_base("res:svcs:4:p:x"), "res:svcs:4:p:x")
        self.assertEqual(page_base(None), "")


class StaffServicePagesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.shop = BotUser(id=SHOP_ID, telegram_id=1002, referral_code="shop2", role=Role.RESELLER.value)
        other = BotUser(id=OTHER_SHOP_ID, telegram_id=1003, referral_code="shop3", role=Role.RESELLER.value)
        customer = BotUser(
            id=CUSTOMER_ID, telegram_id=1004, referral_code="c4", role=Role.USER.value, reseller_id=SHOP_ID
        )
        foreign = BotUser(
            id=FOREIGN_CUSTOMER_ID,
            telegram_id=1005,
            referral_code="c5",
            role=Role.USER.value,
            reseller_id=OTHER_SHOP_ID,
        )
        self.session.add_all([self.shop, other, customer, foreign])
        await self.session.flush()
        self.session.add(
            ResellerProfile(
                user_id=SHOP_ID,
                is_active=True,
                web_permissions="dashboard,customer_services",
                bot_permissions="dashboard,customer_services",
            )
        )
        self.session.add(Plan(id=1, name="Gold", price=100, duration_days=30, data_limit_gb=10))
        await self.session.flush()
        for sid, shop_id in (
            *((sid, SHOP_ID) for sid in SHOP_SERVICE_IDS),
            *((sid, OTHER_SHOP_ID) for sid in OTHER_SHOP_SERVICE_IDS),
            *((sid, None) for sid in PLATFORM_SERVICE_IDS),
        ):
            self.session.add(
                UserService(
                    id=sid,
                    bot_user_id=CUSTOMER_ID,
                    plan_id=1,
                    pg_username=f"svc-{sid}",
                    shop_id=shop_id,
                    quota_status="active",
                )
            )
        await self.session.commit()
        self.panel_reads: list[list[int]] = []

        async def fake_snapshots(_session, services):
            self.panel_reads.append([int(s.id) for s in services])
            return [_snapshot(s) for s in services]

        patcher = patch.object(bot_user_admin, "_snapshots", fake_snapshots)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def _page(self, index: int, shop_id: int | None = SHOP_ID):
        return await page_service_snapshots(
            self.session, CUSTOMER_ID, shop_id=shop_id, index=index, size=STAFF_SERVICES_PAGE_SIZE
        )

    @staticmethod
    def _ids(page) -> list[int]:
        return [int(s.service.id) for s in page.snapshots]

    async def test_every_service_is_reachable_across_the_pages_newest_first(self) -> None:
        seen: list[int] = []
        first = await self._page(0)
        for index in range(first.count):
            seen.extend(self._ids(await self._page(index)))

        self.assertEqual(first.count, 3)
        self.assertEqual(first.total, len(SHOP_SERVICE_IDS))
        self.assertEqual(seen, sorted(SHOP_SERVICE_IDS, reverse=True))

    async def test_the_panel_is_read_only_for_the_services_on_the_page(self) -> None:
        page = await self._page(1)

        self.assertEqual(self.panel_reads, [self._ids(page)])
        self.assertEqual(len(page.snapshots), STAFF_SERVICES_PAGE_SIZE)

    async def test_a_page_past_the_end_shows_the_last_page(self) -> None:
        page = await self._page(40)

        self.assertEqual(page.index, 2)
        self.assertEqual(self._ids(page), sorted(SHOP_SERVICE_IDS, reverse=True)[16:])

    async def test_each_shop_pages_through_its_own_services_only(self) -> None:
        other = await self._page(0, shop_id=OTHER_SHOP_ID)
        platform = await self._page(0, shop_id=None)

        self.assertEqual(sorted(self._ids(other)), OTHER_SHOP_SERVICE_IDS)
        self.assertEqual(sorted(self._ids(platform)), PLATFORM_SERVICE_IDS)
        self.assertFalse(other.is_split)

    async def test_a_page_size_below_one_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            await page_service_snapshots(self.session, CUSTOMER_ID, shop_id=SHOP_ID, index=0, size=0)

    def _callback(self, data: str) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())

    async def _open_shop_page(self, data: str) -> AsyncMock:
        edit = AsyncMock()
        with patch.object(shop_handler, "safe_edit_text", edit):
            await shop_handler.res_user_services(
                self._callback(data), self.session, self.shop, is_reseller_bot=True, reseller_owner_id=SHOP_ID
            )
        return edit

    async def test_the_shop_bot_opens_the_asked_page_with_a_pager(self) -> None:
        edit = await self._open_shop_page(f"res:svcs:{CUSTOMER_ID}:p:1")

        markup = edit.await_args.kwargs["reply_markup"]
        datas = [b.callback_data for row in markup.inline_keyboard for b in row]
        middle = sorted(SHOP_SERVICE_IDS, reverse=True)[8:16]
        self.assertEqual([d for d in datas if d.startswith("res:svc:")], [f"res:svc:4:{sid}" for sid in middle])
        self.assertIn(f"res:svcs:{CUSTOMER_ID}", datas)  # «قبلی» goes back to page one
        self.assertIn(f"res:svcs:{CUSTOMER_ID}:p:2", datas)
        self.assertIn("صفحه ۲ از ۳", edit.await_args.args[1])

    async def test_a_paged_callback_for_another_shops_customer_is_denied(self) -> None:
        callback = self._callback(f"res:svcs:{FOREIGN_CUSTOMER_ID}:p:1")
        edit = AsyncMock()
        with patch.object(shop_handler, "safe_edit_text", edit):
            await shop_handler.res_user_services(
                callback, self.session, self.shop, is_reseller_bot=True, reseller_owner_id=SHOP_ID
            )

        edit.assert_not_awaited()
        self.assertEqual(callback.answer.await_args.args[0], feedback.NO_ACCESS)
        self.assertEqual(self.panel_reads, [])

    async def test_the_owner_bot_pages_the_platform_services(self) -> None:
        edit = AsyncMock()
        with patch("app.bot.auth.require_bot_owner", AsyncMock(return_value=True)), patch.object(
            admin, "_is_admin", MagicMock(return_value=True)
        ), patch.object(admin, "_platform_shop_user", AsyncMock(return_value=(MagicMock(), None))) as scoped, \
                patch.object(admin, "safe_edit_text", edit):
            await admin.adm_users_services(
                self._callback(f"adm:users:svcs:{CUSTOMER_ID}:p:3"), self.session, MagicMock(role="admin")
            )

        self.assertEqual(scoped.await_args.args[1], CUSTOMER_ID)
        markup = edit.await_args.kwargs["reply_markup"]
        datas = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertEqual(
            sorted(d for d in datas if d.startswith("adm:users:svc:")),
            [f"adm:users:svc:4:{sid}" for sid in PLATFORM_SERVICE_IDS],
        )
        self.assertFalse(any(":p:" in d for d in datas), "two services fit on one page")


if __name__ == "__main__":
    unittest.main()
