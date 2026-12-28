"""A subscription made for a named customer: handed over in the same step, within the shop, and never made twice."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, CustomerNotice, ResellerProfile
from app.services import subscription_creation
from app.services.customer_action_notices import notice_text
from app.services.pg_user_write import PgUserSaved
from app.services.service_import_assign import ServiceLookup
from app.services.subscription_creation import LINK_FAILED, CreatedSubscription, create_subscription
from tests.bot_pg_case import BotPgCase
from tests.test_pg_role_page_access import PgRoleCase
from tests.test_service_import_assign import OTHER_SHOP, OWNER, SHOP, AssignCase
from tests.test_shop_subscriptions import NEW_USER, ROLE


class CreateForCustomerTests(AssignCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.create = AsyncMock(return_value=PgUserSaved("shop-one", 21, charged="؛ ۵ تومان کم شد"))
        patcher = patch.object(subscription_creation, "create_pg_user", self.create)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def make(self, customer: str = "", *, staff: dict = SHOP, notify: bool = True) -> CreatedSubscription:
        async with self.Session() as session:
            return await create_subscription(
                session, object(), staff, {"username": "shop-one", "customer": customer},
                default_note="n", notify_customer=notify,
            )

    async def test_the_named_customer_holds_the_new_subscription_and_is_told(self) -> None:
        made = await self.make(" 106 ")
        self.assertEqual((made.customer != "", made.warning), (True, ""))
        self.assertIn("وصل شد", made.message)
        [row] = await self.rows()
        self.assertEqual((row.bot_user_id, row.shop_id, row.pg_user_id), (6, 5, 21))
        [notice] = await self.rows(CustomerNotice)
        self.assertEqual((notice.bot_user_id, notice.shop_id, notice.action), (6, 5, "service_created"))
        text = notice_text(notice.action, service_name=notice.service_name, reason=notice.reason or "")
        self.assertIn("سرویس تازه", text)
        self.assertNotIn("علت", text)

    async def test_without_a_customer_nothing_is_linked_and_no_right_is_needed(self) -> None:
        made = await self.make(staff={**SHOP, "permissions": []})
        self.assertEqual((made.customer, made.warning), ("", ""))
        self.assertEqual((await self.rows(), await self.rows(CustomerNotice)), ([], []))

    async def test_the_right_to_attach_older_services_is_not_needed_for_a_new_one(self) -> None:
        staff = {**SHOP, "permissions": ["customer_services"]}
        self.assertFalse((await self.make("106", staff=staff)).warning)
        self.assertEqual([row.bot_user_id for row in await self.rows()], [6])
        with self.assertRaises(PermissionError):
            await self.assign(6, ServiceLookup("username", "shop-two"), staff=staff, expected=22)

    async def test_a_creation_that_rolled_the_session_back_still_reaches_the_customer(self) -> None:
        async def create(session: AsyncSession, *_args: object, **_kwargs: object) -> PgUserSaved:
            await session.rollback()
            return PgUserSaved("shop-one", 21)

        self.create.side_effect = create
        self.assertEqual((await self.make("106")).warning, "")

    async def test_the_warning_offers_only_what_the_person_can_do(self) -> None:
        self.create.return_value = PgUserSaved("shop-one", None)
        self.assertIn("وصل به مشتری", (await self.make("106")).warning)
        limited = (await self.make("106", staff={**SHOP, "permissions": ["customer_services"]})).warning
        self.assertNotIn("«وصل به مشتری»", limited)
        self.assertIn("لینک", limited)

    async def test_the_message_can_be_left_out(self) -> None:
        await self.make("106", notify=False)
        self.assertEqual((len(await self.rows()), await self.rows(CustomerNotice)), (1, []))

    async def test_a_customer_who_cannot_receive_it_stops_the_creation(self) -> None:
        async with self.Session() as session:
            await session.execute(update(BotUser).where(BotUser.id == 7).values(is_blocked=True))
            await session.commit()
        refused = (
            (SHOP, "110"),  # a customer of shop 9
            (OTHER_SHOP, "106"),  # a customer of shop 5
            (OWNER, "110"), (SHOP, "999"), (SHOP, "@nobody_here"), (SHOP, "<b>"),
            (SHOP, "107"),  # blocked
            ({**SHOP, "permissions": ["service_import_assign"]}, "106"),
        )
        for staff, customer in refused:
            with self.subTest(staff=staff["username"], customer=customer), self.assertRaises(ValueError):
                await self.make(customer, staff=staff)
        self.create.assert_not_awaited()
        self.assertEqual(await self.rows(), [])

    async def test_a_failed_hand_over_is_told_beside_the_creation(self) -> None:
        self.create.return_value = PgUserSaved("shop-one", 99)  # the panel now answers with another user
        made = await self.make("106")
        self.assertEqual(made.customer, "")
        self.assertIn("ساخته شد", made.message)
        self.assertIn("دوباره نسازید", made.warning)
        self.assertEqual(await self.rows(), [])

    async def test_an_unexpected_failure_after_the_creation_is_not_a_failed_creation(self) -> None:
        with patch.object(subscription_creation, "assign_existing_service", AsyncMock(side_effect=RuntimeError("db 10.0.0.7"))):
            made = await self.make("106")
        self.assertEqual(made.link_error, LINK_FAILED)
        self.assertNotIn("10.0.0.7", made.warning)

    async def test_a_panel_that_names_no_id_leaves_it_unlinked(self) -> None:
        self.create.return_value = PgUserSaved("shop-one", None)
        self.assertTrue((await self.make("106")).warning)
        self.assertEqual(await self.rows(), [])


class WebFormTests(PgRoleCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = self.use_role(ROLE)
        patcher = patch("app.services.pg_user_write.assert_provision_create", AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def allow(self, permissions: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(ResellerProfile).where(ResellerProfile.user_id == 5).values(web_permissions=permissions))

    async def test_the_field_is_offered_with_the_usual_rights_of_a_shop(self) -> None:
        await self.allow("dashboard,customer_services")
        self.assertIn('name="customer"', (await self.get("/pg/users")).text)

    async def test_a_warning_is_shown_beside_the_success(self) -> None:
        made = CreatedSubscription(PgUserSaved("new_user", 7), link_error="پنل جواب نداد")
        with patch("app.api.pg_user_pages.create_subscription", AsyncMock(return_value=made)) as create:
            place = unquote((await self.post("/pg/users", {**NEW_USER, "customer": "106"})).headers["location"])
        self.assertIn("ok=", place)
        self.assertIn("err=", place)
        self.assertFalse(create.await_args.kwargs["notify_customer"])


class BotFormTests(BotPgCase):
    async def test_the_bots_form_refuses_an_unknown_customer_before_creating(self) -> None:
        await self.as_owner()
        await self.press("adm:pg:create")
        await self.answer("✏️ نام کاربری", "vpn_01")
        await self.answer("✏️ مشتری", "999999")
        await self.tap("🔁 قالب", "✅ ساخت کاربر")
        self.assertEqual(self.panel.writes, [])
        self.assertIn("کاربری با این آیدی", self.alerts[-1])
        await self.tap("✏️ مشتری", "بدون مشتری", "✅ ساخت کاربر")
        self.assertEqual(len(self.panel.writes), 1)


if __name__ == "__main__":
    unittest.main()
