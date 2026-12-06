"""Mini App service controls: hand a service on, pause it, and add a service bought outside the bot."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.miniapp_service_controls import register_miniapp_service_controls
from app.db.models import Base, BotUser, Plan, ServiceFreeze, ServiceTransfer, UserService
from app.services.miniapp_shop import MiniScope
from app.services.service_controls import import_offered, service_controls
from app.services.service_import import ImportOutcome, ImportResult, Reason, ServiceImportError
from app.services.service_transfer import token_hash
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine

CUSTOMER, OTHER, SHOP = 1, 2, 3
SECRET_LINK = "https://sub.example.com/sub/Secret-Token-123456"
UI = {
    "service_transfer_enabled": "1", "service_transfer_plans": "all", "service_transfer_link_hours": "12",
    "service_freeze_enabled": "1", "service_freeze_plans": "all", "service_freeze_max_days": "10",
    "service_import_enabled": "1", "service_import_button_placement": "services",
}


class ControlsCase(unittest.IsolatedAsyncioTestCase):
    scope_shop: int | None = None

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all([
            BotUser(id=CUSTOMER, telegram_id=101, referral_code="a", role="user"),
            BotUser(id=OTHER, telegram_id=102, referral_code="b", role="user"),
            BotUser(id=SHOP, telegram_id=103, referral_code="s", role="reseller"),
        ])
        await self.session.flush()
        self.session.add_all([Plan(id=1, name="month", price=100), Plan(id=2, name="trial", price=0, is_trial=True)])
        await self.session.flush()
        self.session.add_all([
            UserService(id=10, bot_user_id=CUSTOMER, plan_id=1, pg_user_id=110, pg_username="mine"),
            UserService(id=11, bot_user_id=CUSTOMER, plan_id=1, pg_user_id=111, pg_username="shop", shop_id=SHOP),
            UserService(id=12, bot_user_id=CUSTOMER, plan_id=2, pg_user_id=112, pg_username="trial"),
            UserService(id=20, bot_user_id=OTHER, plan_id=1, pg_user_id=120, pg_username="theirs"),
        ])
        await self.session.commit()
        self.shop_token = set_shop_reseller_id(self.scope_shop)
        self.ui = dict(UI)
        self.bot_username = "pgclock_test_bot"

        async def load_user(_session, request: Request) -> BotUser:
            request.state.mini_scope = MiniScope(shop_id=self.scope_shop)
            return await self.session.get(BotUser, CUSTOMER)

        async def scope_ui(*_args) -> dict:
            return self.ui

        async def bot_username(*_args) -> str:
            return self.bot_username

        self.patches = [
            patch("app.api.miniapp_service_controls.load_mini_user", AsyncMock(side_effect=load_user)),
            patch("app.api.miniapp_service_controls._scope_ui", AsyncMock(side_effect=scope_ui)),
            patch("app.api.miniapp_service_controls.shop_bot_username", AsyncMock(side_effect=bot_username)),
        ]
        for p in self.patches:
            p.start()
        app = FastAPI()

        async def get_db():
            yield self.session

        register_miniapp_service_controls(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        for p in reversed(self.patches):
            p.stop()
        reset_shop_reseller_id(self.shop_token)
        await self.session.close()
        await self.engine.dispose()

    async def post(self, path: str, body: object | None = None) -> httpx.Response:
        return await self.client.post(path, json={} if body is None else body)

    async def transfers(self) -> list[ServiceTransfer]:
        self.session.expire_all()
        return list(await self.session.scalars(select(ServiceTransfer)))


class TransferRouteTests(ControlsCase):
    async def test_the_owner_gets_a_one_time_bot_link_and_only_its_hash_is_stored(self) -> None:
        response = await self.post("/api/mini/service/10/transfer")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        link = response.json()["link"]
        prefix = f"https://t.me/{self.bot_username}?start=tr_"
        self.assertTrue(link.startswith(prefix))
        [row] = await self.transfers()
        self.assertEqual((row.service_id, row.shop_id, row.status), (10, None, "open"))
        self.assertEqual(row.token_hash, token_hash(link[len(prefix):]))

    async def test_a_second_link_while_one_is_open_is_refused(self) -> None:
        self.assertEqual((await self.post("/api/mini/service/10/transfer")).status_code, 200)
        second = await self.post("/api/mini/service/10/transfer")
        self.assertEqual(second.status_code, 400)
        self.assertEqual(len(await self.transfers()), 1)

    async def test_no_link_is_made_when_the_bot_username_is_unknown(self) -> None:
        self.bot_username = ""
        self.assertEqual((await self.post("/api/mini/service/10/transfer")).status_code, 503)
        self.assertEqual(await self.transfers(), [])

    async def test_another_customers_another_shops_or_a_trial_service_cannot_be_handed_on(self) -> None:
        for service_id in (20, 11, 999, 0, 2**31):
            with self.subTest(service_id=service_id):
                self.assertEqual((await self.post(f"/api/mini/service/{service_id}/transfer")).status_code, 404)
        self.assertEqual((await self.post("/api/mini/service/12/transfer")).status_code, 400)
        self.ui["service_transfer_enabled"] = "0"
        self.assertEqual((await self.post("/api/mini/service/10/transfer")).status_code, 400)
        self.assertEqual(await self.transfers(), [])

    async def test_cancel_closes_the_open_link_once(self) -> None:
        await self.post("/api/mini/service/10/transfer")
        first = await self.post("/api/mini/service/10/transfer/cancel")
        self.assertEqual((first.status_code, first.json()["cancelled"]), (200, True))
        again = await self.post("/api/mini/service/10/transfer/cancel")
        self.assertEqual((again.status_code, again.json()["cancelled"]), (200, False))
        self.assertEqual([row.status for row in await self.transfers()], ["cancelled"])
        self.assertEqual((await self.post("/api/mini/service/20/transfer/cancel")).status_code, 404)


class ShopTransferRouteTests(ControlsCase):
    scope_shop = SHOP

    async def test_a_shops_mini_app_hands_on_only_that_shops_service(self) -> None:
        self.assertEqual((await self.post("/api/mini/service/10/transfer")).status_code, 404)
        response = await self.post("/api/mini/service/11/transfer")
        self.assertEqual(response.status_code, 200)
        [row] = await self.transfers()
        self.assertEqual((row.service_id, row.shop_id), (11, SHOP))


class FreezeRouteTests(ControlsCase):
    async def test_a_pause_passes_the_days_and_the_shop_to_the_freeze_service(self) -> None:
        row = SimpleNamespace(status="frozen")
        with patch("app.api.miniapp_service_controls.start_freeze", AsyncMock(return_value=row)) as start:
            response = await self.post("/api/mini/service/10/freeze", {"days": 7})
        self.assertEqual((response.status_code, response.json()["frozen"]), (200, True))
        self.assertEqual((start.await_args.args[2], start.await_args.kwargs["days"], start.await_args.kwargs["shop_id"]), (10, 7, None))

    async def test_days_must_be_a_whole_number(self) -> None:
        with patch("app.api.miniapp_service_controls.start_freeze", AsyncMock()) as start:
            for bad in ("7", 7.0, True, None, [7]):
                with self.subTest(bad=bad):
                    self.assertEqual((await self.post("/api/mini/service/10/freeze", {"days": bad})).status_code, 400)
        start.assert_not_awaited()

    async def test_the_freeze_rules_answer_with_their_own_message(self) -> None:
        refusal = ValueError("مدت توقف باید بین ۱ و ۱۰ روز باشد")
        with patch("app.api.miniapp_service_controls.start_freeze", AsyncMock(side_effect=refusal)):
            response = await self.post("/api/mini/service/10/freeze", {"days": 99})
        self.assertEqual((response.status_code, response.json()["detail"]), (400, str(refusal)))

    async def test_another_customers_service_is_never_paused_or_resumed(self) -> None:
        with patch("app.api.miniapp_service_controls.start_freeze", AsyncMock()) as start, \
                patch("app.api.miniapp_service_controls.resume_freeze", AsyncMock()) as resume:
            for service_id in (20, 11):
                with self.subTest(service_id=service_id):
                    self.assertEqual((await self.post(f"/api/mini/service/{service_id}/freeze", {"days": 3})).status_code, 404)
                    self.assertEqual((await self.post(f"/api/mini/service/{service_id}/resume")).status_code, 404)
        start.assert_not_awaited()
        resume.assert_not_awaited()

    async def test_resume_reports_whether_the_panel_change_is_done(self) -> None:
        for status, resumed in (("done", True), ("resuming", False)):
            with self.subTest(status=status), patch(
                "app.api.miniapp_service_controls.resume_freeze", AsyncMock(return_value=SimpleNamespace(status=status))
            ):
                response = await self.post("/api/mini/service/10/resume")
                self.assertEqual((response.status_code, response.json()["resumed"]), (200, resumed))


class ImportRouteTests(ControlsCase):
    def result(self, outcome: ImportOutcome, **extra) -> ImportResult:
        service = SimpleNamespace(id=30) if outcome != ImportOutcome.PENDING_APPROVAL else None
        return ImportResult(outcome=outcome, service=service, info={"username": "found"}, **extra)

    async def test_an_added_service_returns_its_id_and_never_the_link(self) -> None:
        with patch("app.api.miniapp_service_controls.import_existing_service",
                   AsyncMock(return_value=self.result(ImportOutcome.ADDED))) as run:
            response = await self.post("/api/mini/services/import", {"link": f"  {SECRET_LINK}  "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["outcome"], response.json()["service_id"]), ("added", 30))
        self.assertNotIn("Secret-Token", response.text)
        self.assertEqual((run.await_args.kwargs["raw_link"], run.await_args.kwargs["shop_id"]), (SECRET_LINK, None))

    async def test_a_new_request_alerts_the_staff_once_and_a_repeat_stays_quiet(self) -> None:
        for new_request, alerts in ((True, 1), (False, 0)):
            pending = self.result(ImportOutcome.PENDING_APPROVAL, request_id=5, new_request=new_request)
            with self.subTest(new_request=new_request), \
                    patch("app.api.miniapp_service_controls.import_existing_service", AsyncMock(return_value=pending)), \
                    patch("app.api.miniapp_service_controls.open_notify_bot_for_user",
                          AsyncMock(return_value=(SimpleNamespace(session=SimpleNamespace(close=AsyncMock())), True))), \
                    patch("app.api.miniapp_service_controls.notify_service_import_request", AsyncMock()) as notify:
                response = await self.post("/api/mini/services/import", {"link": SECRET_LINK})
                self.assertEqual((response.status_code, response.json()["service_id"]), (200, None))
                self.assertEqual(notify.await_count, alerts)

    async def test_off_empty_oversized_or_non_text_links_are_refused_before_any_check(self) -> None:
        with patch("app.api.miniapp_service_controls.import_existing_service", AsyncMock()) as run:
            for bad in ("", "   ", 5, None, "x" * 2049):
                with self.subTest(bad=bad if not isinstance(bad, str) else len(bad)):
                    self.assertEqual((await self.post("/api/mini/services/import", {"link": bad})).status_code, 400)
            self.ui["service_import_enabled"] = "0"
            self.assertEqual((await self.post("/api/mini/services/import", {"link": SECRET_LINK})).status_code, 403)
        run.assert_not_awaited()

    async def test_a_refusal_shows_the_generic_message(self) -> None:
        refusal = ServiceImportError("این لینک قابل افزودن نیست.", Reason.ALREADY_TAKEN)
        with patch("app.api.miniapp_service_controls.import_existing_service", AsyncMock(side_effect=refusal)):
            response = await self.post("/api/mini/services/import", {"link": SECRET_LINK})
        self.assertEqual((response.status_code, response.json()["detail"]), (400, "این لینک قابل افزودن نیست."))
        self.assertNotIn("Secret-Token", response.text)


class ServiceControlsTests(ControlsCase):
    async def controls(self, service_id: int) -> dict:
        service = await self.session.get(UserService, service_id)
        return (await service_controls(self.session, service, self.ui)).as_dict()

    async def test_a_paid_service_offers_pause_and_transfer_with_the_shop_limits(self) -> None:
        controls = await self.controls(10)
        self.assertEqual((controls["transfer"], controls["freeze"], controls["transfer_hours"]), ("start", "pause", 12))
        self.assertEqual(controls["freeze_days"], [3, 7, 10])
        self.assertIsNone(controls["freeze_state"])

    async def test_a_trial_or_switched_off_shop_offers_neither(self) -> None:
        trial = await self.controls(12)
        self.assertEqual((trial["transfer"], trial["freeze"]), (None, None))
        self.ui.update({"service_transfer_enabled": "0", "service_freeze_enabled": "0"})
        off = await self.controls(10)
        self.assertEqual((off["transfer"], off["freeze"], off["freeze_days"]), (None, None, []))

    async def test_a_paused_service_offers_resume_and_no_transfer(self) -> None:
        resume_by = datetime.now(timezone.utc) + timedelta(days=3)
        self.session.add(ServiceFreeze(service_id=10, user_id=CUSTOMER, status="frozen", remaining_seconds=86400, resume_by=resume_by))
        await self.session.commit()
        controls = await self.controls(10)
        self.assertEqual((controls["transfer"], controls["freeze"], controls["freeze_days"]), (None, "resume", []))
        self.assertTrue(controls["freeze_state"]["frozen"])
        self.assertEqual(datetime.fromisoformat(controls["freeze_state"]["resume_by"]), resume_by)

    async def test_an_open_link_can_still_be_cancelled_after_transfers_were_switched_off(self) -> None:
        await self.post("/api/mini/service/10/transfer")
        self.ui["service_transfer_enabled"] = "0"
        self.assertEqual((await self.controls(10))["transfer"], "cancel")

    def test_the_import_button_follows_the_switch_and_its_placement(self) -> None:
        self.assertTrue(import_offered(UI))
        self.assertFalse(import_offered({**UI, "service_import_enabled": "0"}))
        self.assertFalse(import_offered({**UI, "service_import_button_placement": "offer"}))


if __name__ == "__main__":
    unittest.main()
