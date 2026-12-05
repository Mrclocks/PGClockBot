"""Crypto amounts from a shop's per-asset rates: safe fetching, exact integer math, locked quotes, per-shop isolation."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.db.models import BotUser, Order, Payment, ResellerProfile, ResellerSetting, Role, Setting
from app.services import crypto_rate_fetch as fetch
from app.services import crypto_rates as cr
from app.services import url_safety
from app.services.crypto_rates import (
    RateUnavailable,
    amount_micro,
    config_from_settings,
    current_rate,
    format_amount,
    parse_decimal,
    quote_for,
    quote_for_wallet,
    quote_lines,
    record_crypto_payment,
    step_decimals,
    store_api_rate,
    wallet_line,
)
from app.services.url_safety import UnsafeUrlError, ensure_host_resolves_public, validate_public_https_url
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
WALLET = {"id": "w1", "asset": "USDT", "network": "TRC20", "address": "TXaddress000000001"}


def rules(**assets: dict) -> dict[str, str]:
    """Settings that store these asset rules (asset symbol -> rule fields)."""
    return {cr.ASSETS_KEY: json.dumps(assets)}


def _rule(asset: str = "USDT", **changes) -> cr.AssetRate:
    base = {
        "asset": asset, "mode": "manual", "manual_rate": Decimal("98500"), "api_url": "https://rates.example/price",
        "api_path": "data.price", "divisor": Decimal(1), "margin_bps": 0, "decimals": None,
    }
    base.update(changes)
    return cr.AssetRate(**base)


# The source of the default _rule(): where a rate stored for it was read from.
SOURCE = _rule().rate_source


def _rule_in(settings: dict, asset: str) -> cr.AssetRate:
    return config_from_settings(settings).assets[asset]


def _api_rate_in(scope: int, settings: dict, asset: str) -> Decimal | None:
    """The API rate the shop would quote this asset with under these settings."""
    hit = cr.api_rate(_rule_in(settings, asset), scope)
    return hit[0] if hit else None


def _failure_in(scope: int, settings: dict, asset: str) -> str:
    return fetch.last_failure(scope, _rule_in(settings, asset))


def _config(*rates: cr.AssetRate, minutes: int = 15) -> cr.RateConfig:
    rates = rates or (_rule(),)
    return cr.RateConfig(assets={rate.asset: rate for rate in rates}, quote_minutes=minutes)


class UrlSafetyTests(unittest.IsolatedAsyncioTestCase):
    def test_only_a_public_https_address_on_the_default_port_is_accepted(self) -> None:
        self.assertEqual(validate_public_https_url("https://rates.example/v1/p?x=1")[1], "rates.example")
        for bad in (
            "http://rates.example/p", "ftp://rates.example", "https://user:pw@rates.example/p", "https://rates.example:8443/p",
            "https://localhost/p", "https://127.0.0.1/p", "https://10.0.0.5/p", "https://192.168.1.1/p", "https://169.254.169.254/",
            "https://[::1]/p", "https://metadata.google.internal/", "https://printer.local/", "https://intranet/p", "", "   ",
            "https://rates.example/p q", "https://" + "a" * 600 + ".example/", "https://rates.example/\x00",
        ):
            with self.subTest(url=bad), self.assertRaises(UnsafeUrlError):
                validate_public_https_url(bad)

    async def test_a_name_that_resolves_to_a_private_address_is_refused(self) -> None:
        with patch.object(url_safety, "_resolve", return_value=["93.184.216.34"]):
            await ensure_host_resolves_public("rates.example")
        for answers in (["10.0.0.7"], ["93.184.216.34", "127.0.0.1"], ["fd00::1"], []):
            with self.subTest(answers=answers), patch.object(url_safety, "_resolve", return_value=answers), self.assertRaises(UnsafeUrlError):
                await ensure_host_resolves_public("rates.example")
        with patch.object(url_safety, "_resolve", side_effect=OSError("no such host")), self.assertRaises(UnsafeUrlError):
            await ensure_host_resolves_public("rates.example")


class LegacyConfigTests(unittest.TestCase):
    """A shop that saved the single-asset conversion keeps converting exactly as before."""

    def test_conversion_is_off_by_default_and_for_anything_unknown(self) -> None:
        self.assertEqual(DEFAULT_SETTINGS["crypto_rate_mode"], "off")
        self.assertEqual(DEFAULT_SETTINGS[cr.ASSETS_KEY], "")
        self.assertIsNone(config_from_settings(DEFAULT_SETTINGS))
        for mode in (None, "", "off", "auto", "MANUALL", True):
            with self.subTest(mode=mode):
                self.assertIsNone(config_from_settings({"crypto_rate_mode": mode}))
        self.assertIsNone(config_from_settings({"crypto_rate_mode": "manual", "crypto_rate_asset": "US DT!"}))

    def test_the_old_single_asset_setup_is_read_as_one_rule_with_two_decimals(self) -> None:
        config = config_from_settings({
            "crypto_rate_mode": "api", "crypto_rate_asset": " usdt ", "crypto_rate_manual": "98500.5",
            "crypto_rate_api_url": " https://rates.example/p ", "crypto_rate_api_path": "data.price",
            "crypto_rate_api_divisor": "10", "crypto_rate_margin_percent": "1.5", "crypto_quote_minutes": "30",
        })
        rule = config.assets["USDT"]
        self.assertEqual(
            (rule.mode, rule.manual_rate, rule.api_url, rule.api_path, rule.divisor, rule.margin_bps, rule.decimals),
            ("api", Decimal("98500.5"), "https://rates.example/p", "data.price", Decimal(10), 150, 2),
        )
        self.assertEqual((list(config.assets), config.quote_minutes), (["USDT"], 30))

    def test_saved_rules_replace_the_old_setup_even_when_they_convert_nothing(self) -> None:
        legacy = {"crypto_rate_mode": "manual", "crypto_rate_manual": "98500"}
        self.assertIsNotNone(config_from_settings(legacy))
        self.assertIsNone(config_from_settings({**legacy, cr.ASSETS_KEY: "{}"}))
        self.assertIsNone(config_from_settings({**legacy, **rules(USDT={"mode": "off", "manual": "98500"})}))

    def test_malformed_numbers_fall_back_to_safe_values(self) -> None:
        config = config_from_settings({
            "crypto_rate_mode": "manual", "crypto_rate_manual": "-5", "crypto_rate_api_divisor": "abc",
            "crypto_rate_margin_percent": "500", "crypto_quote_minutes": "9999",
        })
        rule = config.assets["USDT"]
        self.assertEqual((rule.manual_rate, rule.divisor, rule.margin_bps, config.quote_minutes), (None, Decimal(1), 0, 120))
        for raw in ("0", "-1", "1e5", "1,5", "NaN", "inf", "٥", "1.1234567", "9999999999999"):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_decimal(raw))
        self.assertEqual(parse_decimal("98500"), Decimal("98500"))


class AssetRuleConfigTests(unittest.TestCase):
    def test_each_asset_has_its_own_mode_and_rate(self) -> None:
        config = config_from_settings(rules(
            USDT={"mode": "manual", "manual": "98500"},
            TON={"mode": "api", "path": "stats.ton-rls.latest", "manual": "240000"},
            TRX={"mode": "off", "manual": "30000"},
        ))
        self.assertEqual(sorted(config.assets), ["TON", "USDT"])
        self.assertEqual((config.assets["USDT"].mode, config.assets["USDT"].manual_rate), ("manual", Decimal("98500")))
        self.assertEqual((config.assets["TON"].mode, config.assets["TON"].api_path), ("api", "stats.ton-rls.latest"))

    def test_shop_wide_values_are_defaults_an_asset_may_override(self) -> None:
        shared = {
            "crypto_rate_api_url": "https://all.example/stats", "crypto_rate_api_divisor": "10",
            "crypto_rate_margin_percent": "2", "crypto_quote_minutes": "20",
        }
        config = config_from_settings({**shared, **rules(
            USDT={"mode": "api", "path": "a"},
            TON={"mode": "api", "path": "b", "url": "https://ton.example/p", "divisor": "1", "margin": "0", "decimals": "3"},
        )})
        usdt, ton = config.assets["USDT"], config.assets["TON"]
        self.assertEqual((usdt.api_url, usdt.divisor, usdt.margin_bps, usdt.decimals), ("https://all.example/stats", Decimal(10), 200, None))
        self.assertEqual((ton.api_url, ton.divisor, ton.margin_bps, ton.decimals), ("https://ton.example/p", Decimal(1), 0, 3))
        self.assertEqual(config.quote_minutes, 20)

    def test_stored_rules_are_read_strictly(self) -> None:
        stored = cr.stored_rules(rules(
            usdt={"mode": "MANUAL", "manual": 98500}, **{"US DT": {"mode": "manual"}, "<b>": {"mode": "api"}},
            TON="not a rule", BTC={"mode": "sell", "decimals": "9"},
        ))
        self.assertEqual(sorted(stored), ["BTC", "USDT"])
        self.assertEqual((stored["USDT"].mode, stored["USDT"].manual), ("manual", "98500"))
        self.assertEqual(stored["BTC"].mode, "off")
        self.assertIsNone(config_from_settings(rules(BTC={"mode": "manual", "manual": "1", "decimals": "9"})).assets["BTC"].decimals)
        for raw in ("{", "[1, 2]", "null", '"USDT"'):
            with self.subTest(raw=raw):
                self.assertEqual(cr.stored_rules({cr.ASSETS_KEY: raw}), {})
        many = {f"A{i:02d}": {"mode": "manual", "manual": "1"} for i in range(cr.MAX_ASSETS + 5)}
        self.assertEqual(len(cr.stored_rules(rules(**many))), cr.MAX_ASSETS)

    def test_rules_survive_a_save_and_read(self) -> None:
        saved = {"USDT": cr.AssetRule(mode="api", path="a.b", margin="1.5"), "TON": cr.AssetRule()}
        self.assertEqual(cr.stored_rules({cr.ASSETS_KEY: cr.dump_rules(saved)}), saved)

    def test_the_settings_group_offers_the_per_asset_rules_and_the_quote_validity_only(self) -> None:
        keys = {item[0] for item in SETTING_GROUPS["رمزارز"]}
        self.assertTrue({cr.ASSETS_KEY, cr.MINUTES_KEY} <= keys)
        self.assertFalse({cr.MODE_KEY, cr.ASSET_KEY, cr.MANUAL_KEY, cr.PATH_KEY, cr.URL_KEY, cr.DIVISOR_KEY, cr.MARGIN_KEY} & keys)


class JsonPathTests(unittest.TestCase):
    def test_numbers_are_read_from_nested_keys_and_list_positions(self) -> None:
        payload = {"stats": {"usdt-rls": {"latest": "1051000.5"}}, "data": [{"price": 98700}], "n": 3.5}
        self.assertEqual(fetch.extract_number(payload, "stats.usdt-rls.latest"), Decimal("1051000.5"))
        self.assertEqual(fetch.extract_number(payload, "data.0.price"), Decimal(98700))
        self.assertEqual(fetch.extract_number(payload, "n"), Decimal("3.5"))

    def test_anything_that_is_not_a_positive_finite_number_is_refused(self) -> None:
        payload = {"a": True, "b": None, "c": [1], "d": "abc", "e": "NaN", "f": "Infinity", "g": -4, "h": 0, "i": {"j": 1}}
        for path in ("a", "b", "c", "d", "e", "f", "g", "h", "i", "missing", "i.k", "c.5", "", ".", "a.b.c.d.e.f.g.h.i.j"):
            with self.subTest(path=path), self.assertRaises(RateUnavailable):
                fetch.extract_number(payload, path)


class MathTests(unittest.TestCase):
    def test_the_amount_is_exact_integer_math_rounded_up_to_two_decimals(self) -> None:
        micro = amount_micro(90_000, Decimal("98500"), 0, decimals=2)
        self.assertIsInstance(micro, int)
        self.assertEqual(format_amount(micro), "0.92")  # 0.9137 USDT -> 0.92
        self.assertEqual(micro % 10_000, 0)
        self.assertEqual(format_amount(amount_micro(985_000, Decimal("98500"), 0, decimals=2)), "10.00")
        self.assertEqual(format_amount(amount_micro(985_001, Decimal("98500"), 0, decimals=2)), "10.01")

    def test_automatic_decimals_keep_one_step_near_a_thousand_toman(self) -> None:
        cases = {
            Decimal("98500"): 2, Decimal("100001"): 3, Decimal("240000"): 3, Decimal("30000"): 2,
            Decimal("400000000"): 6, Decimal("10000000000"): 6, Decimal("2.5"): 0, Decimal("0.002"): 0,
        }
        for rate, places in cases.items():
            with self.subTest(rate=rate):
                self.assertEqual(step_decimals(rate, None), places)
        self.assertEqual(step_decimals(Decimal("10000000000"), 2), 2)

    def test_an_expensive_asset_is_not_rounded_up_to_many_times_the_price(self) -> None:
        btc = Decimal("10000000000")  # ten billion toman per coin
        micro = amount_micro(500_000, btc, 0, decimals=step_decimals(btc, None))
        self.assertEqual(format_amount(micro), "0.00005")
        self.assertLess(Decimal(micro) / 10**6 * btc, Decimal(500_000) + btc / 10**6 + 1)

    def test_the_margin_raises_the_amount_and_the_customer_never_underpays(self) -> None:
        for rate in (Decimal("98500.25"), Decimal("240000"), Decimal("10000000000"), Decimal("0.5")):
            for toman in (1, 999, 50_000, 90_000, 1_234_567, 99_999_999):
                for bps in (0, 150, 2000):
                    with self.subTest(rate=rate, toman=toman, bps=bps):
                        micro = amount_micro(toman, rate, bps, decimals=step_decimals(rate, None))
                        self.assertGreaterEqual(Decimal(micro) / 10**6 * rate, Decimal(toman) * (10_000 + bps) / 10_000 - Decimal("0.0001"))
        self.assertGreater(amount_micro(1_000_000, Decimal("98500"), 200, decimals=2), amount_micro(1_000_000, Decimal("98500"), 0, decimals=2))

    def test_amounts_are_shown_without_needless_zeros(self) -> None:
        self.assertEqual([format_amount(m) for m in (10_000_000, 920_000, 50, 1_500_000_000, 1)], ["10.00", "0.92", "0.00005", "1500.00", "0.000001"])
        self.assertEqual(cr.format_rate(Decimal("98500")), "98,500")
        self.assertEqual(cr.format_rate(Decimal("0.00215")), "0.0021")


class RateCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        cr.forget_rates()
        self.addCleanup(cr.forget_rates)

    def test_api_mode_uses_a_fresh_cached_rate_then_falls_back_to_the_manual_one(self) -> None:
        rule = _rule(mode="api")
        store_api_rate(0, "USDT", Decimal("99000"), source=SOURCE, now=1000.0)
        self.assertEqual(current_rate(rule, 0, now=1100.0), Decimal("99000"))
        self.assertEqual(current_rate(rule, 0, now=1000.0 + cr.RATE_MAX_AGE_SECONDS + 1), Decimal("98500"))
        self.assertIsNone(current_rate(_rule(mode="api", manual_rate=None), 0, now=1000.0 + cr.RATE_MAX_AGE_SECONDS + 1))
        self.assertEqual(current_rate(_rule(mode="manual"), 0, now=1100.0), Decimal("98500"))

    def test_a_sudden_jump_is_ignored_until_it_has_lasted(self) -> None:
        self.assertTrue(store_api_rate(0, "USDT", Decimal("100000"), source=SOURCE, now=0.0))
        self.assertFalse(store_api_rate(0, "USDT", Decimal("160000"), source=SOURCE, now=60.0))
        self.assertFalse(store_api_rate(0, "USDT", Decimal("60000"), source=SOURCE, now=120.0))
        self.assertTrue(store_api_rate(0, "USDT", Decimal("110000"), source=SOURCE, now=180.0))
        self.assertTrue(store_api_rate(0, "USDT", Decimal("200000"), source=SOURCE, now=180.0 + cr.JUMP_GUARD_SECONDS + 1))

    def test_a_rate_read_before_the_address_path_or_divisor_changed_is_never_quoted(self) -> None:
        old = _rule(mode="api", manual_rate=Decimal("260000"))
        store_api_rate(0, "USDT", Decimal("2222220"), source=old.rate_source, now=0.0)
        self.assertEqual(current_rate(old, 0, now=60.0), Decimal("2222220"))
        changed = {
            "path": _rule(mode="api", manual_rate=Decimal("260000"), api_path="result.symbols.USDTTMN.stats.lastPrice"),
            "address": _rule(mode="api", manual_rate=Decimal("260000"), api_url="https://other.example/p"),
            "divisor": _rule(mode="api", manual_rate=Decimal("260000"), divisor=Decimal(10)),
            "cleared address": _rule(mode="api", manual_rate=Decimal("260000"), api_url=""),
            "cleared path": _rule(mode="api", manual_rate=Decimal("260000"), api_path=""),
        }
        for label, rule in changed.items():
            with self.subTest(label):
                self.assertEqual(current_rate(rule, 0, now=60.0), Decimal("260000"), "the backup rate is used instead")
                self.assertIsNone(cr.api_rate(rule, 0, now=60.0))

    def test_margin_and_decimals_do_not_discard_a_rate(self) -> None:
        store_api_rate(0, "USDT", Decimal("99000"), source=SOURCE, now=0.0)
        self.assertEqual(current_rate(_rule(mode="api", margin_bps=150, decimals=3), 0, now=60.0), Decimal("99000"))

    def test_a_corrected_setup_is_not_held_back_by_the_jump_guard_of_the_wrong_one(self) -> None:
        wrong = _rule(mode="api", api_path="stats.wrong")
        right = _rule(mode="api", api_path="stats.right")
        self.assertTrue(store_api_rate(0, "USDT", Decimal("2222220"), source=wrong.rate_source, now=0.0))
        self.assertTrue(store_api_rate(0, "USDT", Decimal("98500"), source=right.rate_source, now=60.0))
        self.assertEqual(current_rate(right, 0, now=61.0), Decimal("98500"))
        self.assertIsNone(cr.api_rate(wrong, 0, now=61.0))

    def test_each_shop_and_each_asset_has_its_own_rate_and_jump_guard(self) -> None:
        store_api_rate(0, "USDT", Decimal("100000"), source=SOURCE, now=0.0)
        store_api_rate(7, "USDT", Decimal("90000"), source=SOURCE, now=0.0)
        self.assertTrue(store_api_rate(0, "TON", Decimal("240000"), source=SOURCE, now=1.0), "another asset is not a jump")
        usdt = _rule(mode="api", manual_rate=None)
        self.assertEqual(current_rate(usdt, 0, now=10.0), Decimal("100000"))
        self.assertEqual(current_rate(usdt, 7, now=10.0), Decimal("90000"))
        self.assertIsNone(current_rate(usdt, 8, now=10.0))
        self.assertEqual(current_rate(_rule("TON", mode="api", manual_rate=None), 0, now=10.0), Decimal("240000"))
        self.assertIsNone(current_rate(_rule("TON", mode="api", manual_rate=None), 7, now=10.0))


class QuoteTests(unittest.TestCase):
    def setUp(self) -> None:
        cr.forget_rates()
        self.addCleanup(cr.forget_rates)

    def test_no_quote_when_conversion_is_off_or_the_asset_has_no_rule(self) -> None:
        self.assertIsNone(quote_for(None, scope=0, wallet_asset="USDT", toman=90_000))
        self.assertIsNone(quote_for(_config(), scope=0, wallet_asset="TRX", toman=90_000))
        self.assertIsNotNone(quote_for(_config(), scope=0, wallet_asset=" usdt ", toman=90_000))

    def test_two_assets_are_quoted_each_at_its_own_rate_and_step(self) -> None:
        config = _config(_rule("USDT"), _rule("TON", manual_rate=Decimal("240000")), _rule("BTC", manual_rate=Decimal("10000000000")))
        usdt = quote_for(config, scope=0, wallet_asset="USDT", toman=985_000, now=NOW)
        ton = quote_for(config, scope=0, wallet_asset="TON", toman=985_000, now=NOW)
        btc = quote_for(config, scope=0, wallet_asset="BTC", toman=985_000, now=NOW)
        self.assertEqual([(q.asset, format_amount(q.amount_micro)) for q in (usdt, ton, btc)],
                         [("USDT", "10.00"), ("TON", "4.105"), ("BTC", "0.000099")])

    def test_a_quote_locks_amount_rate_and_expiry(self) -> None:
        quote = quote_for(_config(minutes=20), scope=0, wallet_asset="USDT", toman=985_000, now=NOW)
        self.assertEqual((quote.asset, format_amount(quote.amount_micro), quote.rate_scaled), ("USDT", "10.00", 985_000_000))
        self.assertEqual(quote.expires_at, NOW + timedelta(minutes=20))

    def test_without_a_usable_rate_only_that_asset_is_refused(self) -> None:
        config = _config(_rule("USDT"), _rule("TON", mode="api", manual_rate=None))
        with self.assertRaises(RateUnavailable):
            quote_for(config, scope=3, wallet_asset="TON", toman=90_000)
        self.assertIsNotNone(quote_for(config, scope=3, wallet_asset="USDT", toman=90_000))
        with self.assertRaises(RateUnavailable):
            quote_for(config, scope=0, wallet_asset="USDT", toman=0)

    def test_an_absurdly_small_rate_is_refused_instead_of_overflowing(self) -> None:
        with self.assertRaises(RateUnavailable):
            quote_for(_config(_rule(manual_rate=Decimal("0.000001"))), scope=0, wallet_asset="USDT", toman=500_000_000)

    def test_a_wallet_is_quoted_with_its_shops_own_rules(self) -> None:
        ui = rules(USDT={"mode": "manual", "manual": "98500"})
        quote = quote_for_wallet(ui, scope=None, wallet=WALLET, toman=985_000)
        self.assertEqual(format_amount(quote.amount_micro), "10.00")
        self.assertIsNone(quote_for_wallet(ui, scope=4, wallet={**WALLET, "asset": "TON"}, toman=985_000))
        api_ui = rules(USDT={"mode": "api", "path": "p", "url": "https://rates.example/p"})
        store_api_rate(4, "USDT", Decimal("100000"), source=_rule_in(api_ui, "USDT").rate_source)
        self.assertEqual(format_amount(quote_for_wallet(api_ui, scope=4, wallet=WALLET, toman=1_000_000).amount_micro), "10.00")
        with self.assertRaises(RateUnavailable):
            quote_for_wallet(api_ui, scope=5, wallet=WALLET, toman=1_000_000)


def _whole_market(markets: int = 1200) -> dict:
    """An answer shaped like an exchange's every-market endpoint: several hundred KB, the asked number deep inside."""
    symbols = {
        f"COIN{index}TMN": {"symbol": f"COIN{index}TMN", "stats": {"lastPrice": str(1000 + index), "volume": "123456.789"},
                            "description": "x" * 300}
        for index in range(markets)
    }
    symbols["USDTTMN"] = {"symbol": "USDTTMN", "stats": {"lastPrice": "98500", "volume": "1"}}
    return {"result": {"symbols": symbols}, "success": True}


class FetchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.calls: list[str] = []
        cr.forget_rates()
        fetch.forget_failures()
        self.addCleanup(cr.forget_rates)
        self.addCleanup(fetch.forget_failures)

    def _client(self, handler) -> httpx.AsyncClient:
        def wrapped(request: httpx.Request) -> httpx.Response:
            self.calls.append(str(request.url))
            return handler(request)

        return httpx.AsyncClient(transport=httpx.MockTransport(wrapped), follow_redirects=False)

    async def _run(self, handler, coro_factory):
        client = self._client(handler)
        try:
            with patch.object(fetch, "_client", client), patch.object(url_safety, "_resolve", return_value=["93.184.216.34"]):
                return await coro_factory()
        finally:
            await client.aclose()

    async def _rate(self, handler, **changes) -> Decimal:
        rule = _rule(mode="api", **changes)
        return await self._run(handler, lambda: self._fetch_rate(rule))

    async def _fetch_rate(self, rule: cr.AssetRate) -> Decimal:
        return fetch.rate_from_payload(await fetch.fetch_payload(rule.api_url), rule)

    async def test_a_valid_response_gives_the_rate_with_the_divisor_applied(self) -> None:
        rate = await self._rate(lambda r: httpx.Response(200, json={"data": {"price": "985000"}}), divisor=Decimal(10))
        self.assertEqual(rate, Decimal("98500"))

    async def test_an_expensive_assets_rate_is_accepted(self) -> None:
        rate = await self._rate(lambda r: httpx.Response(200, json={"data": {"price": "100000000000"}}), divisor=Decimal(10))
        self.assertEqual(rate, Decimal("10000000000"))

    async def test_every_bad_answer_is_unavailable_with_its_reason_not_a_crash(self) -> None:
        cases = {
            "status": (httpx.Response(503, json={}), "API جواب خطا داد (کد ۵۰۳)."),
            "redirect": (httpx.Response(302, headers={"location": "http://10.0.0.1/"}), "API جواب خطا داد (کد ۳۰۲)."),
            "not json": (httpx.Response(200, content=b"<html>hi</html>"), fetch.NOT_JSON),
            "too deep": (httpx.Response(200, content=b"[" * 100_000 + b"]" * 100_000), fetch.NOT_JSON),
            "no number": (httpx.Response(200, json={"data": {}}), fetch.NO_NUMBER),
            "absurd": (httpx.Response(200, json={"data": {"price": "99999999999999"}}), fetch.OUT_OF_RANGE),
            "too large": (httpx.Response(200, content=b"[" + b"1," * (fetch.MAX_RESPONSE_BYTES // 2) + b"1]"), fetch.TOO_LARGE),
        }
        for label, (response, reason) in cases.items():
            with self.subTest(label), self.assertRaises(fetch.RateFetchError) as caught:
                await self._rate(lambda r, response=response: response)
            self.assertEqual(caught.exception.reason, reason)
            self.assertEqual(str(caught.exception), cr.UNAVAILABLE_TEXT, "the customer still sees the safe text")

    async def test_a_whole_market_answer_of_several_hundred_kb_is_read(self) -> None:
        body = json.dumps(_whole_market()).encode()
        self.assertGreater(len(body), 400_000)
        self.assertLess(len(body), fetch.MAX_RESPONSE_BYTES)
        with patch.object(fetch.asyncio, "to_thread", wraps=asyncio.to_thread) as off_loop:
            rate = await self._rate(lambda r: httpx.Response(200, content=body), api_path="result.symbols.USDTTMN.stats.lastPrice")
        self.assertEqual(rate, Decimal("98500"))
        self.assertIn(fetch._parse_json, [call.args[0] for call in off_loop.call_args_list], "the JSON is parsed off the event loop")

    async def test_an_answer_declared_too_large_is_refused_before_its_body_is_read(self) -> None:
        def huge(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-length": str(fetch.MAX_RESPONSE_BYTES + 1)}, content=b"{}")

        with self.assertRaises(fetch.RateFetchError) as caught:
            await self._rate(huge)
        self.assertEqual(caught.exception.reason, fetch.TOO_LARGE)

    async def test_a_transport_failure_says_the_api_did_not_answer(self) -> None:
        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("slow", request=request)

        with self.assertRaises(fetch.RateFetchError) as caught:
            await self._rate(down)
        self.assertEqual(caught.exception.reason, fetch.NO_ANSWER)

    async def test_a_redirect_is_never_followed(self) -> None:
        with self.assertRaises(RateUnavailable):
            await self._rate(lambda r: httpx.Response(302, headers={"location": "https://other.example/p"}))
        self.assertEqual(len(self.calls), 1)

    async def test_an_unsafe_address_is_refused_before_any_request_is_made(self) -> None:
        for url in ("http://rates.example/p", "https://127.0.0.1/p", "https://rates.example:8443/p", "https://user:pw@rates.example/p"):
            with self.subTest(url=url), self.assertRaises(RateUnavailable):
                await self._rate(lambda r: httpx.Response(200, json={"data": {"price": 1}}), api_url=url)
        with patch.object(url_safety, "_resolve", return_value=["10.0.0.9"]), self.assertRaises(fetch.RateFetchError) as caught:
            await fetch.fetch_payload("https://rates.example/price")
        self.assertEqual(caught.exception.reason, fetch.UNSAFE_ADDRESS)
        self.assertEqual(self.calls, [])

    async def test_assets_behind_one_address_cost_one_request(self) -> None:
        settings = {
            "crypto_rate_api_url": "https://all.example/stats", "crypto_rate_api_divisor": "10",
            **rules(USDT={"mode": "api", "path": "stats.usdt"}, TON={"mode": "api", "path": "stats.ton"},
                    BTC={"mode": "api", "path": "stats.missing", "manual": "1"},
                    TRX={"mode": "api", "path": "trx", "url": "https://trx.example/p", "divisor": "1"}),
        }

        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.host == "trx.example":
                return httpx.Response(200, json={"trx": "30000"})
            return httpx.Response(200, json={"stats": {"usdt": "985000", "ton": "2400000"}})

        stored = await self._run(answer, lambda: fetch.refresh_api_rates(AsyncMock(return_value=settings), [6]))
        self.assertEqual(stored, 3)
        self.assertEqual(sorted(self.calls), ["https://all.example/stats", "https://trx.example/p"])
        self.assertEqual([_api_rate_in(6, settings, a) for a in ("USDT", "TON", "TRX")], [Decimal("98500"), Decimal("240000"), Decimal("30000")])
        self.assertIsNone(_api_rate_in(6, settings, "BTC"), "a wrong path fails alone")
        self.assertEqual((_failure_in(6, settings, "BTC"), _failure_in(6, settings, "USDT")), (fetch.NO_NUMBER, ""))

    async def test_shops_on_one_address_share_one_request_and_keep_their_own_rules(self) -> None:
        url = "https://exchange.example/v1/markets"
        settings = {
            7: rules(USDT={"mode": "api", "url": url, "path": "result.symbols.USDTTMN.stats.lastPrice"}),
            8: rules(USDT={"mode": "api", "url": url, "path": "result.symbols.USDTTMN.stats.lastPrice", "divisor": "10"}),
            9: rules(USDT={"mode": "api", "url": url, "path": "result.symbols.NOPE.stats.lastPrice"}),
        }
        body = json.dumps(_whole_market()).encode()

        async def settings_for(shop_id):
            return settings[shop_id]

        stored = await self._run(lambda r: httpx.Response(200, content=body), lambda: fetch.refresh_api_rates(settings_for, [7, 8, 9]))
        self.assertEqual((stored, self.calls), (2, [url]))
        self.assertEqual((_api_rate_in(7, settings[7], "USDT"), _api_rate_in(8, settings[8], "USDT")), (Decimal("98500"), Decimal("9850")))
        self.assertIsNone(_api_rate_in(9, settings[9], "USDT"))
        self.assertEqual((_failure_in(9, settings[9], "USDT"), _failure_in(7, settings[7], "USDT")), (fetch.NO_NUMBER, ""))

    async def test_a_failed_address_marks_every_shop_reading_it_and_success_clears_it(self) -> None:
        url = "https://exchange.example/v1/markets"
        ui = rules(USDT={"mode": "api", "url": url, "path": "p"})
        await self._run(lambda r: httpx.Response(200, content=b"x" * (fetch.MAX_RESPONSE_BYTES + 1)),
                        lambda: fetch.refresh_api_rates(AsyncMock(return_value=ui), [3, 4]))
        self.assertEqual([_failure_in(s, ui, "USDT") for s in (3, 4)], [fetch.TOO_LARGE, fetch.TOO_LARGE])
        await self._run(lambda r: httpx.Response(200, json={"p": "98000"}), lambda: fetch.refresh_api_rates(AsyncMock(return_value=ui), [3]))
        self.assertEqual([_failure_in(s, ui, "USDT") for s in (3, 4)], ["", fetch.TOO_LARGE])
        await self._run(lambda r: httpx.Response(200, json={"p": "198000"}), lambda: fetch.refresh_api_rates(AsyncMock(return_value=ui), [3]))
        self.assertEqual((_failure_in(3, ui, "USDT"), _api_rate_in(3, ui, "USDT")), (fetch.JUMPED, Decimal("98000")))

    async def test_an_admin_test_reads_and_stores_one_asset(self) -> None:
        ui = {"crypto_rate_api_url": "https://all.example/stats", **rules(TON={"mode": "api", "path": "ton"}, USDT={"mode": "manual", "manual": "1"})}
        rate = await self._run(lambda r: httpx.Response(200, json={"ton": "240000"}), lambda: fetch.check_asset_now(ui, scope=9, asset="TON"))
        self.assertEqual((rate, _api_rate_in(9, ui, "TON")), (Decimal("240000"), Decimal("240000")))
        with self.assertRaises(fetch.RateFetchError) as caught:
            await fetch.check_asset_now(ui, scope=9, asset="USDT")
        self.assertEqual(caught.exception.reason, fetch.NOT_API)
        with self.assertRaises(fetch.RateFetchError) as caught:
            await self._run(lambda r: httpx.Response(200, json={}), lambda: fetch.check_asset_now(ui, scope=9, asset="TON"))
        self.assertEqual((caught.exception.reason, _failure_in(9, ui, "TON")), (fetch.NO_NUMBER, fetch.NO_NUMBER))


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        cr.forget_rates()
        fetch.forget_failures()
        self.addCleanup(cr.forget_rates)
        self.addCleanup(fetch.forget_failures)

    async def test_only_shops_with_api_assets_are_fetched_and_one_failure_does_not_stop_the_rest(self) -> None:
        api = {"mode": "api", "path": "p"}
        settings = {
            None: {"crypto_rate_api_url": "https://a.example/p", **rules(USDT=api)},
            1: rules(USDT={"mode": "manual", "manual": "98000"}),
            2: {"crypto_rate_api_url": "https://broken.example/p", **rules(USDT=api)},
            3: {"crypto_rate_api_url": "https://c.example/p", **rules(USDT=api)},
            4: {},
            5: {"crypto_rate_mode": "api", "crypto_rate_api_url": "https://e.example/p", "crypto_rate_api_path": "p"},
        }

        async def settings_for(shop_id):
            return settings[shop_id]

        async def fake_fetch(url):
            if "broken" in url:
                raise fetch.RateFetchError(fetch.NO_ANSWER)
            return {"p": "99000" if "a.example" in url else "97000"}

        with patch.object(fetch, "fetch_payload", side_effect=fake_fetch) as fetched:
            stored = await fetch.refresh_api_rates(settings_for, [None, 1, 2, 3, 4, 5])
        self.assertEqual((stored, fetched.await_count), (3, 4))
        rates = [_api_rate_in(0 if s is None else s, settings[s], "USDT") for s in (None, 2, 3, 5)]
        self.assertEqual(rates, [Decimal("99000"), None, Decimal("97000"), Decimal("97000")])
        self.assertFalse(_rule_in(settings[1], "USDT").reads_api, "a manual shop reads no API")


class RateJobTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_job_closes_its_database_session_before_calling_any_api(self) -> None:
        from app.jobs import scheduler

        events: list[str] = []

        class FakeSession:
            async def __aenter__(self):
                events.append("open")
                return self

            async def __aexit__(self, *exc):
                events.append("closed")

        async def refresh(settings_for, scopes):
            events.append(f"refresh {scopes}")
            self.assertEqual(await settings_for(4), {"k": "4"})

        with (
            patch.object(scheduler, "SessionLocal", FakeSession),
            patch.object(fetch, "api_rate_scopes", AsyncMock(return_value=[None, 4])),
            patch("app.services.users.get_all_settings", AsyncMock(side_effect=lambda s, reseller_id: {"k": str(reseller_id)})),
            patch.object(fetch, "refresh_api_rates", side_effect=refresh),
        ):
            await scheduler.run_crypto_rate_refresh()
        self.assertEqual(events, ["open", "closed", "refresh [None, 4]"])


class ApiRateScopeTests(unittest.IsolatedAsyncioTestCase):
    """The rate job only loads the settings of scopes that may read a rate from an API."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _shop(self, session, n: int, *, active: bool = True, **saved: str) -> int:
        owner = BotUser(telegram_id=1000 + n, username=f"s{n}", full_name="Shop", role=Role.RESELLER.value,
                        referral_code=f"S{n}")
        session.add(owner)
        await session.flush()
        session.add(ResellerProfile(user_id=owner.id, is_active=active))
        for key, value in saved.items():
            session.add(ResellerSetting(reseller_user_id=owner.id, key=key, value=value))
        await session.flush()
        return owner.id

    async def test_shops_with_an_api_address_rule_or_old_api_mode_are_listed_once(self) -> None:
        async with self.Session() as session:
            by_url = await self._shop(session, 1, crypto_rate_api_url="https://a.example/p", crypto_asset_rates=rules(USDT={"mode": "api"})[cr.ASSETS_KEY])
            by_rule = await self._shop(session, 2, crypto_asset_rates=json.dumps({"TON": {"mode": "api", "url": "https://t.example"}}))
            legacy = await self._shop(session, 3, crypto_rate_mode=" API ")
            await self._shop(session, 4, crypto_rate_api_url="  ", crypto_asset_rates=rules(USDT={"mode": "manual"})[cr.ASSETS_KEY])
            await self._shop(session, 5, active=False, crypto_rate_api_url="https://a.example/p")
            await self._shop(session, 6)
            session.add(Setting(key="crypto_rate_api_url", value="https://p.example/p"))
            await session.commit()
            self.assertEqual(await fetch.api_rate_scopes(session), [None, by_url, by_rule, legacy])

    async def test_nothing_is_listed_when_no_scope_uses_the_api(self) -> None:
        async with self.Session() as session:
            await self._shop(session, 1, crypto_rate_mode="off")
            session.add(Setting(key="crypto_rate_mode", value="manual"))
            await session.commit()
            self.assertEqual(await fetch.api_rate_scopes(session), [])


class PaymentRecordTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        cr.forget_rates()
        self.addCleanup(cr.forget_rates)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _payment(self, session, *, status: str = "pending", receipt: str | None = None) -> Payment:
        self.counter = getattr(self, "counter", 0) + 1
        user = BotUser(
            telegram_id=self.counter, username=f"u{self.counter}", full_name="Buyer", role=Role.USER.value,
            referral_code=f"R{self.counter}",
        )
        session.add(user)
        await session.flush()
        order = Order(user_id=user.id, amount=985_000, status="awaiting_receipt")
        session.add(order)
        await session.flush()
        payment = Payment(order_id=order.id, user_id=user.id, amount=985_000, method="crypto", status=status, receipt_file_id=receipt)
        session.add(payment)
        await session.commit()
        return payment

    async def _reload(self, session, payment_id: int) -> Payment:
        return await session.get(Payment, payment_id, populate_existing=True)

    async def test_the_wallet_and_quote_are_saved_on_an_undecided_payment_only(self) -> None:
        quote = quote_for(_config(), scope=0, wallet_asset="USDT", toman=985_000, now=NOW)
        async with self.Session() as session:
            pending = await self._payment(session)
            await record_crypto_payment(session, pending.id, wallet=WALLET, quote=quote)
            saved = await self._reload(session, pending.id)
            self.assertEqual(
                (saved.crypto_asset, saved.crypto_network, saved.crypto_address, saved.crypto_amount_micro, saved.crypto_rate_scaled),
                ("USDT", "TRC20", "TXaddress000000001", 10_000_000, 985_000_000),
            )
            decided = await self._payment(session, status="approved")
            await record_crypto_payment(session, decided.id, wallet=WALLET, quote=quote)
            self.assertIsNone((await self._reload(session, decided.id)).crypto_address)

    async def test_without_conversion_the_wallet_is_still_saved(self) -> None:
        async with self.Session() as session:
            payment = await self._payment(session)
            await record_crypto_payment(session, payment.id, wallet={**WALLET, "asset": "ton", "network": "TON"}, quote=None)
            saved = await self._reload(session, payment.id)
        self.assertEqual((saved.crypto_asset, saved.crypto_network, saved.crypto_amount_micro), ("TON", "TON", None))
        self.assertIsNone(quote_lines(saved))
        self.assertEqual(wallet_line(saved), "TON · TON · …00000001")

    async def test_after_the_receipt_a_new_tap_does_not_move_the_amount(self) -> None:
        first = quote_for(_config(), scope=0, wallet_asset="USDT", toman=985_000, now=NOW)
        later = quote_for(_config(_rule(manual_rate=Decimal("50000"))), scope=0, wallet_asset="USDT", toman=985_000, now=NOW)
        async with self.Session() as session:
            payment = await self._payment(session)
            await record_crypto_payment(session, payment.id, wallet=WALLET, quote=first)
            await session.execute(text("UPDATE payments SET receipt_file_id = 'photo' WHERE id = :id"), {"id": payment.id})
            await session.commit()
            await record_crypto_payment(session, payment.id, wallet={**WALLET, "address": "Tother"}, quote=later)
            saved = await self._reload(session, payment.id)
        self.assertEqual((saved.crypto_amount_micro, saved.crypto_address), (10_000_000, "TXaddress000000001"))

    async def test_staff_see_the_wallet_amount_rate_and_validity_to_check_a_receipt_against(self) -> None:
        quote = quote_for(_config(minutes=15), scope=0, wallet_asset="USDT", toman=985_000, now=NOW)
        async with self.Session() as session:
            payment = await self._payment(session)
            await record_crypto_payment(session, payment.id, wallet=WALLET, quote=quote)
            payment = await self._reload(session, payment.id)
        self.assertEqual(quote_lines(payment, now=NOW), ("10.00 USDT", "98,500", "15 دقیقه دیگر"))
        self.assertEqual(quote_lines(payment, now=NOW + timedelta(minutes=16))[2], "منقضی شده")
        self.assertEqual(wallet_line(payment), "USDT · TRC20 · …00000001")
        self.assertIsNone(quote_lines(Payment(amount=1), now=NOW))

    async def test_the_pending_approval_notice_carries_the_wallet_and_expected_amount(self) -> None:
        from app.services import notifications

        quote = quote_for(_config(), scope=0, wallet_asset="USDT", toman=985_000)
        async with self.Session() as session:
            payment = await self._payment(session)
            await record_crypto_payment(session, payment.id, wallet={**WALLET, "network": "<b>TRC20</b>"}, quote=quote)
            payment = await self._reload(session, payment.id)
            dispatch = AsyncMock(return_value=1)
            with patch.object(notifications, "_dispatch_dual_notify", dispatch):
                await notifications.notify_pending_approval(AsyncMock(), session, payment, 11)
        body = dispatch.await_args.args[3]
        self.assertIn("مبلغ مورد انتظار", body)
        self.assertIn("10.00 USDT", body)
        self.assertIn("&lt;b&gt;TRC20", body)
        self.assertNotIn("<b>TRC20", body)


class CryptoPayHandlerTests(unittest.IsolatedAsyncioTestCase):
    """The order-payment handler: shows the converted amount, locks it, and never claims the order without a rate."""

    def setUp(self) -> None:
        cr.forget_rates()
        self.addCleanup(cr.forget_rates)

    async def _tap(self, ui: dict, data: str = "pay:crypto:5"):
        from app.bot.handlers import shop

        order = SimpleNamespace(id=5, amount=985_000, user_id=3)
        callback = SimpleNamespace(data=data, answer=AsyncMock(), message=SimpleNamespace(), bot=AsyncMock())
        session = SimpleNamespace(get=AsyncMock(return_value=order))
        user = SimpleNamespace(id=3, telegram_id=33)
        pay = SimpleNamespace(id=9)
        start = AsyncMock(return_value=pay)
        record = AsyncMock()
        shown = AsyncMock()
        with (
            patch.object(shop, "get_all_settings", AsyncMock(return_value=ui)),
            patch.object(shop, "is_customer_order_in_current_shop", return_value=True),
            patch.object(shop, "start_method_payment", start),
            patch.object(shop, "record_crypto_payment", record),
            patch.object(shop, "_await_order_receipt", shown),
        ):
            await shop.pay_crypto_cb(callback, session, user, state=None)
        return callback, start, record, shown

    def _ui(self, **extra) -> dict:
        wallets = json.dumps([
            {"id": "w1", "asset": "USDT", "network": "TRC20", "address": "TXaddr", "enabled": True},
            {"id": "w2", "asset": "TON", "network": "TON", "address": "UQaddr", "enabled": True},
        ])
        return {"pay_crypto_enabled": "1", "payment_crypto_wallets": wallets, "crypto_pay_text": DEFAULT_SETTINGS["crypto_pay_text"], "shop_title": "Shop", **extra}

    async def test_each_wallet_shows_its_own_assets_amount_and_locks_it(self) -> None:
        ui = self._ui(**rules(USDT={"mode": "manual", "manual": "98500"}, TON={"mode": "manual", "manual": "240000"}))
        for dest, expected in (("w1", "10.00 USDT"), ("w2", "4.105 TON")):
            with self.subTest(dest=dest):
                callback, start, record, shown = await self._tap(ui, f"pay:crypto:5:{dest}")
                start.assert_awaited_once()
                self.assertEqual(record.await_args.args[1], 9)
                self.assertEqual(record.await_args.kwargs["wallet"]["id"], dest)
                body = shown.await_args.kwargs["body"]
                self.assertIn(expected, body)
                self.assertIn("معتبر", body)

    async def test_without_a_rate_the_order_is_not_claimed_and_the_customer_is_told(self) -> None:
        ui = self._ui(crypto_rate_api_url="https://a.example/p", **rules(TON={"mode": "api", "path": "p"}))
        callback, start, record, shown = await self._tap(ui, "pay:crypto:5:w2")
        start.assert_not_awaited()
        record.assert_not_awaited()
        shown.assert_not_awaited()
        self.assertIn("نرخ", callback.answer.await_args.args[0])

    async def test_with_conversion_off_the_toman_price_is_shown_and_the_wallet_recorded(self) -> None:
        callback, start, record, shown = await self._tap(self._ui(), "pay:crypto:5:w1")
        start.assert_awaited_once()
        self.assertIsNone(record.await_args.kwargs["quote"])
        self.assertNotIn("USDT (معادل", shown.await_args.kwargs["body"])


class MigrationTests(unittest.TestCase):
    def _run(self, filename: str, columns_check) -> None:
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location(filename, ROOT / "alembic/versions" / filename)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        names = {name for name, _ in migration.COLUMNS}
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE payments (id INTEGER PRIMARY KEY, amount INTEGER)"))
            conn.execute(text("INSERT INTO payments VALUES (1, 985000)"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                self.assertTrue(names <= {c["name"] for c in sa.inspect(conn).get_columns("payments")})
                columns_check(conn)
                migration.downgrade()
                migration.downgrade()
                self.assertEqual(conn.execute(text("SELECT amount FROM payments")).scalar(), 985000)
                self.assertFalse(names & {c["name"] for c in sa.inspect(conn).get_columns("payments")})
        engine.dispose()

    def test_quote_columns_upgrade_twice_and_downgrade_keep_payments(self) -> None:
        self._run("0076_payment_crypto_quote.py", lambda conn: self.assertIsNone(conn.execute(text("SELECT crypto_amount_micro FROM payments")).scalar()))

    def test_wallet_columns_upgrade_twice_and_downgrade_keep_payments(self) -> None:
        self._run("0158_payment_crypto_wallet.py", lambda conn: self.assertIsNone(conn.execute(text("SELECT crypto_address FROM payments")).scalar()))


if __name__ == "__main__":
    unittest.main()
