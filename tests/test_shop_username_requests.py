"""Shop usernames: the main admin's prefix and suffix, and the name an applicant asks for in the bot."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.reseller_apply_name_step import CONFIRM_PREFIX, NAME_KEY, PLAN_KEY, ResellerApplyNameStates
from app.db.models import (
    Base,
    BotUser,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerPlan,
    ResellerProfile,
    Setting,
)
from app.services.resellers import (
    approve_application,
    create_application,
    format_credentials_message,
    provision_reseller,
)
from app.services.shop_usernames import ShopUsernameAffixes
from tests.postgres_support import scoped_async_engine, scoped_sync_engine
from tests.pg_role_fakes import as_owner_account

ROOT = Path(__file__).resolve().parents[1]


class FakePasarGuard:
    def __init__(self, *, reachable: bool = True) -> None:
        self.admins: dict[str, dict] = {}
        self.reachable = reachable
        self.create_admin = AsyncMock(side_effect=self._create)
        as_owner_account(self)

    async def _create(self, payload: dict) -> dict:
        self.admins[payload["username"]] = {"id": len(self.admins) + 1, "username": payload["username"]}
        return self.admins[payload["username"]]

    async def get_admin(self, username: str) -> dict:
        return dict(self.admins.get(username) or {})

    async def get_admin_gate(self, username: str) -> tuple[str, dict | None]:
        if not self.reachable:
            return "unreachable", None
        admin = self.admins.get(username)
        return ("ok", admin) if admin else ("missing", None)

    async def modify_admin(self, username: str, payload: dict) -> dict:
        return dict(self.admins.get(username) or {})


class AffixTests(unittest.TestCase):
    def test_parts_are_joined_with_one_separator(self) -> None:
        self.assertEqual(ShopUsernameAffixes("xcel", "vip").apply("Ali"), "xcel_ali_vip")
        self.assertEqual(ShopUsernameAffixes("xcel-", "@vip").apply("ali"), "xcel-ali@vip")
        self.assertEqual(ShopUsernameAffixes().apply(" Ali "), "ali")

    def test_a_prefix_or_suffix_already_typed_is_not_added_twice(self) -> None:
        affixes = ShopUsernameAffixes("xcel", "vip")
        self.assertEqual(affixes.apply("xcel_ali_vip"), "xcel_ali_vip")
        self.assertEqual(affixes.apply("XCEL_ali"), "xcel_ali_vip")


class ShopUsernameCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=9, telegram_id=99, referral_code="u9", role="user", wallet_balance=0),
                BotUser(id=10, telegram_id=100, referral_code="u10", role="user", wallet_balance=0),
                ResellerPlan(
                    id=1, name="fixed", plan_kind="subscription", billing_mode="fixed",
                    duration_days=30, included_users=5, included_gb=50, price=0,
                    create_pg_admin=True, pg_role_id=2, is_active=True, web_permissions='["orders"]',
                ),
            ])
            await session.commit()
        self.pg = FakePasarGuard()
        self.patches = [
            patch("app.services.pasarguard.get_pg", side_effect=lambda: self.pg),
            patch("app.services.shop_usernames.load_web_admin", return_value={"username": "root"}),
            patch("app.services.billing_suspend._set_admin_enabled", AsyncMock()),
            patch("app.services.pg_admin_subscription.assert_new_admin_fits_owner_budget", AsyncMock()),
            patch("app.services.pg_admin_subscription.assert_child_growth_fits", AsyncMock()),
            patch("app.services.resellers.get_reseller_panel_base_url", AsyncMock(return_value="https://panel.example")),
            patch("app.services.resellers.get_reseller_pg_panel_base_url", AsyncMock(return_value="")),
            patch("app.services.secret_box.encrypt_secret", return_value="enc"),
            patch("app.services.web_auth.hash_password", return_value="hash"),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        await self.engine.dispose()

    async def set_affixes(self, prefix: str, suffix: str = "") -> None:
        async with self.Session() as session:
            session.add_all([
                Setting(key="shop_username_prefix", value=prefix),
                Setting(key="shop_username_suffix", value=suffix),
            ])
            await session.commit()

    async def provision(self, name: str | None, user_id: int = 9) -> dict:
        async with self.Session() as session:
            user = await session.get(BotUser, user_id)
            plan = await session.get(ResellerPlan, 1)
            return await provision_reseller(session, user=user, plan=plan, shop_username=name)

    async def apply(self, name: str | None, user_id: int = 9) -> ResellerApplication:
        async with self.Session() as session:
            user = await session.get(BotUser, user_id)
            plan = await session.get(ResellerPlan, 1)
            app, _order = await create_application(session, user=user, plan=plan, requested_username=name)
            return app

    async def approve(self, app_id: int) -> dict:
        async with self.Session() as session:
            app = await session.get(ResellerApplication, app_id)
            return await approve_application(session, app, reviewer_tg=1)


class AffixSettingTests(ShopUsernameCase):
    async def test_the_main_admin_prefix_and_suffix_wrap_a_chosen_name(self) -> None:
        await self.set_affixes("xcel", "vip")
        creds = await self.provision("Ali")
        self.assertEqual((creds["pg_username"], creds["web_username"]), ("xcel_ali_vip", "xcel_ali_vip"))
        self.assertIn("xcel_ali_vip", self.pg.admins)

    async def test_a_generated_name_carries_the_prefix_too(self) -> None:
        await self.set_affixes("xcel")
        creds = await self.provision(None)
        self.assertRegex(creds["pg_username"], r"^xcel_[0-9a-f]{6}$")

    async def test_without_affixes_a_generated_name_stays_as_before(self) -> None:
        creds = await self.provision(None)
        self.assertRegex(creds["pg_username"], r"^shop_[0-9a-f]{6}$")

    async def test_an_invalid_prefix_setting_refuses_before_the_panel_is_touched(self) -> None:
        await self.set_affixes("فروشگاه")
        with self.assertRaises(ValueError) as ctx:
            await self.provision("ali")
        self.assertIn("پیشوند", str(ctx.exception))
        self.pg.create_admin.assert_not_awaited()

    async def test_a_shop_setting_never_changes_the_platform_prefix(self) -> None:
        from app.db.models import ResellerSetting

        async with self.Session() as session:
            session.add(ResellerSetting(reseller_user_id=10, key="shop_username_prefix", value="evil"))
            await session.commit()
        from app.services.users import _shop_reseller_id

        token = _shop_reseller_id.set(10)
        try:
            creds = await self.provision("ali")
        finally:
            _shop_reseller_id.reset(token)
        self.assertEqual(creds["pg_username"], "ali")


class ApplicationUsernameTests(ShopUsernameCase):
    async def test_the_requested_name_is_stored_in_its_final_form(self) -> None:
        await self.set_affixes("xcel")
        app = await self.apply("Ali")
        self.assertEqual(app.requested_username, "xcel_ali")

    async def test_a_name_another_shop_uses_is_refused_at_application(self) -> None:
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=10, pg_admin_username="ali", is_active=True))
            await session.commit()
        with self.assertRaises(ValueError):
            await self.apply("ali")

    async def test_a_name_on_the_panel_is_refused_at_application(self) -> None:
        self.pg.admins["ali"] = {"id": 5, "username": "ali"}
        with self.assertRaises(ValueError):
            await self.apply("ali")

    async def test_two_open_applications_cannot_ask_for_the_same_name(self) -> None:
        await self.apply("ali", user_id=9)
        with self.assertRaises(ValueError):
            await self.apply("ALI", user_id=10)

    async def test_an_unreachable_panel_does_not_block_the_application(self) -> None:
        self.pg.reachable = False
        app = await self.apply("ali")
        self.assertEqual(app.requested_username, "ali")

    async def test_approval_creates_the_shop_under_the_requested_name(self) -> None:
        app = await self.apply("ali")
        creds = await self.approve(app.id)
        self.assertEqual(creds["pg_username"], "ali")
        self.assertFalse(creds.get("requested_username_unavailable"))
        self.assertEqual(self.pg.create_admin.await_count, 1)

    async def test_a_name_taken_before_approval_falls_back_and_says_so(self) -> None:
        app = await self.apply("ali")
        self.pg.admins["ali"] = {"id": 7, "username": "ali"}
        creds = await self.approve(app.id)
        self.assertRegex(creds["pg_username"], r"^shop_[0-9a-f]{6}$")
        self.assertTrue(creds["requested_username_unavailable"])
        self.assertIn("درخواستی", format_credentials_message(creds))
        self.assertEqual(self.pg.create_admin.await_count, 1)

    async def test_an_unreachable_panel_at_approval_creates_nothing_and_stays_retryable(self) -> None:
        app = await self.apply("ali")
        self.pg.reachable = False
        with self.assertRaises(ValueError):
            await self.approve(app.id)
        self.pg.create_admin.assert_not_awaited()
        async with self.Session() as session:
            fresh = await session.get(ResellerApplication, app.id)
            self.assertNotEqual(fresh.status, ResellerApplicationStatus.APPROVED.value)


class FakeState:
    def __init__(self, state=None, data: dict | None = None) -> None:
        self.state = state.state if state is not None else None
        self.data = dict(data or {})

    async def get_state(self):
        return self.state

    async def set_state(self, state) -> None:
        self.state = state.state if state is not None else None

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)

    async def clear(self) -> None:
        self.state, self.data = None, {}


class CustomerNameStepTests(ShopUsernameCase):
    async def test_a_typed_name_is_shown_in_final_form_then_submitted_with_the_application(self) -> None:
        from app.bot.handlers import reseller_apply_name as step

        await self.set_affixes("xcel")
        state = FakeState(ResellerApplyNameStates.name, {PLAN_KEY: 1})
        message = SimpleNamespace(text="<b>Ali</b>", answer=AsyncMock())
        async with self.Session() as session:
            user = await session.get(BotUser, 9)
            await step.requested_username_entered(message, state=state, session=session, db_user=user)
        refusal = message.answer.await_args.args[0]
        self.assertIn("پاسارگارد", refusal)
        self.assertNotIn("<b>", refusal)
        self.assertIsNone(state.data.get(NAME_KEY))

        message = SimpleNamespace(text="Ali", answer=AsyncMock())
        async with self.Session() as session:
            user = await session.get(BotUser, 9)
            await step.requested_username_entered(message, state=state, session=session, db_user=user)
        self.assertEqual(state.data[NAME_KEY], "xcel_ali")
        markup = message.answer.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, f"{CONFIRM_PREFIX}1")

        callback = SimpleNamespace(
            data=f"{CONFIRM_PREFIX}1", answer=AsyncMock(), message=SimpleNamespace(answer=AsyncMock()),
            bot=SimpleNamespace(send_message=AsyncMock()),
        )
        async with self.Session() as session:
            user = await session.get(BotUser, 9)
            with patch("app.bot.handlers.reseller.safe_edit_text", AsyncMock()):
                await step.requested_username_confirmed(callback, state=state, session=session, db_user=user)
        async with self.Session() as session:
            app = await session.scalar(select(ResellerApplication).where(ResellerApplication.user_id == 9))
        self.assertEqual(app.requested_username, "xcel_ali")
        self.assertIsNone(state.state)

    async def test_a_confirm_tap_for_another_package_is_refused(self) -> None:
        from app.bot.handlers import reseller_apply_name as step

        state = FakeState(ResellerApplyNameStates.name, {PLAN_KEY: 1, NAME_KEY: "ali"})
        callback = SimpleNamespace(data=f"{CONFIRM_PREFIX}2", answer=AsyncMock(), message=None)
        async with self.Session() as session:
            user = await session.get(BotUser, 9)
            await step.requested_username_confirmed(callback, state=state, session=session, db_user=user)
            count = await session.scalar(select(sa.func.count()).select_from(ResellerApplication))
        self.assertEqual(count, 0)
        self.assertTrue(callback.answer.await_args.kwargs.get("show_alert"))


class RequestedUsernameMigrationTests(unittest.TestCase):
    def test_upgrade_repeat_and_downgrade_keep_existing_applications(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location(
            "app_username_migration", ROOT / "alembic/versions/0160_reseller_app_username.py"
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE reseller_applications (id INTEGER PRIMARY KEY, status VARCHAR(32))"))
            conn.execute(text("INSERT INTO reseller_applications VALUES (1, 'approved')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertIsNone(conn.execute(text("SELECT requested_username FROM reseller_applications")).scalar())
                migration.downgrade()
                migration.downgrade()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("reseller_applications")}
                self.assertNotIn("requested_username", columns)
                self.assertEqual(conn.execute(text("SELECT status FROM reseller_applications")).scalar(), "approved")
        engine.dispose()



class ApplyButtonOpensNameStepTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_apply_button_asks_for_a_username_and_opens_nothing_yet(self) -> None:
        from app.bot.handlers import reseller

        plan = SimpleNamespace(id=3, name="p", price=0)
        ask, create = AsyncMock(), AsyncMock()
        callback = SimpleNamespace(data="resapply:buy:3", answer=AsyncMock(), message=SimpleNamespace())
        with patch.multiple(
            reseller,
            _actor=AsyncMock(return_value=(None, None)),
            _can_start_reseller_apply=lambda *_a, **_k: None,
            list_active_reseller_plans=AsyncMock(return_value=[plan]),
            get_all_settings=AsyncMock(return_value={}),
            ask_requested_username=ask,
            show_open_application=AsyncMock(return_value=False),
            create_application=create,
        ), patch("app.bot.handlers.terms.prompt_terms_if_needed", AsyncMock(return_value=False)):
            await reseller.resapply_buy(callback, AsyncMock(), SimpleNamespace(id=7, role="user"), AsyncMock())
        self.assertEqual(ask.await_args.kwargs["plan_id"], 3)
        create.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
