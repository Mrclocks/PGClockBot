"""The panel search finds customers of the signed-in person's own shop, and only for someone with a customers list."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser
from app.services.panel_nav import NavViewer
from app.services.panel_search import can_search_customers
from tests.test_tools_area import ToolsAreaHarness
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION

OWN, OTHER, PLATFORM = 501, 502, 503


class PanelSearchCustomerTests(ToolsAreaHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with async_sessionmaker(self.engine)() as session:
            session.add(BotUser(id=6, telegram_id=106, referral_code="shop6", role="reseller"))
            await session.flush()
            session.add_all([
                BotUser(id=OWN, telegram_id=90501, referral_code="c501", full_name="نگار <b>یک</b>", username="negar_one", reseller_id=5),
                BotUser(id=OTHER, telegram_id=90502, referral_code="c502", full_name="نگار دو", username="negar_two", reseller_id=6),
                BotUser(id=PLATFORM, telegram_id=90503, referral_code="c503", full_name="نگار سه", username="negar_three"),
            ])
            await session.commit()

    async def customers(self, session_payload: dict, query: str) -> list[dict]:
        response = await self.get(session_payload, f"/panel-search?q={query}")
        self.assertEqual(response.status_code, 200)
        return [hit for hit in response.json()["results"] if hit["group"] == "مشتری‌ها"]

    async def test_a_shop_finds_its_own_customer_by_name_username_or_id_and_nobody_elses(self) -> None:
        await self.grant_shop("dashboard")
        for query in ("نگار", "negar", "90501"):
            with self.subTest(query=query):
                (hit,) = await self.customers(SHOP_SESSION, query)
                self.assertEqual((hit["label"], hit["where"]), ("نگار <b>یک</b>", "@negar_one"))
                self.assertIn(str(OWN), hit["href"])
                self.assertEqual((await self.get(SHOP_SESSION, hit["href"])).status_code, 200)
        self.assertEqual(await self.customers(SHOP_SESSION, "negar_two"), [])
        self.assertEqual(await self.customers(SHOP_SESSION, "90503"), [])

    def test_someone_without_the_customers_list_is_not_searched_for_customers(self) -> None:
        def viewer(*perms: str) -> NavViewer:
            return NavViewer(role="reseller", perms=frozenset(perms), pg_perms=frozenset(), is_owner=False,
                             can_add_representative=False, can_manage_representatives=False, marketing_hrefs=())

        self.assertTrue(can_search_customers(viewer("dashboard")))
        self.assertFalse(can_search_customers(viewer("orders", "tickets")))

    async def test_the_owner_finds_the_platforms_customer(self) -> None:
        self.assertIn("@negar_three", [hit["where"] for hit in await self.customers(OWNER_SESSION, "نگار")])
