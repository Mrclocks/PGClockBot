"""The owner's operations pages render, offer their actions, and never hand out secrets."""

from __future__ import annotations

import json
import re
from unittest.mock import patch
from urllib.parse import unquote

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Plan, Setting
from app.services.users import clear_settings_cache
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION, RoutesHarness

BOT_TOKEN = "123456:SECRET-bot-token-value"
WEBHOOK_SECRET = "SECRET-webhook-value"
SECRET_SETTINGS = {"bbc_api_key": "SECRET-bbc-api-key", "backup_telegram_bot_token": "777:SECRET-backup-bot"}
BACKUP = {
    "id": "20261208", "filename": "pgclock-backup-20261208.zip", "path": "/nonexistent/pgclock-backup-20261208.zip",
    "size": 1024, "size_human": "1 KB", "mtime": "2026-12-08T10:00:00+00:00", "created_at": "2026-12-08T10:00:00+00:00",
    "app_version": "0.9.4", "include_env": False, "files": [], "sha256": "", "note": "",
}
OWNER_PAGES = (
    "/home", "/inbox", "/settings?tab=backup", "/settings?tab=colors", "/settings?tab=links",
    "/finance?tab=delivery", "/funnel", "/plans", "/tickets",
)


class OpsPagesCase(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                Setting(key="bot_token", value=BOT_TOKEN),
                Setting(key="webhook_secret", value=WEBHOOK_SECRET),
                Setting(key="welcome_text", value="Hello shop"),
                *(Setting(key=key, value=value) for key, value in SECRET_SETTINGS.items()),
                Plan(id=21, name="Basic", price=100_000, duration_days=30, is_active=True),
                Plan(id=22, name="Shop own", price=50_000, duration_days=30, is_active=True, owner_reseller_id=5),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def health_badge(self) -> str:
        page = (await self.call(OWNER_SESSION, "GET", "/settings?tab=backup")).text
        [badge] = re.findall(r'<td class="li-badge"><span class="badge[^>]*>([^<]*)<', page)
        return badge

    async def post_form(self, path: str, *, session: dict = OWNER_SESSION):
        cookie = f"session={self.signer.dumps(session)}; csrf=token"
        headers = {"cookie": cookie, "x-csrf-token": "token", "origin": "http://panel.test"}
        return await self.client.post(path, data={}, headers=headers)

    async def plans_named(self, name: str) -> list[Plan]:
        async with self.Session() as session:
            return list((await session.scalars(select(Plan).where(Plan.name == name))).all())

    async def plan_count(self) -> int:
        async with self.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(Plan)))


class OwnerPagesTests(OpsPagesCase):
    async def test_every_operations_page_renders_for_the_owner(self) -> None:
        for path in OWNER_PAGES:
            with self.subTest(path=path):
                response = await self.call(OWNER_SESSION, "GET", path)
                self.assertEqual(response.status_code, 200)

    async def test_no_page_shows_a_token_or_a_secret(self) -> None:
        for path in OWNER_PAGES:
            with self.subTest(path=path):
                page = (await self.call(OWNER_SESSION, "GET", path)).text
                for secret in (BOT_TOKEN, WEBHOOK_SECRET, *SECRET_SETTINGS.values()):
                    self.assertNotIn(secret, page)

    async def test_the_backup_tab_offers_shop_export_and_import(self) -> None:
        page = (await self.call(OWNER_SESSION, "GET", "/settings?tab=backup")).text
        for target in ("/settings/shop-export", "/settings/shop-import"):
            self.assertIn(target, page)

    async def test_the_plans_page_offers_a_copy_of_each_plan(self) -> None:
        page = (await self.call(OWNER_SESSION, "GET", "/plans")).text
        self.assertIn("/plans/21/clone", page)


class ShopExportTests(OpsPagesCase):
    async def test_the_export_keeps_settings_and_plans_but_drops_secrets(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/settings/shop-export")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn(BOT_TOKEN, response.text)
        self.assertNotIn(WEBHOOK_SECRET, response.text)
        bundle = json.loads(response.text)
        self.assertEqual(bundle["settings"]["welcome_text"], "Hello shop")
        for key, value in SECRET_SETTINGS.items():
            self.assertNotIn(key, bundle["settings"])
            self.assertNotIn(value, response.text)
        self.assertEqual([plan["name"] for plan in bundle["plans"]], ["Basic"])


class PlanCloneTests(OpsPagesCase):
    async def test_the_owner_gets_a_switched_off_copy(self) -> None:
        response = await self.post_form("/plans/21/clone")
        self.assertEqual(response.status_code, 303)
        [copy] = await self.plans_named("Basic (کپی)")
        self.assertTrue(response.headers["location"].startswith(f"/plans/{copy.id}/edit"))
        self.assertEqual((copy.price, copy.duration_days, copy.is_active, copy.owner_reseller_id),
                         (100_000, 30, False, None))

    async def test_the_owner_cannot_copy_a_shop_plan(self) -> None:
        response = await self.post_form("/plans/22/clone")
        self.assertIn("/plans?err=", unquote(response.headers["location"]))
        self.assertEqual(await self.plan_count(), 2)

    async def test_a_shop_cannot_copy_a_platform_plan(self) -> None:
        with patch("app.api.ux20_pages.can_shop", return_value=True):
            response = await self.post_form("/plans/21/clone", session=SHOP_SESSION)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(await self.plan_count(), 2)


class BackupVerifyTests(OpsPagesCase):
    async def test_verifying_without_a_backup_says_so(self) -> None:
        with patch("app.services.backup.list_backups", return_value=[]):
            response = await self.post_form("/backup/verify-last")
        self.assertIn("بکاپی نیست", unquote(response.headers["location"]))

    async def test_the_newest_backup_offers_a_health_check(self) -> None:
        with patch("app.services.backup.list_backups", return_value=[BACKUP]):
            page = (await self.call(OWNER_SESSION, "GET", "/settings?tab=backup")).text
            self.assertEqual(await self.health_badge(), "بررسی‌نشده")
        self.assertIn('action="/backup/verify-last"', page)

    async def test_a_damaged_backup_is_reported_and_shown_as_failed(self) -> None:
        with patch("app.services.backup.list_backups", return_value=[BACKUP]), \
                patch("app.services.backup.validate_backup_archive", return_value=(False, "بکاپ معیوب", None)):
            response = await self.post_form("/backup/verify-last")
            self.assertIn("بکاپ معیوب", unquote(response.headers["location"]))
            self.assertEqual(await self.health_badge(), "ناسالم")

    async def test_a_sound_backup_is_shown_as_healthy(self) -> None:
        with patch("app.services.backup.list_backups", return_value=[BACKUP]), \
                patch("app.services.backup.validate_backup_archive", return_value=(True, "", None)):
            response = await self.post_form("/backup/verify-last")
            self.assertIn("آخرین بکاپ سالم است", unquote(response.headers["location"]))
            self.assertEqual(await self.health_badge(), "سالم")

    async def test_a_shop_cannot_verify_backups(self) -> None:
        with patch("app.services.backup.list_backups") as listing:
            response = await self.post_form("/backup/verify-last", session=SHOP_SESSION)
        self.assertNotEqual(response.status_code, 200)
        listing.assert_not_called()
