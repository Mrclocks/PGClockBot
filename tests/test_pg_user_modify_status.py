"""Editing a PasarGuard user never writes back a status the panel computes itself."""

from __future__ import annotations

import unittest

from app.services.pasarguard import PasarGuardError, build_user_modify_payload, writable_user_status
from app.services.redact import user_safe_error

PANEL_STATUS_REFUSAL = (
    "status: Value error, ('status must be in', {<UserStatus.active: 'active'>, "
    "<UserStatus.disabled: 'disabled'>, <UserStatus.on_hold: 'on_hold'>})"
)


class ModifyPayloadStatusTests(unittest.TestCase):
    def test_adding_days_to_expired_user_reactivates_it(self) -> None:
        payload = build_user_modify_payload(data_limit=0, expire_ts=1_900_000_000, status="expired")
        self.assertEqual(payload["status"], "active")

    def test_adding_volume_to_limited_user_reactivates_it(self) -> None:
        payload = build_user_modify_payload(data_limit=50 * 1024**3, status="limited")
        self.assertEqual(payload["status"], "active")

    def test_edit_without_quota_change_leaves_computed_status_to_panel(self) -> None:
        for status in ("expired", "limited"):
            with self.subTest(status=status):
                payload = build_user_modify_payload(username="u1", group_ids=[1], status=status)
                self.assertNotIn("status", payload)

    def test_writable_statuses_are_kept_as_they_are(self) -> None:
        for status in ("active", "disabled", "on_hold"):
            with self.subTest(status=status):
                payload = build_user_modify_payload(expire_ts=1_900_000_000, status=status)
                self.assertEqual(payload["status"], status)

    def test_unknown_or_empty_status_is_never_sent(self) -> None:
        for status in ("", None, "deleted", "EXPIRED-ish"):
            with self.subTest(status=status):
                self.assertIsNone(writable_user_status(status, quota_changed=False))
        self.assertIsNone(writable_user_status("deleted", quota_changed=True))

    def test_status_case_is_normalized(self) -> None:
        self.assertEqual(writable_user_status(" Disabled ", quota_changed=True), "disabled")
        self.assertEqual(writable_user_status("EXPIRED", quota_changed=True), "active")


class StatusRefusalMessageTests(unittest.TestCase):
    def test_panel_status_refusal_is_shown_in_persian_without_raw_detail(self) -> None:
        exc = PasarGuardError(
            "PUT /api/user/7 failed (422)", status_code=422, body={"detail": PANEL_STATUS_REFUSAL}
        )
        message = user_safe_error(exc, fallback="خطا در ویرایش")
        self.assertNotIn("UserStatus", message)
        self.assertNotIn("Value error", message)
        self.assertIn("وضعیت کاربر", message)


if __name__ == "__main__":
    unittest.main()
