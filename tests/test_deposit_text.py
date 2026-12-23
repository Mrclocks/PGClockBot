"""Reading a deposit from pasted text: labelled facts only, never a guess."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from unittest.mock import patch

from app.services import deposit_text as reader
from app.services.jalali_date import gregorian_to_jalali

TODAY = date(2026, 12, 23)
RECEIPT = """انتقال کارت به کارت موفق
مبلغ: ۲,۵۰۰,۰۰۰ ریال
کارت مبدا: ۵۸۹۲-۱۰**-****-۵۵۵۵
به کارت: ۶۰۳۷-۹۹**-****-۱۲۳۴
تاریخ: ۱۴۰۵/۰۹/۲۵ ۱۲:۳۰
شماره ارجاع: 998877665544
شماره پیگیری: ۱۲۳۴۵۶"""


class DepositTextTests(unittest.TestCase):
    def setUp(self) -> None:
        clock = patch.object(reader, "today", return_value=TODAY)
        clock.start()
        self.addCleanup(clock.stop)

    def test_a_shared_receipt_fills_every_field_in_toman(self) -> None:
        self.assertEqual(
            reader.read_deposit_text(RECEIPT), reader.DepositFacts(250_000, "123456", "1234", date(2026, 12, 16))
        )

    def test_an_amount_without_a_unit_or_two_amounts_stay_empty(self) -> None:
        for text in ("واریز 2,500,000+", "مبلغ 1,000 تومان\nمبلغ 2,000 تومان", "مبلغ 1005 ریال", "مبلغ 0 تومان"):
            with self.subTest(text=text):
                self.assertIsNone(reader.read_deposit_text(text).amount)

    def test_unrelated_or_hostile_text_gives_nothing(self) -> None:
        for text in (None, "", "سلام خوبی", "<b>پیگیری</b> کن", "پیگیری: abcdef", "1" * 10_000, "مبلغ" * 3000):
            with self.subTest(text=str(text)[:20]):
                self.assertTrue(reader.read_deposit_text(text).is_empty)

    def test_every_jalali_day_converts_back_to_itself(self) -> None:
        day = date(2012, 3, 20)
        while day < date(2036, 1, 1):
            self.assertEqual(reader.jalali_to_date(*gregorian_to_jalali(day.year, day.month, day.day)), day)
            day += timedelta(days=1)

    def test_typed_values_are_checked(self) -> None:
        self.assertEqual(reader.parse_tracking(" ۱۲-۳۴ 56 "), "123456")
        self.assertEqual(reader.parse_card_last4("۶۰۳۷ ۹۹۱۱ ۲۲۳۳ ۴۴۵۵"), "4455")
        self.assertEqual(reader.parse_amount("۲۵۰٬۰۰۰"), 250_000)
        for call, raw in ((reader.parse_tracking, "۱۲"), (reader.parse_tracking, "12<script>"), (reader.parse_card_last4, "123"),
                          (reader.parse_amount, "-5"), (reader.parse_amount, "0"), (reader.parse_amount, "9" * 12),
                          (reader.parse_amount, "1.5"), (reader.parse_paid_on, "1404/12/30"), (reader.parse_paid_on, "1405/13/01"),
                          (reader.parse_paid_on, "1405/11/01"), (reader.parse_paid_on, "1395/01/01")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                call(raw)


if __name__ == "__main__":
    unittest.main()
