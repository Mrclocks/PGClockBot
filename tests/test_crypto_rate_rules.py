"""Per-asset crypto rate rules edited from the web panel and the bots: strict values, one shop at a time."""

from __future__ import annotations

import json
import re
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import crypto_rate_editor as editor
from app.bot.handlers import payment_destinations_editor as destinations
from app.db.models import Base, BotUser
from app.services import bot_feedback_texts as feedback
from app.services import crypto_rate_fetch as fetch
from app.services import crypto_rate_rules as rules
from app.services import crypto_rates as cr
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, clear_settings_cache, get_all_settings, set_setting
from app.services.wallet_topup import TopupError, start_topup
from tests.dispatcher_support import create_isolated_dispatcher
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 61, 62
WALLETS = json.dumps([
    {"id": "w1", "asset": "USDT", "network": "TRC20", "address": "TXaddress000000001"},
    {"id": "w2", "asset": "usdt", "network": "BEP20", "address": "0xaddress000000002"},
    {"id": "w3", "asset": "TON", "network": "TON", "address": "UQaddress000000003", "enabled": False},
    {"id": "w4", "asset": "Tether Gold", "network": "ERC20", "address": "0xaddress000000004"},
])


def ui(**extra: str) -> dict[str, str]:
    return {"payment_crypto_wallets": WALLETS, **extra}


def source_in(settings: dict, asset: str) -> str:
    """Where the asset's API rate is read from under these settings."""
    return cr.config_from_settings(settings).assets[asset].rate_source


class FieldTests(unittest.TestCase):
    def test_valid_values_are_stored_in_the_form_the_reader_uses(self) -> None:
        cases = {
            ("manual", "۹۸٬۵۰۰"): "98500", ("manual", "0.0021"): "0.0021", ("path", "stats.usdt-rls.latest"): "stats.usdt-rls.latest",
            ("url", "https://api.example.com/v1?x=1"): "https://api.example.com/v1?x=1", ("divisor", "10"): "10",
            ("margin", "1.5"): "1.5", ("margin", "0"): "0", ("decimals", "۶"): "6", ("decimals", "0"): "0",
        }
        for (field, raw), stored in cases.items():
            with self.subTest(field=field, raw=raw):
                self.assertEqual(rules.normalize_rule_field(field, raw), stored)
        for field in ("manual", "url", "divisor", "margin", "decimals"):
            self.assertEqual(rules.normalize_rule_field(field, "-"), "", field)

    def test_hostile_values_are_refused_with_a_persian_message(self) -> None:
        cases = {
            "manual": ("nan", "-5", "0", "1e5", "1.2.3", "9999999999999", "<b>1</b>"),
            "path": ("a/b", "a..b", ".a", "a." + ".".join(["x"] * 9), "<script>", "-"),
            "url": ("http://api.example.com", "https://127.0.0.1/x", "https://10.0.0.2/x", "javascript:alert(1)"),
            "divisor": ("0", "-1", "abc", "2000000"),
            "margin": ("21", "-1", "nan", "abc"),
            "decimals": ("7", "-1", "2.5", "auto"),
        }
        for field, values in cases.items():
            for raw in values:
                with self.subTest(field=field, raw=raw), self.assertRaises(ValueError) as caught:
                    rules.normalize_rule_field(field, raw)
                self.assertRegex(str(caught.exception), "[؀-ۿ]")
        with self.assertRaises(ValueError):
            rules.normalize_rule_field("mode", "api")

    def test_a_web_form_cannot_store_a_value_the_readers_refuse(self) -> None:
        sent = json.dumps({
            "usdt": {"mode": "API", "path": "a.b", "manual": "abc", "url": "http://x.example", "margin": "50", "extra": "x"},
            "TON": {"mode": "sell", "decimals": "3"},
            "<b>": {"mode": "manual"},
            "BTC": "not a rule",
        })
        stored = json.loads(rules.normalize_rules_json(sent))
        self.assertEqual(stored, {"USDT": {"mode": "api", "path": "a.b"}, "TON": {"mode": "off", "decimals": "3"}})
        for raw in ("", "{", "[]", "null"):
            self.assertEqual(rules.normalize_rules_json(raw), "{}")
        payload = {cr.ASSETS_KEY: sent, "other": "kept"}
        rules.normalize_rules_form(payload)
        self.assertEqual(json.loads(payload[cr.ASSETS_KEY])["USDT"]["mode"], "api")
        untouched = {"other": "kept"}
        rules.normalize_rules_form(untouched)
        self.assertEqual(untouched, {"other": "kept"})


class StatusTests(unittest.TestCase):
    def setUp(self) -> None:
        cr.forget_rates()
        self.addCleanup(cr.forget_rates)

    def test_one_row_per_valid_wallet_asset_in_wallet_order(self) -> None:
        statuses = rules.asset_statuses(ui(), scope=None)
        self.assertEqual([s.asset for s in statuses], ["USDT", "TON"])
        self.assertTrue(all(s.rule.mode == "off" and not s.problem for s in statuses))

    def test_each_asset_says_where_its_rate_comes_from_and_what_is_missing(self) -> None:
        settings = ui(crypto_rate_api_url="https://a.example/p", **{cr.ASSETS_KEY: json.dumps({
            "USDT": {"mode": "manual", "manual": "98500"},
            "TON": {"mode": "api", "path": "ton"},
        })})
        usdt, ton = rules.asset_statuses(settings, scope=SHOP_A, now=1000.0)
        self.assertEqual((usdt.rate, usdt.source, usdt.sample_text), (Decimal("98500"), "manual", "1,000,000 تومان = 10.16 USDT"))
        self.assertEqual((ton.rate, ton.sample_amount), (None, ""))
        self.assertIn("هنوز نرخی از API", ton.problem)
        cr.store_api_rate(SHOP_A, "TON", Decimal("240000"), source=source_in(settings, "TON"), now=900.0)
        ton = rules.asset_statuses(settings, scope=SHOP_A, now=1000.0)[1]
        self.assertEqual((ton.rate, ton.source, ton.problem, rules.rate_source_text(ton)), (Decimal("240000"), "api", "", "از API، 1 دقیقه پیش"))
        self.assertIsNotNone(rules.asset_statuses(settings, scope=SHOP_B, now=1000.0)[1].problem, "another shop's rate is not used")
        manual_missing = rules.asset_statuses(ui(**{cr.ASSETS_KEY: json.dumps({"USDT": {"mode": "manual"}})}), scope=None)[0]
        self.assertIn("نرخ دستی وارد نشده", manual_missing.problem)


class RuleStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9061, referral_code="ra", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9062, referral_code="rb", role="reseller"),
            ])
            await session.commit()
            for shop in (SHOP_A, SHOP_B):
                await set_setting(session, "payment_crypto_wallets", WALLETS, reseller_id=shop)
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _rules(self, session, shop: int | None) -> dict[str, cr.AssetRule]:
        clear_settings_cache()
        return cr.stored_rules(await get_all_settings(session, reseller_id=shop))

    async def test_a_shop_changes_only_its_own_rules(self) -> None:
        async with self.sessions() as session:
            await rules.set_mode(session, SHOP_A, "USDT", "manual")
            await rules.set_field(session, SHOP_A, "USDT", "manual", "98,500")
            await rules.set_mode(session, SHOP_A, "TON", "api")
            await rules.set_field(session, SHOP_A, "TON", "path", "stats.ton")
            mine, theirs = await self._rules(session, SHOP_A), await self._rules(session, SHOP_B)
        self.assertEqual(mine, {"USDT": cr.AssetRule(mode="manual", manual="98500"), "TON": cr.AssetRule(mode="api", path="stats.ton")})
        self.assertEqual(theirs, {})

    async def test_an_asset_outside_the_shops_wallets_or_a_bad_value_is_refused(self) -> None:
        async with self.sessions() as session:
            await set_setting(session, "payment_crypto_wallets", "[]", reseller_id=SHOP_B)
            calls = {
                "asset not in this shop's wallets": lambda: rules.set_mode(session, SHOP_B, "USDT", "manual"),
                "asset in no wallet": lambda: rules.set_mode(session, SHOP_A, "BTC", "manual"),
                "unknown mode": lambda: rules.set_mode(session, SHOP_A, "USDT", "sell"),
                "bad value": lambda: rules.set_field(session, SHOP_A, "USDT", "manual", "abc"),
                "unknown field": lambda: rules.update_rule(session, SHOP_A, "USDT", network="TON"),
            }
            for label, call in calls.items():
                with self.subTest(label), self.assertRaises(ValueError):
                    await call()
            self.assertEqual(await self._rules(session, SHOP_A), {})

    async def test_the_first_save_keeps_the_old_single_asset_setup(self) -> None:
        async with self.sessions() as session:
            await set_setting(session, "crypto_rate_mode", "manual", reseller_id=SHOP_A)
            await set_setting(session, "crypto_rate_manual", "98500", reseller_id=SHOP_A)
            await rules.set_mode(session, SHOP_A, "TON", "manual")
            saved = await self._rules(session, SHOP_A)
        self.assertEqual(saved["USDT"], cr.AssetRule(mode="manual", manual="98500", decimals="2"))
        self.assertEqual(saved["TON"].mode, "manual")


class TopupConversionTests(unittest.IsolatedAsyncioTestCase):
    """Top-ups outside the bot (Mini App, web) show the same converted amount as the bot."""

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add(BotUser(id=1, telegram_id=101, referral_code="buyer", role="user", wallet_balance=0))
            await session.commit()
        cr.forget_rates()
        self.addCleanup(cr.forget_rates)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    def _ui(self, **assets: dict) -> dict[str, str]:
        return {"pay_crypto_enabled": "1", **ui(), cr.ASSETS_KEY: json.dumps(assets)}

    async def _start(self, settings: dict, *, shop_id: int | None = None, dest: str = "w1"):
        async with self.sessions() as session:
            return await start_topup(session, user_id=1, shop_id=shop_id, amount=985_000, method="crypto", dest_id=dest, ui=settings)

    async def test_the_amount_is_converted_and_locked_on_the_payment(self) -> None:
        start = await self._start(self._ui(USDT={"mode": "manual", "manual": "98500"}))
        payload = start.payload()
        self.assertEqual((payload["crypto_amount"], payload["crypto_asset"], payload["crypto_network"]), ("10.00", "USDT", "TRC20"))
        self.assertIn("crypto_quote_expires_at", payload)
        from app.db.models import Payment

        async with self.sessions() as session:
            payment = await session.get(Payment, start.payment_id)
        self.assertEqual((payment.crypto_amount_micro, payment.crypto_address, payment.amount), (10_000_000, "TXaddress000000001", 985_000))

    async def test_without_conversion_no_amount_is_promised(self) -> None:
        payload = (await self._start(self._ui())).payload()
        self.assertNotIn("crypto_amount", payload)
        self.assertEqual(payload["crypto_address"], "TXaddress000000001")

    async def test_without_a_rate_nothing_is_created(self) -> None:
        from sqlalchemy import func, select

        from app.db.models import Payment

        settings = {**self._ui(USDT={"mode": "api", "path": "p"}), "crypto_rate_api_url": "https://a.example/p"}
        with self.assertRaises(TopupError) as caught:
            await self._start(settings)
        self.assertIn("نرخ", str(caught.exception))
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(Payment)), 0)

    async def test_a_shops_top_up_uses_that_shops_api_rate(self) -> None:
        from app.db.models import ResellerProfile

        async with self.sessions() as session:
            session.add(BotUser(id=SHOP_A, telegram_id=9061, referral_code="ra", role="reseller"))
            await session.flush()
            session.add(ResellerProfile(user_id=SHOP_A, is_active=True))
            await session.commit()
        settings = {**self._ui(USDT={"mode": "api", "path": "p"}), "crypto_rate_api_url": "https://a.example/p"}
        cr.store_api_rate(0, "USDT", Decimal("50000"), source=source_in(settings, "USDT"))
        cr.store_api_rate(SHOP_A, "USDT", Decimal("98500"), source=source_in(settings, "USDT"))
        self.assertEqual((await self._start(settings, shop_id=SHOP_A)).crypto_amount, "10.00")


class WebFormTests(unittest.TestCase):
    """The settings form lists each wallet asset with its own mode and values, safely escaped."""

    def _render(self, values: dict) -> str:
        from app.api.app import templates

        values = {**DEFAULT_SETTINGS, "pay_crypto_enabled": "1", **values}
        return templates.get_template("_domain_settings_form.html").render(
            settings_form_action="/x", tab_groups=["رمزارز"], groups={"رمزارز": SETTING_GROUPS["رمزارز"]}, values=values,
            app_version="t", csrf_token="t",
        )

    def test_each_wallet_asset_gets_a_row_with_its_saved_rule(self) -> None:
        stored = json.dumps({"USDT": {"mode": "manual", "manual": "98500"}, "TON": {"mode": "api", "path": "ton"}})
        html = self._render(ui(**{cr.ASSETS_KEY: stored}))
        self.assertEqual(re.findall(r'data-crypto-rate-row data-asset="([A-Z0-9]+)"', html), ["USDT", "TON"])
        self.assertIn('name="s_crypto_asset_rates"', html)
        self.assertIn('id="cr-usdt-mode"', html)
        self.assertRegex(html, r'<option value="manual" selected>')
        self.assertIn('value="98500"', html)
        self.assertIn("بدون نرخ", html, "the API asset without a rate is flagged")
        self.assertIn("۱۰٫۱۶ USDT", html)
        for removed in ("s_crypto_rate_mode", "s_crypto_rate_asset", "s_crypto_rate_manual", "s_crypto_rate_api_path"):
            self.assertNotIn(removed, html)

    def test_wallets_of_one_asset_share_one_row_that_names_them(self) -> None:
        same_network = json.dumps([
            {"id": "w1", "asset": "USDT", "network": "TRC20", "address": "TXaddress000000001"},
            {"id": "w2", "asset": "USDT", "network": "TRC20", "address": "TXaddress000000002"},
        ])
        html = self._render({"payment_crypto_wallets": same_network})
        self.assertEqual(re.findall(r'data-crypto-rate-row data-asset="([A-Z0-9]+)"', html), ["USDT"])
        self.assertIn("۲ ولت · TRC20", html)
        usdt = rules.asset_statuses(ui(), scope=None)[0]
        self.assertEqual((usdt.networks, usdt.wallets_text), (("TRC20", "BEP20"), "۲ ولت · TRC20، BEP20"))
        self.assertEqual(rules.asset_statuses(ui(), scope=None)[1].wallets_text, "", "TON on TON says nothing new")

    def test_values_once_shared_by_all_assets_show_in_each_asset_row(self) -> None:
        earlier = {"crypto_rate_api_url": "https://all.example/stats", "crypto_rate_margin_percent": "1.5"}
        html = self._render(ui(**earlier, **{cr.ASSETS_KEY: json.dumps({"USDT": {"mode": "api", "path": "p"}})}))
        for key in ("s_crypto_rate_api_url", "s_crypto_rate_api_divisor", "s_crypto_rate_margin_percent"):
            self.assertNotIn(key, html)
        self.assertIn('data-field="url" value="https://all.example/stats"', html)
        self.assertIn('data-field="margin" value="1.5"', html)
        saved = json.loads(re.search(r'name="s_crypto_asset_rates" value="([^"]*)"', html).group(1).replace("&#34;", '"'))
        self.assertEqual(saved["USDT"]["url"], "https://all.example/stats", "the next save keeps it in the asset's rule")

    def test_an_api_asset_shows_why_its_rate_was_not_read(self) -> None:
        stored = json.dumps({"USDT": {"mode": "api", "path": "p", "url": "https://x.example/p"},
                             "TON": {"mode": "api", "path": "p", "url": "https://x.example/p", "manual": "240000"}})
        self.addCleanup(fetch.forget_failures)
        config = cr.config_from_settings(ui(**{cr.ASSETS_KEY: stored}))
        fetch._note_failure(0, config.assets["USDT"], fetch.TOO_LARGE)
        fetch._note_failure(0, config.assets["TON"], fetch.NO_NUMBER)
        html = self._render(ui(**{cr.ASSETS_KEY: stored}))
        self.assertIn(f"{fetch.TOO_LARGE} نرخ پشتیبان هم نیست", html, "no rate at all: the reason is the problem")
        self.assertIn(f"خطای API: {fetch.NO_NUMBER}", html, "a backup rate is used: the reason is still shown")
        fixed = stored.replace('"path": "p", "url": "https://x.example/p", "manual"', '"path": "q", "url": "https://x.example/p", "manual"')
        self.assertNotIn("خطای API", self._render(ui(**{cr.ASSETS_KEY: fixed})), "a reason of the old path is not shown")
        fetch.forget_failures()
        self.assertNotIn("خطای API", self._render(ui(**{cr.ASSETS_KEY: stored})))

    def test_a_rate_of_an_old_setup_is_not_shown_as_the_current_rate(self) -> None:
        self.addCleanup(cr.forget_rates)
        before = ui(**{cr.ASSETS_KEY: json.dumps({"TON": {"mode": "api", "path": "p", "url": "https://x.example/p", "manual": "260000"}})})
        cr.store_api_rate(0, "TON", Decimal("2222220"), source=source_in(before, "TON"))
        cleared = ui(**{cr.ASSETS_KEY: json.dumps({"TON": {"mode": "api", "manual": "260000"}})})
        ton = rules.asset_statuses(cleared, scope=None)[1]
        self.assertEqual((ton.rate, ton.source), (Decimal("260000"), "manual"))
        self.assertNotIn("از API،", self._render(cleared), "no «از API، … پیش» for a rate of the old setup")
        self.assertIn("از API،", self._render(before), "the same rate is shown while the setup is unchanged")
        self.assertIn("۲۶۰٬۰۰۰", self._render(cleared))

    def test_stored_text_is_escaped(self) -> None:
        stored = json.dumps({"USDT": {"mode": "api", "path": '"><script>alert(1)</script>'}})
        html = self._render(ui(**{cr.ASSETS_KEY: stored}))
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_without_wallets_the_list_says_how_to_start(self) -> None:
        html = self._render({"payment_crypto_wallets": "[]"})
        self.assertNotIn("data-crypto-rate-row", html)
        self.assertIn("هنوز آدرس ولتی ثبت نشده", html)


class EditorTests(unittest.IsolatedAsyncioTestCase):
    def callback(self, data: str) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())

    def _statuses(self, **assets: dict) -> list[rules.AssetStatus]:
        return rules.asset_statuses(ui(**{cr.ASSETS_KEY: json.dumps(assets)}), scope=None)

    async def test_shop_without_settings_permission_is_refused(self) -> None:
        callback = self.callback("cre:r:m:USDT:m")
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=None)),
            patch.object(rules, "set_mode", AsyncMock()) as changed,
        ):
            await editor.shop_rates(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        changed.assert_not_awaited()
        callback.answer.assert_awaited_once_with(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)

    async def test_shop_actions_use_the_authenticated_shop(self) -> None:
        callback = self.callback("cre:r:m:usdt:p")
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=SHOP_A)),
            patch.object(rules, "set_mode", AsyncMock()) as changed,
            patch.object(editor, "get_all_settings", AsyncMock(return_value=ui())) as loaded,
            patch.object(editor, "safe_edit_text", AsyncMock()),
        ):
            await editor.shop_rates(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        self.assertEqual(changed.await_args.args[1:], (SHOP_A, "USDT", "api"))
        self.assertEqual(loaded.await_args.kwargs["reseller_id"], SHOP_A)

    async def test_unknown_views_and_refused_changes_answer_with_an_alert(self) -> None:
        for data in ("cre:a:zz:USDT", "cre:a"):
            callback = self.callback(data)
            with self.subTest(data=data):
                await editor.owner_rates(callback, MagicMock(), AsyncMock())
                callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)
        callback = self.callback("cre:a:m:BTC:m")
        with patch.object(rules, "set_mode", AsyncMock(side_effect=ValueError(rules.NO_ASSET))):
            await editor.owner_rates(callback, MagicMock(), AsyncMock())
        callback.answer.assert_awaited_once_with(rules.NO_ASSET, show_alert=True)

    async def test_a_typed_value_is_saved_for_the_asset_being_edited(self) -> None:
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={editor._STATE_KEY: {"asset": "TON", "field": "manual"}})
        message = MagicMock(text="۲۴۰٬۰۰۰", answer=AsyncMock(), delete=AsyncMock())
        with (
            patch.object(rules, "set_field", AsyncMock()) as saved,
            patch.object(editor, "get_all_settings", AsyncMock(return_value=ui())),
            patch.object(editor, "finish_text_step", AsyncMock()) as finished,
        ):
            await editor.handle_message(message, MagicMock(), state, editor.Actor("r", SHOP_A))
        self.assertEqual(saved.await_args.args[1:], (SHOP_A, "TON", "manual", "۲۴۰٬۰۰۰"))
        self.assertIn(feedback.SAVED_WITH_ICON, finished.await_args.kwargs["text"])

    async def test_a_bad_value_keeps_the_prompt(self) -> None:
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={editor._STATE_KEY: {"asset": "USDT", "field": "manual"}})
        message = MagicMock(text="abc", answer=AsyncMock())
        with patch.object(rules, "set_field", AsyncMock(side_effect=ValueError("نرخ دستی نامعتبر"))):
            await editor.handle_message(message, MagicMock(), state, editor.Actor("a", None))
        message.answer.assert_awaited_once()
        state.set_state.assert_not_awaited()

    async def test_a_failed_api_test_tells_the_admin_what_to_check(self) -> None:
        callback = self.callback("cre:a:t:USDT")
        with (
            patch.object(editor, "get_all_settings", AsyncMock(return_value=ui())),
            patch.object(editor, "check_asset_now", AsyncMock(side_effect=cr.RateUnavailable(cr.UNAVAILABLE_TEXT))),
        ):
            await editor.owner_rates(callback, MagicMock(), AsyncMock())
        callback.answer.assert_awaited_once_with(editor.TEST_FAILED, show_alert=True)

    async def test_a_failed_api_test_names_the_reason_within_the_alert_limit(self) -> None:
        for reason in (fetch.TOO_LARGE, fetch.OUT_OF_RANGE, fetch.NOT_API, fetch.BAD_STATUS.format(status="۵۰۳")):
            callback = self.callback("cre:a:t:USDT")
            with (
                self.subTest(reason=reason),
                patch.object(editor, "get_all_settings", AsyncMock(return_value=ui())),
                patch.object(editor, "check_asset_now", AsyncMock(side_effect=fetch.RateFetchError(reason))),
            ):
                await editor.owner_rates(callback, MagicMock(), AsyncMock())
                alert = callback.answer.await_args.args[0]
                self.assertIn(reason, alert)
                self.assertLessEqual(len(alert), 200, "Telegram cuts alerts at 200 characters")

    def test_views_show_only_the_fields_the_mode_uses_and_fit_callback_limits(self) -> None:
        actor = editor.Actor("r", SHOP_A)
        manual, api = self._statuses(USDT={"mode": "manual", "manual": "98500"}, TON={"mode": "api", "path": "p"})
        for status, present, absent in ((manual, "نرخ دستی", "مسیر عدد"), (api, "مسیر عدد", "zz-none")):
            text, markup = editor.item_view(actor, status)
            labels = " ".join(button.text for row in markup.inline_keyboard for button in row)
            self.assertIn(present, labels)
            self.assertNotIn(absent, labels)
            for row in markup.inline_keyboard:
                for button in row:
                    self.assertLessEqual(len(button.callback_data.encode()), 64)
        self.assertIn("خواندن نرخ از API", " ".join(b.text for r in editor.item_view(actor, api)[1].inline_keyboard for b in r))
        text, markup = editor.list_view(actor, [manual, api])
        self.assertEqual([row[0].callback_data for row in markup.inline_keyboard[:2]], ["cre:r:i:USDT", "cre:r:i:TON"])
        self.assertIn("⚠️", markup.inline_keyboard[1][0].text)

    def test_the_rate_editor_is_reachable_from_the_crypto_settings_and_the_wallet_list(self) -> None:
        for sub in ("crypto", "crypto_rate"):
            rows = destinations.destination_list_rows("pay", sub, for_reseller=True)
            self.assertIn("cre:r:l", [row[0].callback_data for row in rows])
        _text, markup = destinations.list_view(destinations.Actor("a", None), "w", [{"id": "w1", "asset": "USDT", "network": "TRC20", "address": "TXabc12345"}])
        self.assertIn("cre:a:l", [row[0].callback_data for row in markup.inline_keyboard])

    def test_owner_editor_is_behind_the_owner_gate_and_blocked_on_shop_bots(self) -> None:
        create_isolated_dispatcher(self)
        names = {type(m).__name__ for m in editor.owner_router.callback_query.middleware}
        self.assertIn("_RequireBotOwnerPrincipal", names)
        self.assertIn("_BlockPlatformAdminOnResellerBot", names)
        self.assertIn("_RequireBotOwnerPrincipal", {type(m).__name__ for m in editor.owner_router.message.middleware})


if __name__ == "__main__":
    unittest.main()
