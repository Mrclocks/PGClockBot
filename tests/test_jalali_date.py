"""Service dates are shown in the Jalali calendar, Tehran time."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from app.services.formatting import format_expire, format_expire_short
from app.services.jalali_date import format_jalali, gregorian_to_jalali
from app.services.numbers import to_fa_digits
from app.services.service_card_rich import build_service_card_rich


class JalaliDateTests(unittest.TestCase):
    def test_nowruz_starts_jalali_year(self) -> None:
        self.assertEqual(gregorian_to_jalali(2026, 3, 21), (1405, 1, 1))
        self.assertEqual(gregorian_to_jalali(2026, 3, 20), (1404, 12, 29))

    def test_format_is_zero_padded_and_uses_tehran_time(self) -> None:
        late_utc = datetime(2026, 3, 20, 21, 0, tzinfo=timezone.utc)
        self.assertEqual(format_jalali(late_utc), "1405/01/01")
        self.assertEqual(format_jalali(late_utc, with_time=True), "1405/01/01 00:30")

    def test_naive_value_is_treated_as_utc(self) -> None:
        self.assertEqual(format_jalali(datetime(2026, 12, 1, 10, 0), with_time=True), "1405/09/10 13:30")


class ServiceExpireDisplayTests(unittest.TestCase):
    def test_short_expire_shows_jalali_date(self) -> None:
        expire = datetime(2027, 1, 1, tzinfo=timezone.utc)
        self.assertTrue(format_expire_short(expire).startswith("1405/10/11 · "))

    def test_expired_service_shows_jalali_date(self) -> None:
        expire = datetime(2026, 3, 21, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(format_expire_short(expire), "1405/01/01 · منقضی")

    def test_long_expire_shows_jalali_date_and_time(self) -> None:
        expire = datetime(2027, 1, 1, tzinfo=timezone.utc)
        self.assertTrue(format_expire(expire).startswith("1405/10/11 03:30 ("))

    def test_rich_service_card_expiry_is_jalali(self) -> None:
        expire = datetime.now(timezone.utc) + timedelta(days=10)
        info = {"username": "u1", "status": "active", "used_traffic": 0, "data_limit": 0, "expire": expire.isoformat()}
        dumped = str(build_service_card_rich(info, ui={}).model_dump(mode="json"))
        self.assertIn(to_fa_digits(format_jalali(expire, with_time=True)), dumped)
        self.assertNotIn(to_fa_digits(expire.strftime("%Y/%m/%d")), dumped)


if __name__ == "__main__":
    unittest.main()
