"""Mini App ticket desk: who answers which tickets, one reply per tap, closing once, and today's sales."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.miniapp_staff_desk import register_miniapp_staff_desk
from app.db.models import Base, BotUser, Order, ResellerProfile, Ticket, TicketCannedReply, TicketMessage
from app.services.dashboard_trend import today_summary
from app.services.miniapp_shop import MiniScope
from app.services.staff_ticket_desk import REPLY_MAX, StaffDesk, desk_reply, has_staff_desk
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine

ADMIN, OWNER, OWNER_NO_PERM, OTHER_OWNER, CUSTOMER, OTHER_CUSTOMER = 1, 3, 4, 7, 5, 6
HOSTILE = "<b>bold</b>"


class DeskCase(unittest.IsolatedAsyncioTestCase):
    caller_id = ADMIN
    shop_scope: int | None = None

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.Session()
        self.session.add_all([
            BotUser(id=ADMIN, telegram_id=901, referral_code="adm", role="admin", full_name="مدیر"),
            BotUser(id=OWNER, telegram_id=903, referral_code="own", role="reseller"),
            BotUser(id=OWNER_NO_PERM, telegram_id=904, referral_code="own2", role="reseller"),
            BotUser(id=OTHER_OWNER, telegram_id=907, referral_code="own3", role="reseller"),
            BotUser(id=CUSTOMER, telegram_id=905, referral_code="cus", role="user", full_name="علی رضایی"),
            BotUser(id=OTHER_CUSTOMER, telegram_id=906, referral_code="cus2", role="user"),
            ResellerProfile(user_id=OWNER, web_permissions='["tickets"]'),
            ResellerProfile(user_id=OWNER_NO_PERM, web_permissions='["orders"]'),
            ResellerProfile(user_id=OTHER_OWNER, web_permissions='["tickets"]'),
        ])
        await self.session.flush()
        self.session.add_all([
            Ticket(id=10, user_id=CUSTOMER, subject="کندی", status="open"),
            Ticket(id=11, user_id=CUSTOMER, subject="پاسخ‌داده", status="answered"),
            Ticket(id=12, user_id=CUSTOMER, subject="بسته", status="closed"),
            Ticket(id=20, user_id=OTHER_CUSTOMER, subject="فروشگاه", status="open", reseller_id=OWNER),
            Ticket(id=30, user_id=OTHER_CUSTOMER, subject="فروشگاه دیگر", status="open", reseller_id=OTHER_OWNER),
            TicketCannedReply(shop_id=None, title="سلام", body="سلام {name}، تیکت {ticket} بررسی شد."),
            TicketCannedReply(shop_id=OWNER, title="فروشگاه", body="پاسخ فروشگاه"),
        ])
        await self.session.flush()
        self.session.add_all([
            TicketMessage(ticket_id=10, sender_id=905, is_staff=False, body=HOSTILE),
            TicketMessage(ticket_id=10, sender_id=901, is_staff=True, is_internal=True, body="یادداشت"),
        ])
        await self.session.commit()
        self.shop_token = set_shop_reseller_id(self.shop_scope)
        self.bot = SimpleNamespace(session=SimpleNamespace(close=AsyncMock()))
        self.open_bot = AsyncMock(return_value=(self.bot, True))
        self.notify = AsyncMock()

        async def load_user(session, request: Request) -> BotUser:
            request.state.mini_scope = MiniScope(shop_id=self.shop_scope)
            return await session.scalar(select(BotUser).where(BotUser.id == self.caller_id))

        self.patches = [
            patch("app.services.bot_principal_identity._admin_ids_set", return_value=frozenset({901})),
            patch("app.api.miniapp_staff_desk.load_mini_user", AsyncMock(side_effect=load_user)),
            patch("app.services.miniapp_auth.is_bot_platform_admin", side_effect=lambda u: u.role == "admin"),
            patch("app.api.miniapp_staff_desk.open_notify_bot_for_user", self.open_bot),
            patch("app.services.staff_ticket_desk.notify_ticket_message", self.notify),
            patch("app.services.staff_ticket_desk.retire_ticket_notices", AsyncMock(return_value=0)),
        ]
        for p in self.patches:
            p.start()
        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        register_miniapp_staff_desk(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        for p in reversed(self.patches):
            p.stop()
        reset_shop_reseller_id(self.shop_token)
        await self.session.close()
        await self.engine.dispose()

    async def ticket(self, ticket_id: int) -> Ticket:
        async with self.Session() as session:
            return await session.get(Ticket, ticket_id)

    async def messages(self, ticket_id: int) -> list[TicketMessage]:
        async with self.Session() as session:
            return list(await session.scalars(select(TicketMessage).where(TicketMessage.ticket_id == ticket_id).order_by(TicketMessage.id)))

    def reply(self, ticket_id: int, body: object = "پاسخ ما"):
        return self.client.post(f"/api/mini/desk/tickets/{ticket_id}/reply", json={"body": body})


class PlatformDeskTests(DeskCase):
    async def test_the_admin_lists_platform_tickets_by_tab_never_a_shops(self) -> None:
        waiting = (await self.client.get("/api/mini/desk/tickets")).json()
        self.assertEqual([t["id"] for t in waiting["items"]], [10])
        self.assertEqual((waiting["items"][0]["customer"], waiting["total"]), ("علی رضایی", 1))
        self.assertIn("tags", waiting["items"][0])
        answered = (await self.client.get("/api/mini/desk/tickets?tab=answered")).json()
        self.assertEqual([t["id"] for t in answered["items"]], [11])
        self.assertEqual((await self.client.get("/api/mini/desk/tickets?tab=closed")).status_code, 400)

    async def test_the_list_pages_with_its_cursor(self) -> None:
        self.session.add_all([Ticket(user_id=CUSTOMER, subject=f"t{i}", status="open") for i in range(16)])
        await self.session.commit()
        first = (await self.client.get("/api/mini/desk/tickets")).json()
        self.assertEqual((len(first["items"]), first["total"]), (15, 17))
        second = (await self.client.get(f"/api/mini/desk/tickets?before={first['next_before']}")).json()
        self.assertEqual(len(second["items"]), 2)
        self.assertEqual((second["next_before"], second["total"]), (None, None))
        self.assertFalse({t["id"] for t in first["items"]} & {t["id"] for t in second["items"]})

    async def test_the_thread_shows_notes_marked_and_fills_canned_replies(self) -> None:
        body = (await self.client.get("/api/mini/desk/tickets/10")).json()
        self.assertEqual([(m["body"], m["internal"]) for m in body["messages"]], [(HOSTILE, False), ("یادداشت", True)])
        self.assertEqual([(c["title"], c["body"]) for c in body["canned"]], [("سلام", "سلام علی، تیکت ۱۰ بررسی شد.")])
        self.assertEqual(body["reply_max"], REPLY_MAX)

    async def test_a_shops_ticket_is_not_found_for_the_admin(self) -> None:
        for ticket_id in (20, 30):
            self.assertEqual((await self.client.get(f"/api/mini/desk/tickets/{ticket_id}")).status_code, 404)
            self.assertEqual((await self.reply(ticket_id)).status_code, 404)
            self.assertEqual((await self.client.post(f"/api/mini/desk/tickets/{ticket_id}/close")).status_code, 404)
        self.assertEqual(len(await self.messages(20)), 0)
        self.assertEqual((await self.ticket(30)).status, "open")

    async def test_a_reply_is_saved_answers_the_ticket_and_tells_the_customer_after(self) -> None:
        response = await self.reply(10, "  پاسخ ما  ")
        self.assertEqual(response.json()["repeated"], False)
        self.assertEqual((await self.ticket(10)).status, "answered")
        last = (await self.messages(10))[-1]
        self.assertEqual((last.body, last.is_staff, last.is_internal, last.sender_id), ("پاسخ ما", True, False, 901))
        self.notify.assert_awaited_once()
        self.assertEqual(self.notify.await_args.kwargs["ticket_user_id"], CUSTOMER)
        self.assertIsNone(self.notify.await_args.kwargs["ticket_reseller_id"])
        self.bot.session.close.assert_awaited()

    async def test_marks_in_a_reply_reach_the_customer_as_formatting(self) -> None:
        await self.reply(10, "**ok** [docs](https://example.com) <i>")
        last = (await self.messages(10))[-1]
        self.assertEqual(last.body, "ok docs (https://example.com) <i>")
        self.assertEqual(last.body_html, '<b>ok</b> <a href="https://example.com">docs</a> &lt;i&gt;')
        self.assertEqual(self.notify.await_args.kwargs["answer"].body_html, last.body_html)

    async def test_the_same_reply_twice_is_saved_and_sent_once(self) -> None:
        first, second = await asyncio.gather(self.reply(10), self.reply(10))
        self.assertEqual(sorted(r.json()["repeated"] for r in (first, second)), [False, True])
        self.assertEqual([m.body for m in await self.messages(10)].count("پاسخ ما"), 1)
        self.assertEqual(self.notify.await_count, 1)

    async def test_a_reply_waits_for_one_in_progress_and_then_does_not_repeat_it(self) -> None:
        admin = await self.session.get(BotUser, ADMIN)
        async with self.Session() as first:
            # The first tap holds the ticket row while it writes.
            await first.scalar(select(Ticket).where(Ticket.id == 10).with_for_update())
            second = asyncio.create_task(self.reply(10))
            await asyncio.sleep(0.3)
            self.assertFalse(second.done(), "the second tap waits for the first to finish")
            first.add(TicketMessage(ticket_id=10, sender_id=int(admin.telegram_id), is_staff=True, body="پاسخ ما"))
            await first.commit()
        self.assertTrue((await second).json()["repeated"])
        self.assertEqual([m.body for m in await self.messages(10)].count("پاسخ ما"), 1)

    async def test_a_reply_after_the_repeat_window_is_saved_again(self) -> None:
        desk = StaffDesk(user=await self.session.get(BotUser, ADMIN), shop_id=None)
        await desk_reply(self.session, desk, 10, "پاسخ ما")
        later = datetime.now(timezone.utc) + timedelta(minutes=2)
        self.assertFalse((await desk_reply(self.session, desk, 10, "پاسخ ما", now=later)).repeated)

    async def test_bad_replies_are_refused_and_save_nothing(self) -> None:
        for body in ("   ", 7, None, "x" * (REPLY_MAX + 1)):
            self.assertEqual((await self.reply(10, body)).status_code, 400, body)
        self.assertEqual((await self.reply(12)).status_code, 400)
        self.assertEqual((await self.client.post("/api/mini/desk/tickets/0/reply", json={"body": "x"})).status_code, 404)
        self.assertEqual(len(await self.messages(10)), 2)
        self.notify.assert_not_awaited()

    async def test_a_failed_notice_still_keeps_the_reply(self) -> None:
        self.notify.side_effect = RuntimeError("telegram down")
        self.assertEqual((await self.reply(10)).status_code, 200)
        self.assertEqual((await self.ticket(10)).status, "answered")

    async def test_closing_twice_closes_once(self) -> None:
        first = (await self.client.post("/api/mini/desk/tickets/10/close")).json()
        second = (await self.client.post("/api/mini/desk/tickets/10/close")).json()
        self.assertEqual((first["closed"], second["closed"]), (True, False))
        self.assertEqual((await self.ticket(10)).status, "closed")


class ShopOwnerDeskTests(DeskCase):
    caller_id = OWNER

    async def test_a_shop_owner_answers_only_their_shops_tickets(self) -> None:
        listed = (await self.client.get("/api/mini/desk/tickets")).json()
        self.assertEqual([t["id"] for t in listed["items"]], [20])
        self.assertEqual([c["title"] for c in (await self.client.get("/api/mini/desk/tickets/20")).json()["canned"]], ["فروشگاه"])
        for ticket_id in (10, 30):
            self.assertEqual((await self.reply(ticket_id)).status_code, 404)
        self.assertEqual((await self.reply(20)).status_code, 200)
        self.assertEqual(self.notify.await_args.kwargs["ticket_reseller_id"], OWNER)


class NoPermissionDeskTests(DeskCase):
    caller_id = OWNER_NO_PERM

    async def test_an_owner_without_the_tickets_permission_has_no_desk(self) -> None:
        self.assertEqual((await self.client.get("/api/mini/desk/tickets")).status_code, 403)
        self.assertFalse(await has_staff_desk(self.session, await self.session.get(BotUser, OWNER_NO_PERM), shop_scope_id=None))


class CustomerDeskTests(DeskCase):
    caller_id = CUSTOMER

    async def test_a_customer_has_no_desk(self) -> None:
        self.assertEqual((await self.client.get("/api/mini/desk/tickets")).status_code, 403)
        self.assertEqual((await self.reply(10)).status_code, 403)
        self.assertEqual(len(await self.messages(10)), 2)


class ShopMiniAppDeskTests(DeskCase):
    caller_id = OWNER
    shop_scope = OWNER

    async def test_the_shops_own_mini_app_serves_its_owner(self) -> None:
        self.assertEqual([t["id"] for t in (await self.client.get("/api/mini/desk/tickets")).json()["items"]], [20])


class ForeignShopMiniAppDeskTests(DeskCase):
    caller_id = ADMIN
    shop_scope = OWNER

    async def test_the_platform_admin_has_no_desk_in_a_shops_mini_app(self) -> None:
        self.assertEqual((await self.client.get("/api/mini/desk/tickets")).status_code, 403)
        self.assertEqual((await self.reply(20)).status_code, 403)


class TodaySummaryTests(DeskCase):
    async def test_today_counts_delivered_orders_of_this_desk_only(self) -> None:
        now = datetime.now(timezone.utc)
        self.session.add_all([
            Order(user_id=CUSTOMER, amount=100_000, status="delivered", created_at=now),
            Order(user_id=CUSTOMER, amount=40_000, status="delivered", created_at=now),
            Order(user_id=CUSTOMER, amount=900_000, status="rejected", created_at=now),
            Order(user_id=CUSTOMER, amount=70_000, status="delivered", created_at=now, reseller_id=OWNER),
        ])
        await self.session.commit()
        platform = await today_summary(self.session, reseller_id=None)
        self.assertEqual((platform["revenue"], platform["orders"]), (140_000, 2))
        shop = await today_summary(self.session, reseller_id=OWNER)
        self.assertEqual((shop["revenue"], shop["orders"]), (70_000, 1))
        self.assertIsNone(shop["change_pct"])


if __name__ == "__main__":
    unittest.main()
