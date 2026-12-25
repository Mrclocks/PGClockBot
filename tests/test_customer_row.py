"""One customer's row in words: the problem leads, a missing figure is left out, digits are Persian."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.db.models import BotUser, Plan, UserService
from app.services.color_tags import color_tag_meta
from app.services.customer_row import CustomerRow, customer_row, person_marks
from app.services.customer_trust import Trust
from app.services.date_display import format_moment
from app.services.service_volume import service_volume
from app.services.users_ops import build_user_ops_row

NOW = datetime.now(timezone.utc)
GB = 1024**3
PLAN = Plan(id=1, name="پلن ماهانه", price=1, duration_days=30, data_limit_gb=30)


def person(**fields: object) -> BotUser:
    base = {"id": 7, "telegram_id": 107, "referral_code": "r", "role": "user", "is_blocked": False, "is_demo": False,
            "created_at": NOW - timedelta(days=400)}
    return BotUser(**{**base, **fields})


def service(service_id: int = 1, *, ends_in: timedelta | None = timedelta(days=12, hours=-1), used_gb: float | None = 22,
            limit_gb: float | None = 30, **fields: object) -> UserService:
    limit = None if limit_gb is None else int(limit_gb * GB)
    base = {
        "id": service_id, "bot_user_id": 7, "plan_id": 1, "pg_username": f"svc{service_id}", "is_cancelled": False,
        "quota_synced_at": NOW, "quota_status": "active", "quota_data_limit_bytes": limit,
        "quota_expire_at": None if ends_in is None else NOW + ends_in, "created_at": NOW - timedelta(days=5),
        "activity_synced_at": None if used_gb is None else NOW, "activity_limit_bytes": limit,
        "activity_used_bytes": None if used_gb is None else int(used_gb * GB),
    }
    made = UserService(**{**base, **fields})
    made.plan = PLAN
    return made


def row_of(*services: UserService, marks: list | None = None, user: BotUser | None = None) -> CustomerRow:
    return customer_row(build_user_ops_row(user or person(), list(services), now=NOW), marks=marks or [], now=NOW)


class ServiceWordsTests(unittest.TestCase):
    def test_a_healthy_service_says_its_days_and_what_volume_is_left(self) -> None:
        row = row_of(service())
        self.assertEqual((row.line.amount, row.line.unit, row.line.tone), ("۱۲", "روز", ""))
        self.assertEqual(row.line.detail.text, "۸ گیگ مانده از ۳۰")
        self.assertEqual(row.lead, "")

    def test_the_last_day_is_told_in_hours(self) -> None:
        self.assertEqual(row_of(service(ends_in=timedelta(hours=5, minutes=10))).line.time_text, "۵ ساعت")
        self.assertEqual(row_of(service(ends_in=timedelta(minutes=20))).line.time_text, "کمتر از ۱ ساعت")

    def test_states_without_a_number_say_one_word(self) -> None:
        cases = (
            (service(is_cancelled=True), "لغوشده", "muted"),
            (service(quota_status="limited"), "تمام شده", "danger"),
            (service(quota_status="disabled"), "خاموش", "danger"),
            (service(quota_status="on_hold", ends_in=None), "شروع نشده", "muted"),
            (service(ends_in=None), "بدون پایان", "muted"),
        )
        for made, word, tone in cases:
            line = row_of(made).line
            self.assertEqual((line.amount, line.unit, line.tone), ("", word, tone))

    def test_an_ended_service_says_since_when(self) -> None:
        line = row_of(service(ends_in=-timedelta(days=40))).line
        self.assertEqual((line.unit, line.tone), ("تمام شده", "danger"))
        self.assertTrue(line.detail.text.startswith("از "))

    def test_an_unknown_use_is_left_out_and_never_shown_as_zero(self) -> None:
        self.assertEqual(row_of(service(used_gb=None)).line.detail.text, "۳۰ گیگ")

    def test_unlimited_volume_is_said_in_words(self) -> None:
        self.assertEqual(row_of(service(limit_gb=0)).line.detail.text, "حجم نامحدود")

    def test_several_services_show_the_soonest_live_one_and_their_number(self) -> None:
        row = row_of(service(1, ends_in=-timedelta(days=2)), service(2, ends_in=timedelta(days=20)),
                     service(3, ends_in=timedelta(days=9)))
        self.assertEqual(row.lead, "۳ سرویس")
        self.assertEqual(row.line.time_text, "۹ روز")

    def test_a_customer_without_a_service_says_since_when_they_are_here(self) -> None:
        row = row_of()
        self.assertEqual((row.line.unit, row.line.tone), ("بدون سرویس", "muted"))
        self.assertTrue(row.line.detail.text.startswith("عضو از "))


class PersonMarkTests(unittest.TestCase):
    def test_the_viewer_without_the_right_sees_no_mark_of_an_ordinary_customer(self) -> None:
        self.assertEqual(person_marks(person()), [])

    def test_the_worst_mark_leads_and_the_rest_are_counted(self) -> None:
        marks = person_marks(person(is_blocked=True, is_demo=True), tag=color_tag_meta("red"), is_held=True)
        self.assertEqual(marks[0].text, "مسدود")
        self.assertEqual([m.kind for m in marks], ["state", "state", "state", "risk"])

    def test_every_customer_has_a_risk_tag_and_a_trust_score_for_who_may_see_them(self) -> None:
        marks = person_marks(person(), tag=color_tag_meta(None), trust=Trust(70, "normal"))
        self.assertEqual([(m.kind, m.text, m.tone) for m in marks], [("risk", "مطمئن", "ok"), ("trust", "اعتماد ۷۰", "")])
        self.assertEqual(marks[1].short, "۷۰")

    def test_a_low_trust_has_the_colour_of_a_problem(self) -> None:
        tones = {level: person_marks(person(), trust=Trust(10, level))[0].tone for level in ("trusted", "suspicious", "risky")}
        self.assertEqual(tones, {"trusted": "ok", "suspicious": "warn", "risky": "danger"})


class ServiceVolumeTests(unittest.TestCase):
    FRESH = timedelta(minutes=30)

    def test_what_is_left_never_goes_below_zero(self) -> None:
        self.assertEqual(service_volume(service(used_gb=31), now=NOW, fresh_for=self.FRESH).left, 0)

    def test_an_old_reading_is_not_trusted(self) -> None:
        old = service(activity_synced_at=NOW - timedelta(days=3))
        self.assertIsNone(service_volume(old, now=NOW, fresh_for=self.FRESH).left)


class MomentTests(unittest.TestCase):
    def test_a_near_day_has_a_name_and_a_far_one_a_date(self) -> None:
        now = datetime(2026, 5, 10, 9, 0, tzinfo=timezone.utc)
        for days, word in ((0, "امروز"), (-1, "دیروز"), (1, "فردا")):
            self.assertTrue(format_moment(now + timedelta(days=days), now=now).startswith(word))
        self.assertRegex(format_moment(now - timedelta(days=9), now=now), r"^1405/")


if __name__ == "__main__":
    unittest.main()
