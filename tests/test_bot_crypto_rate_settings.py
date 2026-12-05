"""Crypto conversion settings in the owner and shop bots.

Only the quote validity is a plain setting; the API address, divisor and margin belong to each asset's
rule (its editor is tested in tests/test_crypto_rate_rules.py). Values a shop saved for them before
each asset had its own are written into every asset's rule, so nothing it set is lost.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import admin_settings, reseller_settings
from app.services.bot_setting_values import NUMBER_BOUNDS, SELECT_OPTIONS
from app.services.crypto_rates import config_from_settings, stored_rules

SHARED_KEYS = ("crypto_rate_api_url", "crypto_rate_api_divisor", "crypto_rate_margin_percent")
SHOP_ID = 31
EARLIER_SHARED = {
    "crypto_rate_api_url": "https://api.example.com/rate",
    "crypto_rate_api_divisor": "10",
    "crypto_rate_margin_percent": "1.5",
}


class EarlierSharedValueTests(unittest.TestCase):
    def test_each_asset_rule_carries_the_values_saved_for_all_assets(self) -> None:
        settings = {**EARLIER_SHARED, "crypto_asset_rates": json.dumps({"USDT": {"mode": "api", "path": "data.0.price"}})}
        rule = stored_rules(settings)["USDT"]
        self.assertEqual((rule.url, rule.divisor, rule.margin), ("https://api.example.com/rate", "10", "1.5"))
        resolved = config_from_settings(settings).assets["USDT"]
        self.assertEqual((resolved.api_url, resolved.margin_bps, str(resolved.divisor)), (rule.url, 150, "10"))

    def test_an_asset_own_value_wins_and_defaults_are_not_written(self) -> None:
        own = {"mode": "api", "path": "p", "url": "https://rates.example.org/x", "margin": "0.5"}
        settings = {
            "crypto_rate_api_url": "",
            "crypto_rate_api_divisor": "1",
            "crypto_rate_margin_percent": "0",
            "crypto_asset_rates": json.dumps({"TON": own, "USDT": {"mode": "manual", "manual": "98500"}}),
        }
        rules = stored_rules(settings)
        self.assertEqual((rules["TON"].url, rules["TON"].margin, rules["TON"].divisor), (own["url"], "0.5", ""))
        self.assertEqual((rules["USDT"].url, rules["USDT"].margin, rules["USDT"].divisor), ("", "", ""))

    def test_the_single_asset_setup_also_gets_them(self) -> None:
        settings = {**EARLIER_SHARED, "crypto_rate_mode": "api", "crypto_rate_asset": "USDT", "crypto_rate_api_path": "p"}
        self.assertEqual(stored_rules(settings)["USDT"].url, "https://api.example.com/rate")


class FieldTests(unittest.TestCase):
    def test_both_bots_offer_only_the_quote_validity_as_a_plain_field(self) -> None:
        for fields in (admin_settings.FIELDS, reseller_settings.FIELDS):
            self.assertIn("crypto_quote_minutes", fields)
            for key in (*SHARED_KEYS, "crypto_rate_mode", "crypto_rate_asset", "crypto_rate_manual", "crypto_rate_api_path"):
                self.assertNotIn(key, fields)
        self.assertNotIn("crypto_rate_mode", SELECT_OPTIONS)
        self.assertEqual(NUMBER_BOUNDS["crypto_quote_minutes"], (1, 120))


class ShopSaveTests(unittest.IsolatedAsyncioTestCase):
    async def save(self, key: str, text: str) -> tuple[AsyncMock, MagicMock]:
        state = AsyncMock(get_data=AsyncMock(return_value={"edit_key": key}))
        message = MagicMock(text=text, entities=None, answer=AsyncMock(), delete=AsyncMock())
        with (
            patch.object(reseller_settings, "_gate", AsyncMock(return_value=(SimpleNamespace(user_id=SHOP_ID), None))),
            patch.object(reseller_settings, "set_setting", AsyncMock()) as saved,
            patch.object(reseller_settings, "_close_input_to_location", AsyncMock()),
        ):
            await reseller_settings.settings_edit_save(message, state, MagicMock(), SimpleNamespace(id=1))
        return saved, message

    async def test_valid_minutes_are_saved_for_the_shop(self) -> None:
        saved, _ = await self.save("crypto_quote_minutes", "20")
        self.assertEqual(saved.await_args.args[1:], ("crypto_quote_minutes", "20"))
        self.assertEqual(saved.await_args.kwargs["reseller_id"], SHOP_ID)

    async def test_bad_number_is_refused(self) -> None:
        saved, _ = await self.save("crypto_quote_minutes", "500")
        saved.assert_not_awaited()


class OwnerSaveTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_minutes_are_saved_with_latin_digits(self) -> None:
        actor = patch.object(admin_settings, "_ensure_settings_actor", AsyncMock(return_value=True))
        actor.start()
        self.addCleanup(actor.stop)
        state = AsyncMock(get_data=AsyncMock(return_value={"edit_key": "crypto_quote_minutes"}))
        message = MagicMock(text="۲۰", entities=None, answer=AsyncMock(), delete=AsyncMock())
        with (
            patch.object(admin_settings, "_is_admin", return_value=True),
            patch.object(admin_settings, "set_setting", AsyncMock()) as saved,
            patch.object(admin_settings, "_finish_settings_text_edit", AsyncMock()),
        ):
            await admin_settings.settings_edit_save(message, state, MagicMock(), SimpleNamespace(id=1))
        self.assertEqual(saved.await_args.args[1:], ("crypto_quote_minutes", "20"))


if __name__ == "__main__":
    unittest.main()
