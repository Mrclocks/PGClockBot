"""The currency label: the toman reads in Persian even where an older .env spells it in Latin."""

from __future__ import annotations

import unittest

from app.config import DEFAULT_CURRENCY, Settings


def _currency(raw: str | None) -> str:
    values = {} if raw is None else {"CURRENCY": raw}
    return Settings(_env_file=None, DATABASE_URL="postgresql+asyncpg://u:p@h/d", **values).currency


class CurrencySettingTests(unittest.TestCase):
    def test_the_default_is_the_persian_toman(self) -> None:
        self.assertEqual(_currency(None), "تومان")
        self.assertEqual(DEFAULT_CURRENCY, "تومان")

    def test_latin_spellings_of_the_toman_read_in_persian(self) -> None:
        for raw in ("Toman", "toman", " TOMAN ", '"Toman"', "IRT", "Tomans", ""):
            with self.subTest(raw=raw):
                self.assertEqual(_currency(raw), "تومان")

    def test_another_currency_is_kept(self) -> None:
        for raw in ("ریال", "USD", "تومان"):
            with self.subTest(raw=raw):
                self.assertEqual(_currency(raw), raw)


if __name__ == "__main__":
    unittest.main()
