"""«اعتماد مشتریان» pages: who opens them, who changes a score, and one shop's data only."""

from __future__ import annotations

import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy import select

from app.api.trust_pages import PAGE, register_trust_pages
from app.db.models import BotUser, CustomerTrustEvent, Payment
from app.services.authz import authz_from_staff, can_shop
from app.services.customer_trust import trust_of
from tests.postgres_support import PostgresTestCase

SHOP, OTHER, BUYER, STRANGER = 41, 42, 7, 8
OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None, "org_status": "active"}
MANAGER = {"role": "reseller", "permissions": ["payments", "trust_adjust"], "bot_user_id": SHOP}
REVIEWER = {"role": "reseller", "permissions": ["payments"], "bot_user_id": SHOP}
OTHER_SHOP = {"role": "reseller", "permissions": ["payments", "trust_adjust"], "bot_user_id": OTHER}
NO_ACCESS = {"role": "reseller", "permissions": ["orders"], "bot_user_id": SHOP}
HOSTILE = "<script>alert(1)</script>"
CHANGE = {"direction": "down", "points": "۱۰", "note": "دلیل روشن", "nonce": "b" * 32}


def _render(request, name, ctx, status_code=200):
    from app.api.app import render

    return render(request, name, ctx, status_code=status_code)


class TrustPageTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.Session() as session:
            session.add_all([
                BotUser(id=shop, telegram_id=1000 + shop, referral_code=f"s{shop}", role="reseller") for shop in (SHOP, OTHER)
            ])
            await session.flush()
            session.add_all([
                BotUser(id=BUYER, telegram_id=107, referral_code="b", role="user", full_name=HOSTILE, reseller_id=SHOP),
                BotUser(id=STRANGER, telegram_id=108, referral_code="c", role="user", full_name="غریبه", reseller_id=OTHER),
            ])
            await session.flush()
            session.add(Payment(id=5, user_id=BUYER, amount=10, method="card", status="approved", is_wallet_topup=True,
                                wallet_shop_id=SHOP, receipt_file_id="photo"))
            session.add(CustomerTrustEvent(id=1, user_id=BUYER, shop_id=SHOP, kind="reject", delta=-15, title=HOSTILE, actor="a"))
            await session.commit()

    async def call(self, staff: dict, method: str, path: str, **form: str) -> httpx.Response:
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

        register_trust_pages(app, render=_render, require_perm=require_perm, get_db=db)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, data=form or None, follow_redirects=False)

    async def score(self, shop: int | None = SHOP) -> int:
        async with self.Session() as session:
            return (await trust_of(session, shop, BUYER)).score

    async def test_the_pages_show_the_shops_customers_escaped(self) -> None:
        for path in (PAGE, f"{PAGE}/{BUYER}", f"{PAGE}?level=normal&q=script&page=1"):
            with self.subTest(path=path):
                page = await self.call(REVIEWER, "GET", path)
                self.assertEqual(page.status_code, 200)
                self.assertNotIn(HOSTILE, page.text)
                self.assertIn("&lt;script&gt;", page.text)
        self.assertNotIn(f"{PAGE}/{BUYER}", (await self.call(OTHER_SHOP, "GET", PAGE)).text)

    async def test_another_shops_customer_reads_as_missing(self) -> None:
        self.assertEqual((await self.call(MANAGER, "GET", f"{PAGE}/{STRANGER}")).status_code, 404)
        self.assertEqual((await self.call(OTHER_SHOP, "GET", f"{PAGE}/{BUYER}")).status_code, 404)

    async def test_numbers_beyond_the_column_read_as_missing(self) -> None:
        huge = 10**20
        self.assertEqual((await self.call(OWNER, "GET", f"{PAGE}/{huge}")).status_code, 404)
        self.assertEqual((await self.call(MANAGER, "GET", f"{PAGE}?page={huge}")).status_code, 200)
        response = await self.call(MANAGER, "POST", f"{PAGE}/{BUYER}/events/{huge}/reverse", note="اشتباه بود")
        self.assertEqual(response.status_code, 400)
        self.assertIn("err=", (await self.call(MANAGER, "POST", f"/payments/{huge}/fake")).headers["location"])

    async def test_without_the_payments_permission_nothing_opens(self) -> None:
        self.assertEqual((await self.call(NO_ACCESS, "GET", PAGE)).status_code, 403)

    async def test_changes_need_their_own_permission(self) -> None:
        for path in (f"{PAGE}/{BUYER}/adjust", f"{PAGE}/{BUYER}/events/1/reverse", "/payments/5/fake"):
            with self.subTest(path=path):
                self.assertEqual((await self.call(REVIEWER, "POST", path, **CHANGE)).status_code, 403)
        self.assertNotIn("modal-trust-adjust", (await self.call(REVIEWER, "GET", f"{PAGE}/{BUYER}")).text)
        self.assertEqual(await self.score(), 55)

    async def test_another_shops_staff_cannot_change_the_score(self) -> None:
        for path in (f"{PAGE}/{BUYER}/adjust", f"{PAGE}/{BUYER}/events/1/reverse"):
            self.assertEqual((await self.call(OTHER_SHOP, "POST", path, **CHANGE)).status_code, 404)
        self.assertIn("err=", (await self.call(OTHER_SHOP, "POST", "/payments/5/fake")).headers["location"])
        self.assertEqual((await self.score(), await self.score(OTHER)), (55, 70))

    async def test_a_manager_changes_undoes_and_flags(self) -> None:
        for _ in range(2):
            self.assertEqual((await self.call(MANAGER, "POST", f"{PAGE}/{BUYER}/adjust", **CHANGE)).status_code, 303)
        self.assertEqual(await self.score(), 45)
        await self.call(MANAGER, "POST", f"{PAGE}/{BUYER}/events/1/reverse", note="اشتباه بود")
        self.assertEqual(await self.score(), 60)
        await self.call(MANAGER, "POST", "/payments/5/fake")
        self.assertEqual(await self.score(), 20)

    async def test_bad_input_changes_nothing_and_says_why(self) -> None:
        for bad in ({"points": "31"}, {"points": "0"}, {"points": "x"}, {"direction": "sideways"}, {"note": ""}, {"nonce": "x"}):
            with self.subTest(bad=bad):
                response = await self.call(MANAGER, "POST", f"{PAGE}/{BUYER}/adjust", **(CHANGE | bad))
                self.assertEqual(response.status_code, 400)
                self.assertIn('class="flash err"', response.text)
        async with self.Session() as session:
            self.assertEqual(len((await session.scalars(select(CustomerTrustEvent))).all()), 1)

    async def test_the_owner_sees_fakes_of_other_shops_and_a_shop_does_not(self) -> None:
        async with self.Session() as session:
            session.add(CustomerTrustEvent(user_id=BUYER, shop_id=OTHER, kind="fake", delta=-40, title="t", actor="a"))
            await session.commit()
        notice = "رسید جعلی از او ثبت کرده‌اند"
        self.assertIn(notice, (await self.call(OWNER, "GET", f"{PAGE}/{BUYER}")).text)
        self.assertNotIn(notice, (await self.call(MANAGER, "GET", f"{PAGE}/{BUYER}")).text)
