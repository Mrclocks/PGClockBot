"""PasarGuard errors about a taken name are told as what they are."""

from __future__ import annotations

import unittest

from app.services.credential_policy import (
    TELEGRAM_ID_TAKEN_MESSAGE,
    USERNAME_TAKEN_MESSAGE,
    friendly_pg_error,
)
from app.services.pasarguard import PasarGuardError
from app.services.redact import user_safe_error


class FriendlyPgErrorTests(unittest.TestCase):
    def test_duplicate_username_409(self):
        msg = friendly_pg_error("POST /api/user failed (409)", status_code=409)
        self.assertIn("قبلاً ثبت شده", msg)
        self.assertNotIn("تمپلیت", msg)

    def test_duplicate_body_text(self):
        msg = friendly_pg_error("User already exists")
        self.assertIn("قبلاً ثبت شده", msg)

    def test_pasar_guard_user_message_duplicate(self):
        exc = PasarGuardError(
            "POST /api/user failed (409)",
            409,
            {"detail": "Username already exists"},
        )
        self.assertIn("قبلاً ثبت شده", exc.user_message())

    def test_telegram_id_taken_409_is_not_reported_as_a_taken_username(self):
        exc = PasarGuardError(
            "POST /api/admin failed (409)",
            409,
            {"detail": "Telegram ID is already assigned to another admin."},
        )
        self.assertEqual(exc.user_message(), TELEGRAM_ID_TAKEN_MESSAGE)
        self.assertEqual(user_safe_error(exc), TELEGRAM_ID_TAKEN_MESSAGE)

    def test_telegram_id_taken_text_without_status(self):
        msg = friendly_pg_error("Telegram ID is already assigned to another admin.")
        self.assertEqual(msg, TELEGRAM_ID_TAKEN_MESSAGE)

    def test_admin_already_exists_409_stays_a_taken_username(self):
        exc = PasarGuardError("POST /api/admin failed (409)", 409, {"detail": "Admin already exists"})
        self.assertEqual(user_safe_error(exc), USERNAME_TAKEN_MESSAGE)

    def test_validation_still_wrapped(self):
        msg = friendly_pg_error(
            "body.username: Value error, Username only can be 3 to 128 characters."
        )
        self.assertIn("پاسارگارد", msg)
        self.assertIn("۳", msg)


if __name__ == "__main__":
    unittest.main()
