"""The server terminal's SSL and restore commands: checks before acting, English only, safe order."""

from __future__ import annotations

import io
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app.cli import backup_cmds, ssl_cmds
from app.cli.context import CliContext
from app.cli.output import CliError
from app.cli.restore_report import BLOCKED_EXIT, CHECK_TEXT, check_line, print_report
from app.services import restore_preflight as pre
from app.services import ssl_precheck
from app.services.restore_preflight import BackupFacts, Check, Preflight

PERSIAN = re.compile(r"[؀-ۿ]")
ROOT = Path(__file__).resolve().parents[1]
SERVER_IP = "203.0.113.5"


def _printed(fn, *args, **kwargs) -> tuple[object, str]:
    out, error = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(error):
        try:
            result = fn(*args, **kwargs)
        except CliError as exc:
            result = exc
    return result, out.getvalue() + error.getvalue()


def _precheck(*, addresses: set[str], port_busy: bool = False, certbot: bool = True):
    with patch.object(ssl_precheck, "resolve_host", return_value=addresses), \
            patch.object(ssl_precheck, "port_in_use", return_value=port_busy), \
            patch.object(ssl_precheck, "certbot_available", return_value=certbot):
        return ssl_precheck.precheck_domain("Panel.Example.com", server_ip=SERVER_IP)


class DomainPrecheckTests(unittest.TestCase):
    def test_a_domain_pointing_here_with_port_80_free_can_be_issued(self) -> None:
        items = _precheck(addresses={SERVER_IP})
        self.assertEqual([i.code for i in items], ["dns_ok", "port_free", "certbot_ok"])
        self.assertTrue(ssl_precheck.can_issue(items))

    def test_a_domain_pointing_elsewhere_is_refused_before_certbot_runs(self) -> None:
        items = _precheck(addresses={"198.51.100.9"})
        self.assertEqual(items[0].code, "dns_elsewhere")
        self.assertFalse(ssl_precheck.can_issue(items))

    def test_an_unresolved_domain_and_a_busy_port_are_both_reported(self) -> None:
        items = _precheck(addresses=set(), port_busy=True)
        self.assertEqual([i.level for i in items[:2]], [ssl_precheck.FAIL, ssl_precheck.FAIL])
        self.assertEqual(items[1].code, "port_busy")

    def test_a_missing_certbot_only_warns_because_the_menu_installs_it(self) -> None:
        items = _precheck(addresses={SERVER_IP}, certbot=False)
        self.assertEqual(items[2].code, "certbot_missing")
        self.assertTrue(ssl_precheck.can_issue(items))

    def test_hostile_text_is_not_a_domain(self) -> None:
        items = ssl_precheck.precheck_domain("evil.com;rm -rf /", server_ip=SERVER_IP)
        self.assertEqual([i.code for i in items], ["domain_invalid"])


class SslCommandTests(unittest.TestCase):
    def _ctx(self) -> CliContext:
        return CliContext(root=ROOT)

    def test_issue_never_calls_certbot_when_the_precheck_fails(self) -> None:
        failing = [ssl_precheck.PrecheckItem(ssl_precheck.FAIL, "dns_elsewhere",
                                             {"domain": "p.example.com", "server_ip": SERVER_IP,
                                              "addresses": ["198.51.100.9"]})]
        with patch("app.services.ssl_precheck.precheck_domain", return_value=failing), \
                patch("app.services.setup_wizard.detect_server_ip", return_value=SERVER_IP), \
                patch("app.services.ssl_certs.issue_or_renew") as issue:
            result, text = _printed(ssl_cmds.cmd_ssl_issue, self._ctx(), domain="p.example.com", email="o@example.com")
        issue.assert_not_called()
        self.assertIsInstance(result, CliError)
        self.assertEqual(result.code, ssl_cmds.BLOCKED_EXIT)
        self.assertIn("198.51.100.9", text)

    def test_issue_does_not_restart_and_reports_a_persian_error_in_english(self) -> None:
        passing = [ssl_precheck.PrecheckItem(ssl_precheck.OK, "dns_ok", {"domain": "p.example.com",
                                                                          "server_ip": SERVER_IP})]
        with patch("app.services.ssl_precheck.precheck_domain", return_value=passing), \
                patch("app.services.setup_wizard.detect_server_ip", return_value=SERVER_IP), \
                patch("app.services.ssl_certs.issue_or_renew",
                      return_value={"ok": False, "error": "certbot خطا داد: DNS problem"}) as issue:
            result, text = _printed(ssl_cmds.cmd_ssl_issue, self._ctx(), domain="p.example.com", email="o@example.com")
        self.assertFalse(issue.call_args.kwargs["restart"])
        self.assertIn("DNS problem", str(result))
        self.assertFalse(PERSIAN.search(text + str(result)))

    def test_a_bad_email_is_refused_before_anything_runs(self) -> None:
        with patch("app.services.ssl_precheck.precheck_domain") as check:
            result, _text = _printed(ssl_cmds.cmd_ssl_issue, self._ctx(), domain="p.example.com", email="nope")
        check.assert_not_called()
        self.assertIsInstance(result, CliError)

    def test_renew_needs_an_active_lets_encrypt_certificate(self) -> None:
        with patch("app.services.ssl_certs.read_meta", return_value={"mode": "self_signed_ip", "ssl_enabled": True}), \
                patch("app.services.ssl_certs.issue_or_renew") as issue:
            result, _text = _printed(ssl_cmds.cmd_ssl_renew, self._ctx())
        issue.assert_not_called()
        self.assertIsInstance(result, CliError)

    def test_every_precheck_code_has_english_wording(self) -> None:
        for code, template in ssl_cmds.PRECHECK_TEXT.items():
            line = ssl_cmds.precheck_line(code, {"domain": "d", "server_ip": "i", "addresses": ["a"], "port": 80})
            self.assertNotIn("{", line, code)
            self.assertFalse(PERSIAN.search(template), code)


def _report(*checks: Check, facts: bool = True) -> dict:
    data = BackupFacts(created_at="2026-12-01T10:00:00+00:00", app_version="1.2.0", app_channel="main",
                       size=5 * 1024 * 1024, include_env=True, public_host="panel.example.com", note="یادداشت")
    return Preflight(data if facts else None, list(checks)).as_dict()


class RestoreReportTests(unittest.TestCase):
    def test_the_report_of_a_real_preflight_is_printed_without_persian(self) -> None:
        with patch.object(pre, "_resolve", return_value={"198.51.100.4"}):
            checks = [
                pre._env_check(_facts := BackupFacts("", "1.0", "main", 10, True, "panel.example.com", ""),
                               {pre.CERT_MEMBER}),
                pre._domain_check(_facts, {pre.CERT_MEMBER}, lambda: SERVER_IP),
                *pre._standing_checks({pre.WEB_LOGIN_MEMBER}),
            ]
        _result, text = _printed(print_report, Preflight(_facts, checks).as_dict())
        self.assertFalse(PERSIAN.search(text))
        self.assertIn("panel.example.com does not point to this server (203.0.113.5)", text)
        self.assertIn("and the SSL certificate", text)
        self.assertIn("old server's username", text)

    def test_every_check_code_the_preflight_uses_has_english_wording(self) -> None:
        source_codes = {"invalid", "version_newer", "version_ok", "tools_ready", "tools_install", "disk_ok",
                        "disk_low", "env_included", "env_missing", "domain_no_cert", "domain_ok",
                        "domain_elsewhere", "old_server", "web_login", "safety_backup",
                        "panel_not_included"}
        self.assertEqual(source_codes, set(CHECK_TEXT))
        params = {"error": "bad", "backup_version": "1", "channel": "main", "major": 16, "need": 1, "free": 2,
                  "with_cert": True, "host": "h", "server_ip": "i", "panel_host": ""}
        for code in CHECK_TEXT:
            line = check_line({"code": code, "params": params, "title": "عنوان"})
            self.assertNotIn("{", line, code)
            self.assertFalse(PERSIAN.search(line), code)

    def test_an_unknown_code_never_prints_persian(self) -> None:
        self.assertFalse(PERSIAN.search(check_line({"code": "new", "title": "بررسی جدید"})))


class RestoreCommandTests(unittest.TestCase):
    def _ctx(self) -> CliContext:
        return CliContext(root=ROOT)

    def _run_check(self, report: dict) -> tuple[object, str]:
        with patch.object(backup_cmds, "_bind_paths"), \
                patch("app.services.backup.get_backup_path", return_value=Path("moved.zip")), \
                patch.object(backup_cmds, "check_backup", return_value=report):
            return _printed(backup_cmds.cmd_restore_check, self._ctx(), name="moved.zip")

    def test_restore_check_exits_3_when_the_panel_is_older_than_the_backup(self) -> None:
        report = _report(Check(pre.BLOCK, "t", "", "version_newer", {"backup_version": "2.0", "channel": "dev"}))
        code, text = self._run_check(report)
        self.assertEqual(code, BLOCKED_EXIT)
        self.assertIn("Update this panel first (channel: dev)", text)

    def test_restore_check_exits_0_for_a_restorable_backup(self) -> None:
        code, text = self._run_check(_report(Check(pre.OK, "t", "", "version_ok", {"backup_version": "1.2.0"})))
        self.assertEqual(code, 0)
        self.assertFalse(PERSIAN.search(text))

    def test_an_unknown_file_name_is_refused(self) -> None:
        with patch.object(backup_cmds, "_bind_paths"), patch("app.services.backup.get_backup_path", return_value=None):
            result, _text = _printed(backup_cmds.cmd_restore_check, self._ctx(), name="../etc/passwd")
        self.assertIsInstance(result, CliError)

    def test_an_interactive_restore_of_a_blocked_backup_never_starts(self) -> None:
        blocked = _report(Check(pre.BLOCK, "t", "", "invalid", {"error": "bad zip"}), facts=False)
        with patch.object(backup_cmds, "_bind_paths"), \
                patch("app.services.backup.get_backup_path", return_value=Path("b.zip")), \
                patch.object(backup_cmds, "check_backup", return_value=blocked), \
                patch("app.services.backup.restore_backup") as restore:
            result, _text = _printed(backup_cmds.cmd_restore, self._ctx(), backup_id="b", yes=False)
        restore.assert_not_called()
        self.assertEqual(result.code, BLOCKED_EXIT)

    def test_an_interactive_restore_needs_the_typed_word(self) -> None:
        ready = _report(Check(pre.OK, "t", "", "version_ok", {"backup_version": "1"}))
        with patch.object(backup_cmds, "_bind_paths"), \
                patch("app.services.backup.get_backup_path", return_value=Path("b.zip")), \
                patch.object(backup_cmds, "check_backup", return_value=ready), \
                patch("builtins.input", return_value="y"), \
                patch("app.services.backup.restore_backup") as restore:
            result, _text = _printed(backup_cmds.cmd_restore, self._ctx(), backup_id="b", yes=False)
        restore.assert_not_called()
        self.assertEqual(result.code, 2)


if __name__ == "__main__":
    unittest.main()
