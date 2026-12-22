"""«nan» and «inf» are not numbers in any form or bot prompt."""

from __future__ import annotations

import unittest

from app.api import cashback_pages, discount_rule_pages
from app.bot.tg_utils import parse_bot_float
from app.services.numbers import parse_float, parse_int, parse_optional_float
from app.services.plans_catalog import parse_plan_volume_gb
from app.services.service_addons import _validate_pack_fields

NOT_NUMBERS = ("nan", "NaN", "inf", "-inf", "Infinity", "1e999")


class NonFiniteNumberTests(unittest.TestCase):
    def test_every_parser_refuses_them(self) -> None:
        for parse in (parse_float, parse_optional_float, parse_bot_float):
            for raw in NOT_NUMBERS:
                with self.subTest(parse=parse.__name__, raw=raw), self.assertRaises(ValueError):
                    parse(raw)

    def test_a_whole_number_too_large_for_a_float_is_a_value_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_int("9" * 400 + ".0")

    def test_ordinary_numbers_still_parse(self) -> None:
        self.assertEqual((parse_float("۱۲٫۵"), parse_float("-3"), parse_int("12.0")), (12.5, -3.0, 12))

    def test_a_volume_pack_refuses_them(self) -> None:
        for amount in (float("nan"), float("inf")):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                _validate_pack_fields(name="x", kind="volume", amount=amount, price=1, description=None)

    def test_the_plan_volume_field(self) -> None:
        self.assertEqual((parse_plan_volume_gb(""), parse_plan_volume_gb("۲٫۵")), (None, 2.5))
        for raw in (*NOT_NUMBERS, "abc", "-1", "1000001"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_plan_volume_gb(raw)

    def test_the_percent_fields(self) -> None:
        for percent_bps in (cashback_pages._percent_bps, discount_rule_pages._percent_bps):
            self.assertEqual((percent_bps({"percent": "2٫5"}), percent_bps({})), (250, 0))
            for raw in (*NOT_NUMBERS, "2,5", "abc", "101"):
                with self.subTest(raw=raw), self.assertRaises(ValueError):
                    percent_bps({"percent": raw})


if __name__ == "__main__":
    unittest.main()
