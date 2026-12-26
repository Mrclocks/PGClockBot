"""A staff renewal gives and sells the plan's full volume in one panel write, for every kind of shop."""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import AsyncMock, patch

from app.db.models import BotUser, Plan, UserService
from app.services.bot_user_admin import (
    REMOVES_WHOLE_VOLUME,
    UNLIMITED_HAS_NO_BALANCE,
    admin_extend_service,
    admin_renew_service,
)
from app.services.fresh_period import RESET_DENIED, UNREADABLE, fresh_period
from app.services.payg_pricing import ChargeEvent
from app.services.service_period import period_view
from tests.postgres_support import PostgresTestCase, add_shop_users

GB = 1024**3
DAY = 86400
REPRESENTATIVE, SUB_REPRESENTATIVE = 41, 42
SHOPS = (None, REPRESENTATIVE, SUB_REPRESENTATIVE)
ADMIN = "app.services.bot_user_admin."
NO_RESET_RIGHT = {"role": "reseller", "pg_user_actions": {"update": True}}


class FakePanel:
    def __init__(self) -> None:
        self.info: dict[str, Any] = {
            "id": 77, "status": "limited", "data_limit": 20 * GB, "used_traffic": 12 * GB,
            "lifetime_used_traffic": 12 * GB, "expire": int(time.time()) + DAY,
        }
        self.calls: list[str] = []
        self.fail: dict[str, Exception] = {}

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name in self.fail:
            raise self.fail[name]

    async def get_user_by_id(self, user_id: int, *, use_cache: bool = True) -> dict[str, Any]:
        return dict(self.info)

    async def modify_user_by_id(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self._call("modify")
        self.info.update(payload)
        return dict(self.info)

    async def reset_user_by_id(self, user_id: int) -> None:
        self._call("reset")
        self.info["used_traffic"] = 0


class StaffRenewalCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, REPRESENTATIVE, SUB_REPRESENTATIVE)
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=101, referral_code="buyer"))
            session.add_all([
                Plan(id=index, name="ماهانه", price=1000, duration_days=30, data_limit_gb=20, owner_reseller_id=shop)
                for index, shop in enumerate(SHOPS, 1)
            ])
            await session.flush()
            session.add_all([
                UserService(id=index, bot_user_id=1, pg_user_id=77, pg_username=f"u{index}", plan_id=index, shop_id=shop,
                            quota_data_limit_bytes=20 * GB)
                for index, shop in enumerate(SHOPS, 1)
            ])
            await session.commit()
        self.use_panel(FakePanel())
        self.hold = self.start(ADMIN + "hold_user_change", AsyncMock(return_value=None))
        self.start(ADMIN + "shop_charges_at_creation", AsyncMock(return_value=True))
        self.charge = self.start(ADMIN + "charge_shop_changes", AsyncMock(return_value=[]))

    def start(self, target: str, value: Any) -> Any:
        patcher = patch(target, value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def use_panel(self, panel: FakePanel) -> None:
        self.panel = panel
        if hasattr(self, "client"):
            self.client.return_value = panel
            return
        self.client = self.start(ADMIN + "_pg_client_for_bot_service", AsyncMock(return_value=panel))

    async def renew(self, service_id: int, staff: dict | None = None) -> UserService:
        async with self.Session() as session:
            service = await session.get(UserService, service_id)
            await admin_renew_service(session, service, plan=await session.get(Plan, service_id), staff=staff)
        return await self.service(service_id)

    async def service(self, service_id: int) -> UserService:
        async with self.Session() as session:
            return await session.get(UserService, service_id)


class RenewalTests(StaffRenewalCase):
    async def test_the_full_volume_is_given_without_the_right_to_reset_usage(self) -> None:
        for service_id, shop in enumerate(SHOPS, 1):
            with self.subTest(shop=shop):
                self.use_panel(FakePanel())
                service = await self.renew(service_id, NO_RESET_RIGHT)
                self.assertEqual(self.panel.calls, ["modify"])
                self.assertEqual(self.panel.info["data_limit"] - self.panel.info["used_traffic"], 20 * GB)
                self.assertEqual(self.panel.info["status"], "active")
                view = period_view(dict(self.panel.info), service)
                self.assertEqual((view["used_traffic"], view["data_limit"]), (0, 20 * GB))

    async def test_a_shop_pays_for_the_plan_volume_and_holds_the_real_increase(self) -> None:
        for service_id in (2, 3):
            with self.subTest(service_id=service_id):
                self.use_panel(FakePanel())
                await self.renew(service_id)
                [change] = self.charge.await_args.kwargs["changes"]
                self.assertEqual((change.event, change.data_limit_bytes), (ChargeEvent.RENEW, 20 * GB))
                held = self.hold.await_args.kwargs
                self.assertEqual((held["new_limit"], held["resets_usage"]), (32 * GB, False))

    async def test_a_failed_write_leaves_usage_and_period_as_they_were(self) -> None:
        self.panel.fail = {"modify": TimeoutError()}
        with self.assertRaises(TimeoutError):
            await self.renew(2)
        self.assertEqual((self.panel.info["used_traffic"], self.panel.info["data_limit"]), (12 * GB, 20 * GB))
        self.assertIsNone((await self.service(2)).period_used_baseline_bytes)

    async def test_an_account_the_panel_resets_by_itself_keeps_a_plain_limit(self) -> None:
        self.panel.info["data_limit_reset_strategy"] = "month"
        await self.renew(2)
        self.assertEqual(self.panel.calls, ["reset", "modify"])
        self.assertTrue(self.hold.await_args.kwargs["resets_usage"])
        self.assertEqual((self.panel.info["used_traffic"], self.panel.info["data_limit"]), (0, 20 * GB))

    async def test_a_periodic_account_is_refused_or_stopped_before_anything_is_written(self) -> None:
        self.panel.info["data_limit_reset_strategy"] = "month"
        with self.assertRaisesRegex(ValueError, RESET_DENIED):
            await self.renew(2, NO_RESET_RIGHT)
        self.assertEqual(self.panel.calls, [])
        self.panel.fail = {"reset": TimeoutError()}
        with self.assertRaises(TimeoutError):
            await self.renew(2)
        self.assertEqual(self.panel.calls, ["reset"])
        self.assertEqual(self.panel.info["data_limit"], 20 * GB)

    def test_unlimited_stays_unlimited_and_unknown_usage_is_refused(self) -> None:
        self.assertEqual(fresh_period(self.panel.info, 0).data_limit, 0)
        broken = {key: value for key, value in self.panel.info.items() if key != "used_traffic"}
        with self.assertRaisesRegex(ValueError, UNREADABLE):
            fresh_period(broken, GB)


class AdjustTests(StaffRenewalCase):
    async def extend(self, gb: float) -> None:
        async with self.Session() as session:
            await admin_extend_service(session, await session.get(UserService, 2), extra_gb=gb)

    async def test_taking_away_the_whole_volume_never_writes_unlimited(self) -> None:
        for gb in (-20, -25):
            with self.subTest(gb=gb), self.assertRaisesRegex(ValueError, REMOVES_WHOLE_VOLUME):
                await self.extend(gb)
        self.assertEqual(self.panel.calls, [])

    async def test_more_volume_never_cuts_an_unlimited_service(self) -> None:
        self.panel.info["data_limit"] = 0
        with self.assertRaisesRegex(ValueError, UNLIMITED_HAS_NO_BALANCE):
            await self.extend(5)
        self.assertEqual(self.panel.calls, [])
