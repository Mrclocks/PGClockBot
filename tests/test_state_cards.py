"""The coloured card at the top of a page says the worst thing that is true, in a colour that means it (DESIGN_SYSTEM.md §6-4)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.services.backup_schedule import nightly_backup_slot
from app.services.connection_status_types import ConnectionStatus as S
from app.services.connection_status_types import HostHealth
from app.services.state_cards import StateCard, backup_card, bot_link_card, certificate_card, health_card, health_troubles, monitor_card, restore_review_card
from app.services.system_health import HealthGroup, HealthItem
from app.services.webhook_watch import DELIVERY_ERROR, OK, UNREACHABLE, WebhookHealth
from tests.test_page_header import ENV

NOW = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)


def item(label: str, tone: str) -> HealthItem:
    return HealthItem(key=label, label=label, icon="x", tone=tone, summary=f"خلاصهٔ {label}")


def said(card) -> tuple[str, str]:
    return card.tone, card.value


class HealthCardTests(unittest.TestCase):
    def test_a_broken_line_is_named_before_a_warning_and_gives_the_colour(self) -> None:
        groups = (HealthGroup("الف", (item("دیسک", "warn"), item("نسخه", "ok"))), HealthGroup("ب", (item("ربات", "err"),)))
        card = health_card(groups)
        self.assertEqual(said(card), ("err", "۲ مورد نیاز به رسیدگی"))
        self.assertEqual(card.note, "ربات، دیسک")
        self.assertEqual([line.label for line in health_troubles(groups)], ["ربات", "دیسک"])

    def test_everything_well_is_green_and_an_unread_line_is_not_called_healthy(self) -> None:
        self.assertEqual(said(health_card((HealthGroup("الف", (item("دیسک", "ok"),)),))), ("ok", "همه چیز سالم است"))
        unread = health_card((HealthGroup("الف", (item("دیسک", "ok"), item("ربات", "neutral"))),))
        self.assertEqual(said(unread), ("ok", "مشکلی دیده نشد"))
        self.assertIn("ربات", unread.note)


class BackupCardTests(unittest.TestCase):
    def test_the_age_decides_the_colour(self) -> None:
        for age, expected in {timedelta(hours=3): ("ok", "۳ ساعت پیش"), timedelta(days=4): ("warn", "۴ روز پیش")}.items():
            backups = [{"created_at": (NOW - age).isoformat(), "size_human": "12 MB"}]
            with self.subTest(age=age):
                self.assertEqual(said(backup_card(backups, nightly=None, now=NOW)), expected)

    def test_no_backup_asks_for_one(self) -> None:
        self.assertEqual(said(backup_card([], nightly=None, now=NOW)), ("warn", "هنوز بکاپی نیست"))

    def test_the_nightly_hour_is_stored_in_utc_and_read_on_the_tehran_clock(self) -> None:
        slot = nightly_backup_slot({"backup_schedule_hour": "3"}, NOW)
        self.assertIn("۰۶:۳۰", backup_card([], nightly=slot, now=NOW).note)
        self.assertIsNone(nightly_backup_slot({"backup_schedule_enabled": "0"}, NOW))


class CertificateCardTests(unittest.TestCase):
    def card(self, **status: object):
        base = {"has_cert": True, "ssl_enabled": True, "domain": "shop.example.com", "auto_renew": True,
                "expires_at": (NOW + timedelta(days=72, hours=1)).isoformat()}
        return certificate_card({**base, **status}, NOW)

    def test_each_state_has_its_colour_and_word(self) -> None:
        soon = (NOW + timedelta(days=5, hours=1)).isoformat()
        cases = {
            ("ok", "۷۲ روز مانده"): {}, ("warn", "۵ روز مانده"): {"expires_at": soon}, ("err", "منقضی شده"): {"expired": True},
            ("off", "گرفته نشده"): {"has_cert": False, "expired": True}, ("brand", "در حال دریافت"): {"running": True},
            ("warn", "منتظر فعال‌سازی"): {"ssl_enabled": False}, ("warn", "تاریخ پایان معلوم نیست"): {"expires_at": None},
        }
        for expected, status in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(said(self.card(**status)), expected)

    def test_a_failed_renewal_is_not_promised(self) -> None:
        self.assertIn("خودش تمدید می‌شود", self.card().note)
        failed = self.card(renew_error="timeout")
        self.assertEqual((failed.tone, "خودش تمدید می‌شود" in failed.note), ("warn", False))
        self.assertNotIn("timeout", failed.note)
        self.assertIn("خودکار تمدید نمی‌شود", self.card(auto_renew=False).note)

    def test_a_self_signed_certificate_is_not_green(self) -> None:
        card = self.card(self_signed=True, auto_renew=False)
        self.assertEqual(card.tone, "warn")
        self.assertIn("موقت", card.note)


class BotLinkCardTests(unittest.TestCase):
    BOT = {"ok": True, "username": "shopbot"}

    def delivery(self, result: str) -> WebhookHealth:
        return WebhookHealth(result=result, mode="webhook", expected_url="", telegram_url="", pending_updates=0, checked_at=NOW)

    def test_both_connections_have_to_be_well_for_green_words(self) -> None:
        panel = item("پاسارگارد", "ok")
        self.assertEqual(said(bot_link_card(self.BOT, panel)), ("ok", "هر دو وصل‌اند"))
        self.assertEqual(said(bot_link_card(self.BOT, item("پاسارگارد", "err"))), ("err", "پاسارگارد قطع است"))
        self.assertEqual(said(bot_link_card({"ok": False, "error": "x"}, panel)), ("err", "ربات قطع است"))
        self.assertEqual(said(bot_link_card({"ok": False}, item("پاسارگارد", "err"))), ("err", "هر دو قطع‌اند"))

    def test_a_panel_that_was_not_asked_yet_is_not_called_connected(self) -> None:
        card = bot_link_card(self.BOT, item("پاسارگارد", "neutral"))
        self.assertEqual(card.value, "ربات وصل است")
        self.assertIn("خلاصهٔ پاسارگارد", card.note)

    def test_messages_telegram_cannot_deliver_are_an_error_but_an_unread_check_is_not(self) -> None:
        panel = item("پاسارگارد", "ok")
        self.assertEqual(said(bot_link_card(self.BOT, panel, self.delivery(DELIVERY_ERROR))), ("err", "پیام‌ها نمی‌رسند"))
        for result in (OK, UNREACHABLE):
            self.assertEqual(said(bot_link_card(self.BOT, panel, self.delivery(result))), ("ok", "هر دو وصل‌اند"))


class MonitorCardTests(unittest.TestCase):
    def card(self, *states: S, enabled: bool = True, account: bool = True, ready: bool = True, stop: str | None = None):
        targets = tuple(
            SimpleNamespace(test_enabled=True, public_name=f"n{i}", config_name="", health=HostHealth(state, NOW, None, 1, 1))
            for i, state in enumerate(states)
        )
        page = SimpleNamespace(settings=SimpleNamespace(enabled=enabled, has_account=account), stop_reason=stop, targets=targets)
        return monitor_card(page, binary_configured=ready, now=NOW + timedelta(minutes=2))

    def test_the_share_that_works_is_the_word(self) -> None:
        self.assertEqual(said(self.card(S.HEALTHY, S.HEALTHY)), ("ok", "همه سالم‌اند"))
        some = self.card(S.HEALTHY, S.DOWN, S.UNKNOWN)
        self.assertEqual((said(some), some.note), (("warn", "۱ از ۲ سالم"), "n1 · ۲ دقیقه پیش"))
        self.assertEqual(said(self.card(S.DOWN, S.DOWN)), ("err", "همه قطع‌اند"))

    def test_a_test_that_does_not_run_never_looks_healthy(self) -> None:
        self.assertEqual(said(self.card(S.HEALTHY, enabled=False)), ("off", "خاموش"))
        self.assertEqual(said(self.card(S.HEALTHY, ready=False)), ("warn", "هنوز آماده نیست"))
        self.assertEqual(said(self.card(S.HEALTHY, stop="user_missing")), ("warn", "متوقف شده"))
        self.assertEqual(said(self.card(S.UNKNOWN)), ("brand", "منتظر اولین نتیجه"))


class StateCardMacroTests(unittest.TestCase):
    def test_the_words_are_escaped_and_the_tone_is_the_colour(self) -> None:
        card = health_card((HealthGroup("الف", (item("<b>x</b>", "err"),)),))
        html = ENV.from_string('{% from "_state_card.html" import state_card %}{{ state_card(card) }}').render(card=card)
        self.assertIn('data-tone="err"', html)
        self.assertNotIn("<b>x</b>", html)
        self.assertNotIn("state-acts", html)

    def test_a_card_whose_caller_has_nothing_to_do_has_no_empty_row(self) -> None:
        page = ENV.from_string('{% from "_state_card.html" import state_card %}{% call state_card(card) %}{% if act %}<a class="btn">ب</a>{% endif %}{% endcall %}')
        card = StateCard("ok", "وضعیت", "سالم")
        self.assertNotIn("state-acts", page.render(card=card))
        self.assertIn('<div class="state-acts"><a class="btn">', page.render(card=card, act=True))


def test_restore_review_says_what_it_waits_for() -> None:
    comparing = restore_review_card({"facts": None})
    assert comparing.tone == "brand"
    silent = restore_review_card({"questions": [], "panel_down": True})
    assert silent.tone == "err"
    waiting = restore_review_card({"questions": [{}, {}], "panel_down": True})
    assert (waiting.tone, waiting.value) == ("warn", "۲ مورد منتظر شماست")
    other_panel = restore_review_card({"questions": [{"kind": "panel"}]})
    assert (other_panel.tone, other_panel.value) == ("err", "پنل قبلی نیست")


if __name__ == "__main__":
    unittest.main()
