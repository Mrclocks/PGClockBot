"""Automatic renewal of the panel's Let's Encrypt certificate and the expiry alert."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.services import panel_alert_notifications as alerts
from app.services import ssl_certs
from app.services import ssl_renewal

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def managed_meta(**extra):
    meta = {
        "domain": "panel.example.com", "host": "panel.example.com", "email": "ops@example.com",
        "mode": "letsencrypt", "ssl_enabled": True, "self_signed": False,
    }
    meta.update(extra)
    return meta


class MetaDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        cert_dir = Path(self._tmp.name)
        for name, value in (
            ("CERT_DIR", cert_dir), ("META_PATH", cert_dir / "meta.json"),
            ("WEBROOT_DIR", cert_dir / "www"), ("PROGRESS_PATH", cert_dir / "progress.json"),
        ):
            patcher = patch.object(ssl_certs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        ssl_certs.release_job()

    def write(self, meta):
        ssl_certs.write_meta(meta)

    def run_renewal(self, *, expiry, lineage=None, issue=None, enable=None):
        expiries = iter([expiry, lineage or expiry, lineage or expiry])
        with patch.object(ssl_renewal, "certificate_expiry", side_effect=lambda: next(expiries)), \
                patch.object(ssl_renewal, "refresh_live_copy", return_value=lineage is not None) as copy, \
                patch.object(ssl_renewal, "issue_or_renew", return_value=issue or {"ok": True}) as issued, \
                patch.object(ssl_renewal, "enable_https", return_value=enable or {"ok": True}) as enabled:
            outcome = ssl_renewal.renew_if_due(now=NOW)
        return outcome, copy, issued, enabled


class RenewalDecisionTests(MetaDirCase):
    def test_a_certificate_far_from_expiry_is_left_alone(self):
        self.write(managed_meta())
        outcome, _copy, issued, _enabled = self.run_renewal(expiry=NOW + timedelta(days=60))
        self.assertEqual(outcome.status, ssl_renewal.SKIPPED)
        issued.assert_not_called()

    def test_a_self_signed_certificate_is_never_renewed_through_lets_encrypt(self):
        self.write(managed_meta(mode="self_signed_ip", self_signed=True))
        outcome, _copy, issued, _enabled = self.run_renewal(expiry=NOW + timedelta(days=2))
        self.assertEqual(outcome.status, ssl_renewal.SKIPPED)
        issued.assert_not_called()

    def test_a_disabled_https_panel_is_not_renewed(self):
        self.write(managed_meta(ssl_enabled=False))
        outcome, _copy, issued, _enabled = self.run_renewal(expiry=NOW + timedelta(days=2))
        self.assertEqual(outcome.status, ssl_renewal.SKIPPED)
        issued.assert_not_called()

    def test_a_certificate_due_for_renewal_is_issued_again_for_the_same_domain(self):
        self.write(managed_meta())
        renewed = NOW + timedelta(days=89)
        expiries = iter([NOW + timedelta(days=20), NOW + timedelta(days=20), renewed])
        with patch.object(ssl_renewal, "certificate_expiry", side_effect=lambda: next(expiries)), \
                patch.object(ssl_renewal, "refresh_live_copy", return_value=True), \
                patch.object(ssl_renewal, "issue_or_renew", return_value={"ok": True}) as issued:
            outcome = ssl_renewal.renew_if_due(now=NOW)
        self.assertEqual(outcome.status, ssl_renewal.RENEWED)
        self.assertEqual(issued.call_args.kwargs["domain"], "panel.example.com")
        self.assertTrue(issued.call_args.kwargs["restart"])
        meta = ssl_certs.read_meta()
        self.assertEqual(meta["expires_at"], renewed.isoformat())
        self.assertIsNone(meta["renew_error"])

    def test_a_lineage_renewed_elsewhere_is_copied_without_asking_lets_encrypt(self):
        self.write(managed_meta())
        outcome, copy, issued, enabled = self.run_renewal(
            expiry=NOW + timedelta(days=10), lineage=NOW + timedelta(days=80),
        )
        self.assertEqual(outcome.status, ssl_renewal.REFRESHED)
        copy.assert_called_once_with("panel.example.com")
        issued.assert_not_called()
        enabled.assert_called_once_with(restart=True)

    def test_a_failed_renewal_is_recorded_for_the_alert(self):
        self.write(managed_meta())
        outcome, *_ = self.run_renewal(expiry=NOW + timedelta(days=5), issue={"ok": False, "error": "port 80"})
        self.assertEqual(outcome.status, ssl_renewal.FAILED)
        meta = ssl_certs.read_meta()
        self.assertTrue(meta["renew_error"])
        self.assertNotIn("port 80", meta["renew_error"])

    def test_renewal_waits_while_another_certificate_job_runs(self):
        self.write(managed_meta())
        self.assertTrue(ssl_certs.claim_job())
        try:
            outcome, _copy, issued, _enabled = self.run_renewal(expiry=NOW + timedelta(days=3))
        finally:
            ssl_certs.release_job()
        self.assertEqual(outcome.status, ssl_renewal.SKIPPED)
        issued.assert_not_called()

    def test_an_unexpected_error_releases_the_job_slot(self):
        self.write(managed_meta())
        with patch.object(ssl_renewal, "certificate_expiry", return_value=NOW + timedelta(days=3)), \
                patch.object(ssl_renewal, "refresh_live_copy", side_effect=OSError("disk")):
            outcome = ssl_renewal.renew_if_due(now=NOW)
        self.assertEqual(outcome.status, ssl_renewal.FAILED)
        self.assertTrue(ssl_certs.claim_job())
        ssl_certs.release_job()


class ExpirySignalTests(unittest.TestCase):
    def signal(self, days, **extra):
        meta = managed_meta(expires_at=(NOW + timedelta(days=days, hours=1)).isoformat(), **extra)
        return alerts.certificate_signal(meta, NOW)

    def test_no_alert_while_more_than_two_weeks_are_left(self):
        self.assertEqual(self.signal(20).count, 0)

    def test_the_alert_grows_each_day_so_it_repeats_daily(self):
        self.assertGreater(self.signal(9).count, self.signal(10).count)
        self.assertGreater(self.signal(10).count, 0)

    def test_an_expired_certificate_still_alerts(self):
        self.assertGreater(self.signal(-3).count, self.signal(0).count)

    def test_self_signed_certificates_never_alert(self):
        self.assertEqual(self.signal(2, mode="self_signed_ip", self_signed=True).count, 0)

    def test_the_alert_is_owner_only_and_escapes_the_recorded_reason(self):
        signal = self.signal(3, renew_error="<b>x</b>")
        self.assertIsNone(signal.shop_id)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", signal.text)
        self.assertEqual(signal.notify_key, alerts.KEY_SSL_EXPIRY)


if __name__ == "__main__":
    unittest.main()
