"""An admin may give a new shop its own username; it becomes both the web login and the PasarGuard admin."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from app.db.models import BotUser, PgStaffAccess, ResellerPlan, ResellerProfile
from app.services.resellers import provision_reseller
from tests.test_reseller_provision_limits import FakePasarGuard, ProvisionCase


class UnreachablePasarGuard(FakePasarGuard):
    async def get_admin_gate(self, username: str) -> tuple[str, dict | None]:
        return "unreachable", None


class GatedPasarGuard(FakePasarGuard):
    async def get_admin_gate(self, username: str) -> tuple[str, dict | None]:
        admin = self.admins.get(username)
        return ("ok", admin) if admin else ("missing", None)


class ChosenShopUsernameTests(ProvisionCase):
    async def provision_named(self, pg: FakePasarGuard, name: str) -> dict:
        from app.config import get_settings

        real = get_settings()
        settings = SimpleNamespace(**{k: getattr(real, k) for k in dir(real) if not k.startswith("_")})
        settings.pg_username = "owner"
        async with self.Session() as session:
            user = await session.get(BotUser, 5)
            plan = await session.get(ResellerPlan, 1)
            with patch("app.services.pasarguard.get_pg", return_value=pg), \
                    patch("app.config.get_settings", return_value=settings), \
                    patch("app.services.shop_usernames.load_web_admin", return_value={"username": "owner"}):
                return await provision_reseller(
                    session, user=user, plan=plan, panel_base_url="https://panel", shop_username=name,
                )

    async def test_a_chosen_name_is_used_for_panel_admin_and_web_login(self) -> None:
        pg = GatedPasarGuard(owner_gb=100)
        creds = await self.provision_named(pg, "  My_Shop  ")
        self.assertEqual(creds["pg_username"], "my_shop")
        self.assertEqual(creds["web_username"], "my_shop")
        self.assertIn("my_shop", pg.admins)

    async def test_a_name_used_by_another_shop_is_refused_before_the_panel_is_touched(self) -> None:
        async with self.Session() as session:
            session.add(ResellerProfile(user_id=5, pg_admin_username="My_Shop", is_active=False))
            await session.commit()
        pg = GatedPasarGuard(owner_gb=100)
        with self.assertRaises(ValueError) as ctx:
            await self.provision_named(pg, "my_shop")
        self.assertIn("قبلاً گرفته شده", str(ctx.exception))
        pg.create_admin.assert_not_awaited()

    async def test_a_name_used_by_panel_staff_access_is_refused(self) -> None:
        async with self.Session() as session:
            session.add(PgStaffAccess(pg_username="staffer", web_username="staffer", web_password_hash="x"))
            await session.commit()
        pg = GatedPasarGuard(owner_gb=100)
        with self.assertRaises(ValueError):
            await self.provision_named(pg, "STAFFER")
        pg.create_admin.assert_not_awaited()

    async def test_a_name_that_already_exists_on_the_panel_is_refused(self) -> None:
        pg = GatedPasarGuard(owner_gb=100)
        pg.admins["taken"] = {"id": 9, "username": "taken"}
        with self.assertRaises(ValueError) as ctx:
            await self.provision_named(pg, "taken")
        self.assertIn("پاسارگارد", str(ctx.exception))
        pg.create_admin.assert_not_awaited()

    async def test_an_unreachable_panel_refuses_instead_of_guessing(self) -> None:
        pg = UnreachablePasarGuard(owner_gb=100)
        with self.assertRaises(ValueError) as ctx:
            await self.provision_named(pg, "fresh_name")
        self.assertIn("در دسترس نیست", str(ctx.exception))
        pg.create_admin.assert_not_awaited()

    async def test_the_main_admin_name_and_invalid_names_are_refused(self) -> None:
        for name in ("owner", "ab", "bad name", "a__b", "<b>x</b>"):
            pg = GatedPasarGuard(owner_gb=100)
            with self.subTest(name=name), self.assertRaises(ValueError):
                await self.provision_named(pg, name)
            pg.create_admin.assert_not_awaited()

    async def test_an_empty_name_keeps_the_generated_username(self) -> None:
        pg = GatedPasarGuard(owner_gb=100)
        creds = await self.provision_named(pg, "   ")
        self.assertTrue(creds["pg_username"].startswith("shop_"))
