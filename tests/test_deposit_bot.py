"""Deposits in the bots: looking a receipt up, registering it once, delivering it and approving from its screen.

The taps go through the real dispatcher, so permissions, prompts and saving run unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import BotUser, DepositRecord, Payment, Plan
from app.services import bot_feedback_texts as feedback
from app.services.deposit_matching import ReceiptMarks
from tests.test_trust_bot import BUYER, HOSTILE, OTHER, SHOP, STRANGER, TrustBotCase

USE = "dashboard,users,payments,deposits,customer_services"
MANAGE = USE + ",deposit_override"
RECEIPT = "واریز مبلغ ۲۵۰,۰۰۰ تومان\nشماره پیگیری: ۱۲۳۴۵۶"
MARKS = ReceiptMarks("tg-9", "cd" * 32)


class DepositBotCase(TrustBotCase):
    async def open(self, permissions: str = USE) -> None:
        await self.open_shop(permissions)

    async def records(self) -> list[DepositRecord]:
        async with self.sim.Session() as session:
            return list(await session.scalars(select(DepositRecord).order_by(DepositRecord.id)))

    async def write_receipt(self, text: str = RECEIPT) -> None:
        await self.tap("dep:n")
        await self.sim.type(text)

    async def register(self) -> int:
        await self.write_receipt()
        await self.tap("dep:S:new")
        return int((await self.records())[-1].id)

    async def waiting(self, payment_id: int = 20, user: int = BUYER, shop: int | None = SHOP) -> int:
        async with self.sim.Session() as session:
            session.add(Payment(
                id=payment_id, user_id=user, amount=250_000, method="card", status="pending", is_wallet_topup=True,
                wallet_shop_id=shop, receipt_file_id="photo",
            ))
            await session.commit()
        return payment_id

    async def status_of(self, payment_id: int) -> str:
        async with self.sim.Session() as session:
            return (await session.get(Payment, payment_id)).status


class RegisterTests(DepositBotCase):
    async def test_a_pasted_receipt_is_read_checked_and_registered_once(self) -> None:
        await self.open()
        await self.tap("nv:res:grp:sales")
        self.assertIn("dep:l:all:1", self.data())
        await self.tap("dep:l:all:1")
        await self.write_receipt()
        self.assertIn("۲۵۰,۰۰۰", self.last().text)
        self.assertIn("123456", self.last().text)
        form = self.last()
        await self.sim._tap(form, "dep:S:new")
        await self.sim._tap(form, "dep:S:new")
        (record,) = await self.records()
        self.assertEqual((record.shop_id, record.source, record.amount, record.tracking_number), (SHOP, "manual", 250_000, "123456"))

    async def test_a_sent_photo_is_remembered_by_its_marks(self) -> None:
        await self.open()
        with patch("app.bot.handlers.deposit_new_bot.download_receipt_marks", AsyncMock(return_value=MARKS)):
            for _ in range(2):
                await self.tap("dep:n")
                await self.sim.send_photo()
                await self.tap("dep:e:amount")
                await self.sim.type("۲۵۰٬۰۰۰")
                if not await self.records():
                    await self.tap("dep:S:new")
        self.assertIn("مصرف شده", self.last().text)
        self.assertEqual([record.amount for record in await self.records()], [250_000])

    async def test_a_used_deposit_offers_no_registration_without_the_override(self) -> None:
        await self.open()
        record_id = await self.register()
        await self.write_receipt()
        self.assertIn("مصرف شده", self.last().text)
        self.assertIn(f"dep:v:{record_id}", self.data())
        self.assertNotIn("dep:k:S", self.data())
        self.assertNotIn("dep:k:O", self.data())
        await self.tap("dep:S:new")
        await self.tap("dep:O:new")
        self.assertEqual(len(await self.records()), 1)

    async def test_the_override_asks_for_a_reason(self) -> None:
        await self.open(MANAGE)
        await self.register()
        await self.write_receipt()
        await self.change("dep:O:new", "یک واریز برای دو سرویس")
        self.assertEqual((await self.records())[-1].reuse_note, "یک واریز برای دو سرویس")

    async def test_fields_are_typed_picked_and_cleared_and_names_are_escaped(self) -> None:
        await self.open()
        await self.write_receipt()
        await self.tap("dep:e:customer_label")
        await self.sim.type(HOSTILE)
        self.assertIn("&lt;b&gt;Eve", self.last().text)
        await self.tap("dep:e:paid_on")
        await self.sim.tap("امروز")
        await self.tap("dep:e:tracking_number")
        await self.sim.tap("پاک کردن")
        self.assertNotIn("123456", self.last().text)
        self.assertNotIn("dep:k:S", self.data())
        await self.tap("dep:e:tracking_number")
        await self.sim.type("!!")
        await self.sim.type("654321")
        await self.tap("dep:k:S")
        await self.tap("dep:S:renew")
        (record,) = await self.records()
        self.assertEqual((record.purpose, record.tracking_number, record.customer_label), ("renew", "654321", HOSTILE))
        self.assertIsNotNone(record.paid_on)

    async def test_cancel_returns_to_the_draft_and_keeps_it(self) -> None:
        await self.open()
        await self.write_receipt()
        await self.tap("dep:e:note")
        await self.sim.tap("انصراف")
        self.assertIn("dep:k:S", self.data())
        self.assertIn("123456", self.last().text)

    async def test_without_the_permission_nothing_opens(self) -> None:
        await self.open("dashboard,users,payments")
        await self.tap("nv:res:grp:sales")
        self.assertNotIn("dep:l:all:1", self.data())
        for data in ("dep:l:all:1", "dep:n", "dep:S:new", "dep:k:S", "dep:z:0:0", "dep:x:0", "dep:Q:0:0:1:5", "dep:w:1", "dep:K:1", "dep:v:1", "dep:d:1"):
            await self.tap(data)
            self.assertEqual(self.sim.telegram.alerts[-1], feedback.NO_ACCESS)

    async def test_the_owner_opens_deposits_from_the_sales_hub(self) -> None:
        await self.open_platform()
        await self.tap("nv:adm:plans")
        self.assertIn("dep:l:all:1", self.data())
        await self.register()
        self.assertIsNone((await self.records())[0].shop_id)


class RecordTests(DepositBotCase):
    async def test_another_shops_record_cannot_be_opened_or_released(self) -> None:
        await self.open(MANAGE)
        async with self.sim.Session() as session:
            session.add(DepositRecord(id=77, shop_id=OTHER, source="manual", amount=5, actor="x", customer_label="دیگری"))
            await session.commit()
        await self.tap("dep:l:all:1")
        self.assertNotIn("dep:v:77", self.data())
        await self.tap("dep:v:77")
        self.assertNotIn("دیگری", self.last().text)
        await self.change("dep:R:77")
        self.assertEqual((await self.records())[0].status, "used")

    async def test_releasing_needs_its_permission_and_a_reason(self) -> None:
        await self.open()
        record_id = await self.register()
        self.assertNotIn(f"dep:R:{record_id}", self.data())
        await self.tap(f"dep:R:{record_id}")
        self.assertEqual(self.sim.telegram.alerts[-1], feedback.NO_ACCESS)
        await self.sim.grant_shop(MANAGE)
        await self.tap(f"dep:v:{record_id}")
        await self.change(f"dep:R:{record_id}", "اشتباه ثبت شد")
        self.assertEqual(((await self.records())[0].status, (await self.records())[0].release_note), ("released", "اشتباه ثبت شد"))


class DeliveryTests(DepositBotCase):
    async def prepare(self) -> int:
        await self.open()
        async with self.sim.Session() as session:
            session.add_all([Plan(id=61, name="ماهانه", price=1, owner_reseller_id=SHOP), Plan(id=62, name="دیگری", price=1, owner_reseller_id=OTHER)])
            await session.commit()
        staff = {
            "role": "reseller", "bot_user_id": SHOP, "permissions": USE.split(","), "username": "ربات",
            "pg_user_actions": {"create": True, "update": True},
        }
        rights = patch("app.bot.handlers.deposit_delivery_bot.shop_bot_panel_staff", AsyncMock(return_value=staff))
        rights.start()
        self.addCleanup(rights.stop)
        return await self.register()

    async def test_a_hand_sale_is_delivered_once_after_confirming(self) -> None:
        record_id = await self.prepare()
        await self.tap(f"dep:d:{record_id}")
        await self.sim.type("9007")
        await self.tap(f"dep:c:{record_id}:{BUYER}:n")
        self.assertIn(f"dep:o:{record_id}:{BUYER}:n:61", self.data())
        self.assertNotIn(f"dep:o:{record_id}:{BUYER}:n:62", self.data())
        await self.tap(f"dep:o:{record_id}:{BUYER}:n:61")
        confirm = self.last()
        with patch("app.services.deposit_delivery.admin_provision_service", AsyncMock(side_effect=self.service)) as create:
            for _ in range(2):
                await self.sim._tap(confirm, f"dep:G:{record_id}:{BUYER}:n:61")
        create.assert_awaited_once()
        self.assertEqual((await self.records())[0].delivery_status, "delivered")

    async def test_a_delivery_with_no_plan_says_so(self) -> None:
        record_id = await self.prepare()
        async with self.sim.Session() as session:
            (await session.get(Plan, 61)).is_active = False
            await session.commit()
        await self.tap(f"dep:c:{record_id}:{BUYER}:n")
        self.assertIn("پلن فعالی برای ساخت سرویس نیست", self.last().text or "")

    async def service(self, session, *_args, **_kw):
        from app.db.models import UserService

        service = UserService(bot_user_id=BUYER, pg_username="new", shop_id=SHOP)
        session.add(service)
        await session.commit()
        return SimpleNamespace(id=service.id, pg_user_id=70, pg_username="new")

    async def test_a_strangers_customer_or_plan_is_refused(self) -> None:
        record_id = await self.prepare()
        await self.tap(f"dep:d:{record_id}")
        await self.sim.type("9008")
        self.assertNotIn(f"dep:c:{record_id}:{STRANGER}:n", self.data())
        with patch("app.services.deposit_delivery.admin_provision_service", AsyncMock()) as create:
            await self.tap(f"dep:G:{record_id}:{STRANGER}:n:61")
            await self.tap(f"dep:G:{record_id}:{BUYER}:n:62")
        create.assert_not_awaited()
        self.assertIsNone((await self.records())[0].delivery_status)


class ReviewTests(DepositBotCase):
    async def test_a_used_receipt_is_refused_and_its_screen_opens(self) -> None:
        await self.open()
        await self.register()
        payment_id = await self.waiting()
        await self.tap(f"dep:t:{payment_id}")
        await self.sim.type("123456")
        self.assertIn("مصرف شده", self.last().text)
        self.assertNotIn(f"dep:P:{payment_id}", self.data())
        await self.tap(f"payrev:ok:{payment_id}")
        self.assertEqual(await self.status_of(payment_id), "pending")
        self.assertIn("بررسی واریز پرداخت", self.last().text)
        await self.tap(f"dep:P:{payment_id}")
        await self.tap(f"dep:A:{payment_id}")
        self.assertEqual(await self.status_of(payment_id), "pending")

    async def test_an_authorized_person_accepts_it_with_a_reason(self) -> None:
        await self.open(MANAGE)
        await self.register()
        payment_id = await self.waiting()
        await self.tap(f"dep:t:{payment_id}")
        await self.sim.type("123456")
        await self.change(f"dep:P:{payment_id}", "با مشتری هماهنگ شد")
        self.assertEqual(await self.status_of(payment_id), "approved")
        self.assertEqual((await self.records())[-1].reuse_note, "با مشتری هماهنگ شد")

    async def test_another_shops_payment_stays_closed(self) -> None:
        await self.open(MANAGE)
        payment_id = await self.waiting(21, STRANGER, OTHER)
        for step in "ptAP":
            await self.tap(f"dep:{step}:{payment_id}")
        self.assertEqual(await self.status_of(payment_id), "pending")

    async def test_a_clean_receipt_is_approved_from_its_screen(self) -> None:
        await self.open()
        payment_id = await self.waiting()
        await self.tap(f"dep:p:{payment_id}")
        await self.tap(f"dep:A:{payment_id}")
        self.assertEqual(await self.status_of(payment_id), "approved")
        async with self.sim.Session() as session:
            self.assertIsNotNone(await session.get(BotUser, BUYER))
