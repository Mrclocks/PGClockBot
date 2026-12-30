"""«واریزها» pages: looking up, registering, delivering and approving, each inside the staff's own shop."""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException
from PIL import Image
from sqlalchemy import func, select

from app.api.deposit_pages import PAGE, register_deposit_pages
from app.api.deposit_record_pages import register_deposit_record_pages
from app.api.deposit_review_pages import register_deposit_review_pages
from app.db.models import DepositRecord, Payment, Plan
from app.services.authz import authz_from_staff, can_shop
from app.services.receipt_fingerprints import MAX_RECEIPT_BYTES
from tests.test_deposit_ledger import AMOUNT_PAID, BUYER, OTHER, SHOP, STRANGER, DepositCase

HOSTILE = "<script>alert(1)</script>"
SELLER = {"role": "reseller", "permissions": ["deposits", "customer_services"], "bot_user_id": SHOP, "pg_user_actions": {"create": True, "update": True}}
LOOKER = {"role": "reseller", "permissions": ["deposits"], "bot_user_id": SHOP}
MANAGER = {"role": "reseller", "permissions": ["deposits", "deposit_override", "payments", "customer_services"], "bot_user_id": SHOP, "pg_user_actions": {"create": True, "update": True}}
REVIEWER = {"role": "reseller", "permissions": ["payments"], "bot_user_id": SHOP}
OTHER_SHOP = MANAGER | {"bot_user_id": OTHER}
NO_ACCESS = {"role": "reseller", "permissions": ["orders"], "bot_user_id": SHOP}
FORM = {
    "amount": "250,000", "tracking_number": "۱۲۳۴۵۶", "paid_on": "1405/09/10", "card_last4": "", "purpose": "new",
    "customer_label": HOSTILE, "note": "", "nonce": "c" * 32,
}


def _render(request, name, ctx, status_code=200):
    from app.api.app import render

    return render(request, name, ctx, status_code=status_code)


def png(color: str = "red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 80), color).save(out, "PNG")
    return out.getvalue()


class DepositPageCase(DepositCase):
    async def call(self, staff: dict, method: str, path: str, *, photo: bytes | None = None, **form: str) -> httpx.Response:
        app = FastAPI()

        async def db():
            async with self.Session() as session:
                yield session

        def require_perm(perm: str):
            async def guard():
                if not can_shop(authz_from_staff(staff), perm):
                    raise HTTPException(status_code=403)
                return staff

            return guard

        register_deposit_review_pages(app, render=_render, require_perm=require_perm, get_db=db)
        register_deposit_pages(app, render=_render, require_perm=require_perm, get_db=db)
        register_deposit_record_pages(app, render=_render, require_perm=require_perm, get_db=db)
        files = {"photo": ("r.png", photo, "image/png")} if photo is not None else None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, data=form or None, files=files, follow_redirects=False)

    async def register(self, staff: dict = SELLER, **changes: str) -> int:
        answer = await self.call(staff, "POST", PAGE, **(FORM | changes))
        self.assertEqual(answer.status_code, 303, answer.text[:300])
        return int(answer.headers["location"].split("/")[-1].split("?")[0])

    async def record(self, record_id: int) -> DepositRecord:
        async with self.Session() as session:
            return await session.get(DepositRecord, record_id)

    async def records(self) -> int:
        async with self.Session() as session:
            return await session.scalar(select(func.count(DepositRecord.id)))

    async def plan(self, shop: int = SHOP) -> int:
        async with self.Session() as session:
            plan = Plan(name="ماهانه", price=1, owner_reseller_id=shop, is_active=True)
            session.add(plan)
            await session.commit()
            return int(plan.id)


class DepositPageTests(DepositPageCase):
    async def test_a_registered_deposit_is_listed_once_and_escaped(self) -> None:
        record_id = await self.register()
        self.assertEqual(await self.register(), record_id)
        self.assertEqual(await self.records(), 1)
        for path in (PAGE, f"{PAGE}?q=123456&kind=manual", f"{PAGE}/{record_id}"):
            page = await self.call(LOOKER, "GET", path)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(HOSTILE, page.text)
            self.assertIn("&lt;script&gt;", page.text)
        self.assertNotIn(f"{PAGE}/{record_id}", (await self.call(OTHER_SHOP, "GET", PAGE)).text)
        self.assertEqual((await self.call(LOOKER, "GET", f"{PAGE}?page={10**20}&kind=x")).status_code, 200)

    async def test_another_shop_cannot_open_release_or_deliver_a_record(self) -> None:
        record_id = await self.register()
        self.assertEqual((await self.call(OTHER_SHOP, "GET", f"{PAGE}/{record_id}")).status_code, 404)
        for action, form in (("release", {"reason": "دلیل روشن"}), ("retry", {"reason": "دلیل روشن"}),
                             ("deliver", {"customer_id": str(STRANGER), "plan_id": "1"})):
            answer = await self.call(OTHER_SHOP, "POST", f"{PAGE}/{record_id}/{action}", **form)
            self.assertEqual(answer.status_code, 404, action)
        self.assertEqual((await self.record(record_id)).status, "used")
        self.assertEqual((await self.call(SELLER, "GET", f"{PAGE}/{10**20}")).status_code, 404)

    async def test_each_page_needs_its_permission(self) -> None:
        for method, path in (("GET", PAGE), ("GET", f"{PAGE}/new"), ("POST", PAGE), ("POST", f"{PAGE}/check"), ("POST", f"{PAGE}/read")):
            self.assertEqual((await self.call(NO_ACCESS, method, path, **({"text": "x"} if method == "POST" else {}))).status_code, 403)
        record_id = await self.register()
        self.assertEqual((await self.call(SELLER, "POST", f"{PAGE}/{record_id}/release", reason="دلیل روشن")).status_code, 403)
        self.assertEqual((await self.call(LOOKER, "GET", f"{PAGE}/payment/1")).status_code, 403)
        denied = await self.call(LOOKER, "POST", f"{PAGE}/{record_id}/deliver", customer_id=str(BUYER), plan_id="1")
        self.assertEqual(denied.status_code, 400)
        self.assertIsNone((await self.record(record_id)).delivery_status)

    async def test_a_used_deposit_needs_the_override_permission_and_a_reason(self) -> None:
        await self.register()
        again = FORM | {"nonce": "d" * 32}
        refused = await self.call(SELLER, "POST", PAGE, **again)
        self.assertEqual(refused.status_code, 400)
        self.assertIn("قبلاً مصرف شده", refused.text)
        self.assertEqual((await self.call(SELLER, "POST", PAGE, **again, reuse_reason="یک واریز دو سرویس")).status_code, 400)
        self.assertEqual(await self.records(), 1)
        record = await self.record(await self.register(MANAGER, nonce="d" * 32, reuse_reason="یک واریز دو سرویس"))
        self.assertEqual(record.reuse_note, "یک واریز دو سرویس")

    async def test_the_check_answers_without_writing(self) -> None:
        clean = await self.call(LOOKER, "POST", f"{PAGE}/check", **FORM)
        self.assertIn('data-tone="ok"', clean.text)
        self.assertEqual(await self.records(), 0)
        await self.register()
        used = await self.call(LOOKER, "POST", f"{PAGE}/check", **FORM)
        self.assertIn('data-tone="danger"', used.text)
        self.assertNotIn("reuse_reason", used.text)
        self.assertIn("reuse_reason", (await self.call(MANAGER, "POST", f"{PAGE}/check", **FORM)).text)
        self.assertNotIn('data-tone="danger"', (await self.call(OTHER_SHOP, "POST", f"{PAGE}/check", **FORM)).text)
        self.assertIn("flash err", (await self.call(LOOKER, "POST", f"{PAGE}/check", amount="abc")).text)

    async def test_the_same_picture_is_recognised_without_a_tracking_number(self) -> None:
        only_photo = {key: value for key, value in FORM.items() if key != "tracking_number"}
        first = await self.call(SELLER, "POST", PAGE, photo=png(), **only_photo)
        self.assertEqual(first.status_code, 303)
        second = await self.call(SELLER, "POST", PAGE, photo=png(), **(only_photo | {"nonce": "e" * 32}))
        self.assertEqual(second.status_code, 400)
        self.assertEqual(await self.records(), 1)

    async def test_a_file_that_is_not_a_small_picture_is_refused(self) -> None:
        for data in (b"<svg onload=alert(1)>", b"x" * (MAX_RECEIPT_BYTES + 1)):
            answer = await self.call(SELLER, "POST", PAGE, photo=data, **FORM)
            self.assertEqual(answer.status_code, 400)
        self.assertEqual(await self.records(), 0)

    async def test_reading_a_text_returns_only_facts(self) -> None:
        text = "واریز مبلغ ۲۵۰,۰۰۰ تومان\nشماره پیگیری: ۱۲۳۴۵۶\nتاریخ ۱۴۰۵/۰۹/۱۰"
        facts = (await self.call(LOOKER, "POST", f"{PAGE}/read", text=text)).json()
        self.assertEqual((facts["amount"], facts["tracking_number"], facts["paid_on"]), ("250000", "123456", "1405/09/10"))

    async def test_releasing_needs_a_reason_and_opens_the_deposit_again(self) -> None:
        record_id = await self.register()
        self.assertEqual((await self.call(MANAGER, "POST", f"{PAGE}/{record_id}/release", reason="")).status_code, 400)
        self.assertEqual((await self.call(MANAGER, "POST", f"{PAGE}/{record_id}/release", reason="اشتباه ثبت شد")).status_code, 303)
        self.assertNotEqual(await self.register(nonce="f" * 32), record_id)

    async def test_delivery_works_once_and_only_for_the_shops_customer(self) -> None:
        await self.make_customers()
        record_id, plan_id = await self.register(), await self.plan()
        path = f"{PAGE}/{record_id}/deliver"
        self.assertIn('name="customer_id"', (await self.call(SELLER, "GET", f"{PAGE}/{record_id}?customer={BUYER}")).text)
        self.assertNotIn('name="customer_id"', (await self.call(SELLER, "GET", f"{PAGE}/{record_id}?customer={STRANGER}")).text)
        with patch("app.services.deposit_delivery.admin_provision_service", AsyncMock(return_value=SimpleNamespace(id=None))) as make:
            wrong = (
                {"customer_id": str(STRANGER), "plan_id": str(plan_id)}, {"customer_id": str(BUYER)},
                {"customer_id": str(BUYER), "plan_id": str(await self.plan(OTHER))},
                {"customer_id": str(BUYER), "plan_id": str(plan_id), "kind": "renew"},
                {"customer_id": str(BUYER), "service_id": "99", "kind": "renew"},
            )
            for form in wrong:
                with self.subTest(form=form):
                    self.assertEqual((await self.call(SELLER, "POST", path, **form)).status_code, 400)
            make.assert_not_awaited()
            self.assertIsNone((await self.record(record_id)).delivery_status)

    async def test_a_delivery_with_nothing_to_pick_says_why(self) -> None:
        await self.make_customers()
        path = f"{PAGE}/{await self.register()}?customer={BUYER}"
        self.assertIn("پلن فعالی برای ساخت سرویس نیست", (await self.call(SELLER, "GET", path)).text)
        renewer = SELLER | {"pg_user_actions": {"create": False, "update": True}}
        await self.plan()
        self.assertIn("نقش شما اجازهٔ ساخت سرویس تازه را نمی‌دهد", (await self.call(renewer, "GET", path)).text)

    async def test_a_receipt_is_approved_from_its_page_only_in_its_shop(self) -> None:
        payment_id = await self.topup()
        path = f"{PAGE}/payment/{payment_id}"
        self.assertEqual((await self.call(OTHER_SHOP, "GET", path)).status_code, 404)
        self.assertEqual((await self.call(OTHER_SHOP, "POST", path, do="approve")).status_code, 404)
        self.assertEqual((await self.call(REVIEWER, "GET", path)).status_code, 200)
        saved = await self.call(REVIEWER, "POST", path, tracking_number="۱۲۳۴۵۶", do="save")
        self.assertEqual(saved.status_code, 303)
        with patch("app.api.deposit_review_pages.notify_after_settlement", AsyncMock()) as told:
            approved = await self.call(REVIEWER, "POST", path, tracking_number="123456", do="approve")
        self.assertEqual(approved.status_code, 303)
        told.assert_awaited_once()
        async with self.Session() as session:
            self.assertEqual((await session.get(Payment, payment_id)).status, "approved")
        self.assertEqual((await self.call(REVIEWER, "POST", path, tracking_number="1234567", do="approve")).status_code, 400)

    async def test_a_receipt_used_by_hand_waits_for_an_authorized_person(self) -> None:
        await self.register(paid_on="")
        payment_id = await self.topup()
        path, form = f"{PAGE}/payment/{payment_id}", {"tracking_number": "123456", "do": "approve"}
        self.assertEqual((await self.call(REVIEWER, "POST", path, **form)).status_code, 400)
        self.assertEqual((await self.call(REVIEWER, "POST", path, **form, reuse_reason="دلیل روشن")).status_code, 400)
        page = await self.call(REVIEWER, "GET", path)
        self.assertNotIn("reuse_reason", page.text)
        self.assertNotIn('value="approve"', page.text)
        with patch("app.api.deposit_review_pages.notify_after_settlement", AsyncMock()):
            self.assertEqual((await self.call(MANAGER, "POST", path, **form, reuse_reason="دلیل روشن")).status_code, 303)
        async with self.Session() as session:
            payment = await session.get(Payment, payment_id)
            self.assertEqual((payment.status, int(payment.amount)), ("approved", AMOUNT_PAID))
