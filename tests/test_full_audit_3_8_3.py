"""Safe placeholders, panel clients per staff role, top-up keys, password upgrade and synthetic ids."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

class SafeFormatTests(unittest.TestCase):
    def test_simple_placeholders(self):
        from app.services.safe_format import safe_format

        self.assertEqual(safe_format("order #{order_id}", order_id=7), "order #7")
        self.assertEqual(
            safe_format("مبلغ {amount}", amount="۱۰۰ تومان"),
            "مبلغ ۱۰۰ تومان",
        )

    def test_blocks_attribute_traversal(self):
        from app.services.safe_format import looks_like_format_injection, safe_format

        evil = "{order_id.__class__.__mro__}"
        self.assertTrue(looks_like_format_injection(evil))
        # Must NOT evaluate attributes — leave the token intact
        self.assertEqual(safe_format(evil, order_id=1), evil)


class PgStaffClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_staff_pg_denies_pg_staff_owner_fallback(self):
        """C2/C5: pg_staff must never mutate via owner token."""
        from app.api.pg_page_common import _staff_pg
        from app.services.pasarguard import PasarGuardError

        staff = {"role": "pg_staff", "pg_admin_username": "staff1"}
        with (
            patch("app.api.pg_page_common.get_pg", return_value=MagicMock(name="owner")) as gp,
            patch(
                "app.services.pasarguard.get_pg_for_staff",
                new=AsyncMock(side_effect=PasarGuardError("رمز ذخیره نشده")),
            ),
        ):
            with self.assertRaises(PasarGuardError):
                await _staff_pg(AsyncMock(), staff)
        gp.assert_not_called()

    async def test_staff_pg_reseller_uses_own_credentials(self):
        from app.api.pg_page_common import _staff_pg

        staff = {"role": "reseller", "bot_user_id": 42, "pg_admin_username": "res1"}
        fake = MagicMock(name="reseller_pg")
        with patch(
            "app.api.pg_page_common.get_pg_for_reseller",
            new=AsyncMock(return_value=fake),
        ) as gpr:
            client, as_owner = await _staff_pg(AsyncMock(), staff)
        self.assertFalse(as_owner)
        self.assertIs(client, fake)
        gpr.assert_awaited_once()

    async def test_staff_pg_rejects_broken_staff(self):
        from app.api.pg_page_common import _staff_pg
        from app.services.pasarguard import PasarGuardError

        with patch(
            "app.services.pasarguard.get_pg_for_staff",
            new=AsyncMock(side_effect=PasarGuardError("دسترسی ادمین پاسارگارد فعال نیست")),
        ):
            with self.assertRaises(PasarGuardError):
                await _staff_pg(AsyncMock(), {"role": "pg_staff", "pg_admin_username": ""})


class AssertOwnedUserCredentialTests(unittest.IsolatedAsyncioTestCase):
    async def test_reseller_does_not_probe_with_owner_token(self):
        from app.api.pg_page_common import _assert_owned_user

        staff = {"role": "reseller", "bot_user_id": 9, "pg_admin_username": "res"}
        reseller_pg = AsyncMock()
        reseller_pg.get_user_by_id = AsyncMock(
            return_value={"id": 1, "username": "u", "admin": {"username": "res"}}
        )
        owner_pg = AsyncMock()
        owner_pg.get_user_by_id = AsyncMock(return_value={"id": 1})
        with (
            patch("app.api.pg_page_common.get_pg", return_value=owner_pg),
            patch(
                "app.api.pg_page_common.get_pg_for_reseller",
                new=AsyncMock(return_value=reseller_pg),
            ),
        ):
            info = await _assert_owned_user(staff, 1, session=AsyncMock())
        self.assertEqual(info["username"], "u")
        reseller_pg.get_user_by_id.assert_awaited_once_with(1)
        owner_pg.get_user_by_id.assert_not_awaited()

    async def test_pg_staff_no_owner_token_probe(self):
        """C2/C5: pg_staff ownership checks must not use owner get_user_by_id."""
        from app.api.pg_page_common import _assert_owned_user
        from app.services.pasarguard import PasarGuardError

        staff = {"role": "pg_staff", "pg_admin_username": "staff1"}
        owner_pg = AsyncMock()
        owner_pg.get_user_by_id = AsyncMock(
            return_value={"id": 5, "admin": {"username": "staff1"}}
        )
        with (
            patch("app.api.pg_page_common.get_pg", return_value=owner_pg),
            patch(
                "app.services.pasarguard.get_pg_for_staff",
                new=AsyncMock(side_effect=PasarGuardError("no creds")),
            ),
        ):
            info = await _assert_owned_user(staff, 5, session=AsyncMock())
        self.assertIsNone(info)
        owner_pg.get_user_by_id.assert_not_awaited()



class BillingTopupIdempotencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_requires_idempotency_key(self):
        from app.services.billing import credit_topup

        with self.assertRaises(ValueError) as ctx:
            await credit_topup(AsyncMock(), 1, 5000, idempotency_key=None)
        self.assertIn("یکتا", str(ctx.exception))


class PlaintextPasswordUpgradeTests(unittest.TestCase):
    def test_load_upgrades_plaintext(self):
        from app.services import web_auth as wa

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            auth = data_dir / "web_admin.json"
            auth.write_text(
                '{"username":"admin","password":"Str0ng!Pass9","token":"abc"}',
                encoding="utf-8",
            )
            with (
                patch.object(wa, "AUTH_FILE", auth),
                patch.object(wa, "DATA_DIR", data_dir),
            ):
                creds = wa.load_web_admin()
                self.assertTrue(wa._is_bcrypt_hash(creds["password"]))
                # Re-read file — must be bcrypt, never leftover plaintext
                stored = auth.read_text(encoding="utf-8")
                self.assertIn("$2b$", stored)
                self.assertNotIn("Str0ng!Pass9", stored)
                self.assertTrue(wa.pwd_context.verify("Str0ng!Pass9", creds["password"]))
                self.assertTrue(wa.verify_web_admin("admin", "Str0ng!Pass9"))




class SyntheticIdCollisionTests(unittest.TestCase):
    def test_salt_disambiguates(self):
        from app.services.resellers import _synthetic_telegram_id

        a = _synthetic_telegram_id("alice")
        b = _synthetic_telegram_id("alice", salt=1)
        self.assertNotEqual(a, b)
        self.assertLess(a, 0)
        self.assertLess(b, 0)



if __name__ == "__main__":
    unittest.main()
