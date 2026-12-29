"""Packages for sub-representatives in the Mini App: a representative's own only, given and renewed by the shared rules."""

from __future__ import annotations

from sqlalchemy import select

from app.api.miniapp_child_packages import BASE as PLANS
from app.api.miniapp_child_packages import register_miniapp_child_packages
from app.api.miniapp_children import BASE as CHILDREN
from app.db.models import ChildPackage, PgAdminSubscription, PlanCategory
from app.services.miniapp_shop import SHOP_ROUTES
from tests.test_miniapp_children import KEY, ChildrenCase

PLAN = {"name": "پایه", "gb": 20, "users": 5, "days": 30, "price": 100_000}


class PlansCase(ChildrenCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()

        async def get_db():
            async with self.Session() as session:
                yield session

        app = self.client._transport.app
        register_miniapp_child_packages(app, get_db=get_db)
        self.plan_routes = {route.path for route in app.routes if route.path.startswith(PLANS)}

    async def plan(self, method: str, path: str = "", body: dict | None = None):
        headers = {"X-Telegram-Init-Data": f"auth_date={self.launched}&hash=checked-elsewhere"}
        return await self.client.request(method, PLANS + path, json=body, headers=headers)

    async def made(self, **values) -> int:
        answer = await self.plan("POST", "", {**PLAN, **values})
        self.assertEqual(answer.status_code, 200, answer.text)
        async with self.Session() as session:
            return await session.scalar(select(ChildPackage.id).order_by(ChildPackage.id.desc()).limit(1))

    async def items(self) -> list[dict]:
        return (await self.plan("GET")).json()["items"]


class PackagePagesTests(PlansCase):
    async def test_the_shops_own_mini_app_opens_every_route(self) -> None:
        self.assertTrue(self.plan_routes)
        self.assertLessEqual(self.plan_routes, set(SHOP_ROUTES))

    async def test_nobody_else_reads_or_changes_a_package(self) -> None:
        package_id = await self.made()
        self.caller = self.stranger
        self.assertEqual(await self.items(), [])
        self.assertEqual((await self.plan("GET", f"/{package_id}")).status_code, 404)
        for path, body in (("", PLAN), ("/switch", {"on": False}), ("/delete", {})):
            self.assertEqual((await self.plan("POST", f"/{package_id}{path}", body)).status_code, 404, path)
        self.caller = self.parent
        [item] = await self.items()
        self.assertEqual((item["name"], item["on"]), ("پایه", True))

    async def test_the_order_is_kept_by_a_page_that_does_not_send_it(self) -> None:
        package_id = await self.made(sort=7)
        self.assertEqual((await self.plan("POST", f"/{package_id}", PLAN)).status_code, 200)
        [item] = await self.items()
        self.assertEqual(item["sort"], 7)
        self.assertEqual((await self.plan("POST", f"/{package_id}", {**PLAN, "sort": 100_001})).status_code, 422)

    async def test_a_category_of_another_shop_is_refused(self) -> None:
        async with self.Session() as session:
            session.add(PlanCategory(name="بیگانه", audience="children", owner_reseller_id=self.stranger.shop_id))
            await session.commit()
            foreign = await session.scalar(select(PlanCategory.id))
        self.assertNotEqual((await self.plan("POST", "", {**PLAN, "category": foreign})).status_code, 200)
        self.assertEqual(await self.items(), [])

    async def test_a_window_opened_long_ago_changes_nothing(self) -> None:
        package_id = await self.made()
        self.launched -= 2 * 3600
        for path, body in (("", PLAN), (f"/{package_id}", PLAN), (f"/{package_id}/switch", {"on": False}), (f"/{package_id}/delete", {})):
            self.assertEqual((await self.plan("POST", path, body)).status_code, 403, path)
        self.assertEqual(len(await self.items()), 1)

    async def test_numbers_out_of_range_are_refused(self) -> None:
        for wrong in ({"gb": 0}, {"gb": True}, {"gb": 1.5}, {"price": -1}, {"days": 10**12}, {"groups": []}):
            self.assertEqual((await self.plan("POST", "", {**PLAN, **wrong})).status_code, 422, wrong)
        self.assertEqual((await self.plan("POST", "", {**PLAN, "days": 4000})).status_code, 400)

    async def test_what_the_window_did_not_show_stays_as_it_was(self) -> None:
        package_id = await self.made(groups=[1], permissions=["plans"])
        saved = await self.plan("POST", f"/{package_id}", {**PLAN, "name": "تازه"})
        self.assertEqual(saved.status_code, 200, saved.text)
        page = (await self.plan("GET", f"/{package_id}")).json()
        chosen = [item["id"] for group in page["permissions"] for item in group["items"] if item["on"]]
        self.assertEqual((page["item"]["name"], chosen), ("تازه", ["plans"]))

    async def test_a_package_somebody_has_cannot_be_removed(self) -> None:
        package_id = await self.made()
        await self.done(self.one(action="/renew"), {"plan": package_id, "generation": 0})
        self.assertEqual((await self.plan("POST", f"/{package_id}/delete")).status_code, 400)
        self.assertEqual((await self.items())[0]["holders"], 1)


class GivingTests(PlansCase):
    async def subscription(self, name: str) -> PgAdminSubscription:
        async with self.Session() as session:
            return await session.scalar(select(PgAdminSubscription).where(PgAdminSubscription.pg_username == name))

    async def test_a_new_one_gets_exactly_the_package(self) -> None:
        package_id = await self.made()
        form = (await self.call("GET", "/new")).json()
        self.assertEqual([(p["id"], p["gigabytes"], p["amount"]) for p in form["plans"]], [(package_id, 20, None)])
        await self.done("", {"username": "new_shop", "plan": package_id, "key": KEY})
        made = await self.subscription("new_shop")
        self.assertEqual((made.child_package_id, self.panel.gb("new_shop")), (package_id, 20))
        self.assertIsNotNone(made.expires_at)

    async def test_the_same_renewal_sent_twice_renews_once(self) -> None:
        package_id = await self.made()
        card = (await self.call("GET", self.one())).json()
        body = {"plan": package_id, "generation": card["generation"]}
        await self.done(self.one(action="/renew"), body)
        after = (await self.call("GET", self.one())).json()
        self.assertEqual((after["generation"], after["plan"]), (card["generation"] + 1, "پایه"))
        await self.call("POST", self.one(action="/renew"), body)
        self.assertEqual((await self.call("GET", self.one())).json(), after)

    async def test_another_shops_package_cannot_be_given(self) -> None:
        self.caller = self.stranger
        foreign = await self.made()
        self.caller = self.parent
        self.assertNotEqual((await self.call("POST", self.one(action="/renew"), {"plan": foreign, "generation": 0})).status_code, 200)
        answer = await self.call("POST", "", {"username": "new_shop", "plan": foreign, "key": KEY})
        self.assertNotEqual(answer.status_code, 200)
        self.assertNotIn("new_shop", self.panel.admins)

    async def test_the_volume_of_one_period_is_apart_from_the_fixed_one(self) -> None:
        await self.done(self.one(action="/share"), {"gb": 50, "users": 0, "period_gb": 10})
        card = (await self.call("GET", self.one())).json()
        self.assertEqual((card["fixed"], card["period"], card["gigabytes"], self.panel.gb("sub")), (50, 10, 60, 60))
        await self.done(self.one(action="/share"), {"gb": 40, "users": 0})
        self.assertEqual(self.panel.gb("sub"), 50, "left out, the period's volume stays")

    async def test_children_routes_are_the_shared_ones(self) -> None:
        self.assertEqual(self.routes, {route for route in SHOP_ROUTES if route.startswith(CHILDREN)})
