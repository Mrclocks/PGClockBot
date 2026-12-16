"""API payment gateways edited from the owner and shop bots.

A new gateway starts from its provider and asks only that provider's fields; it is saved as soon
as its key arrives, switched off, and switched on after its last question. The older single
gateway is kept (id ``default``) once it has a credential, so an open checkout of it still
verifies, and is left out while it is only defaults. Credentials are never shown and the message
that carried one is deleted; each shop changes only its own list.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import payment_destinations_editor, psp_gateway_editor as editor
from app.db.models import Base, BotUser
from app.services import bot_feedback_texts as feedback
from app.services import psp_gateway_edits as edits
from app.services.psp_gateways import LEGACY_GATEWAY_ID, MAX_PSP_GATEWAYS, PspGateway, find_psp_gateway
from app.services.users import clear_settings_cache, get_all_settings, get_setting, set_setting
from tests.dispatcher_support import create_isolated_dispatcher
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 61, 62


class FakeState:
    """The FSM calls the editor makes, kept in memory."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data: dict[str, Any] = dict(data or {})
        self.state: Any = None

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def update_data(self, data: dict[str, Any] | None = None, **kwargs: Any) -> None:
        self.data.update(data or {}, **kwargs)

    async def set_state(self, state: Any) -> None:
        self.state = state

    async def clear(self) -> None:
        self.data, self.state = {}, None


class CleanValueTests(unittest.TestCase):
    def test_hostile_values_are_refused(self) -> None:
        cases = [
            (edits.clean_name, ("", "   ")),
            (edits.clean_provider, ("paypal", "<b>", "")),
            (edits.clean_pay_url, ("http://pay.example.com", "javascript:alert(1)", "https://a b", "", "-")),
            (lambda raw: edits.clean_key("zarinpal", raw), ("", "has space", "x" * 300)),
            (lambda raw: edits.clean_key("blupal", raw), ("blu_test_123", "live_123")),
            (lambda raw: edits.clean_webhook_secret("tonpays", raw), ("has space", "")),
            (lambda raw: edits.clean_webhook_secret("variza", raw), ("-",)),
        ]
        for cleaner, values in cases:
            for raw in values:
                with self.subTest(raw=raw), self.assertRaises(ValueError):
                    cleaner(raw)

    def test_accepted_values(self) -> None:
        self.assertEqual(edits.clean_provider(" SunPay "), "sunpay")
        self.assertEqual(edits.clean_key("blupal", "blu_live_abc"), "blu_live_abc")
        self.assertEqual(edits.clean_webhook_secret("tonpays", "-"), "")

    def test_each_provider_is_asked_only_its_own_fields(self) -> None:
        self.assertEqual(edits.setup_fields("zarinpal"), ("sandbox",))
        self.assertEqual(edits.setup_fields("sunpay"), ("pay_url", "request_method"))
        self.assertEqual(edits.setup_fields("variza"), ("webhook_secret",))
        self.assertEqual(edits.setup_fields("cubepay"), ())
        self.assertFalse(edits.needs_key("mock"))
        self.assertEqual(edits.key_label("zarinpal"), "مرچنت (Merchant ID)")
        self.assertEqual(edits.key_label("sunpay"), "کلید API")


class DatabaseCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9061, referral_code="ga", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9062, referral_code="gb", role="reseller"),
            ])
            await session.commit()
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()


class GatewayListTests(DatabaseCase):
    async def test_unconfigured_default_settings_are_not_a_gateway(self) -> None:
        async with self.sessions() as session:
            self.assertEqual(await edits.list_gateways(session, SHOP_A), [])
            gateways, gid = await edits.add_gateway(session, SHOP_A, provider="sunpay", key="K1", enabled=True)
        self.assertEqual([g.id for g in gateways], [gid])

    async def test_a_configured_older_gateway_is_kept_with_its_id_and_credential(self) -> None:
        async with self.sessions() as session:
            await set_setting(session, "psp_provider", "sunpay", reseller_id=SHOP_A)
            await set_setting(session, "psp_merchant_id", "OLD-KEY", reseller_id=SHOP_A)
            gateways, new_id = await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="NEW-KEY", enabled=True)
            self.assertEqual([g.id for g in gateways], [LEGACY_GATEWAY_ID, new_id])
            ui = await get_all_settings(session, reseller_id=SHOP_A)
        legacy = find_psp_gateway(ui, LEGACY_GATEWAY_ID)
        self.assertEqual((legacy.provider, legacy.merchant_id), ("sunpay", "OLD-KEY"))
        self.assertEqual(find_psp_gateway(ui, new_id).merchant_id, "NEW-KEY")

    async def test_new_gateways_are_named_after_their_provider(self) -> None:
        async with self.sessions() as session:
            await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="K1", enabled=True)
            gateways, _gid = await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="K2", enabled=True)
        self.assertEqual([g.name for g in gateways], ["زرین‌پال", "زرین‌پال ۲"])

    async def test_fields_follow_the_provider_and_switches_take_explicit_values(self) -> None:
        async with self.sessions() as session:
            _, gid = await edits.add_gateway(session, SHOP_A, provider="sunpay", key="K1", enabled=True)
            gateways = await edits.set_text_field(session, SHOP_A, gid, "pay_url", "https://pay.example.com")
            self.assertEqual(edits.find_gateway(gateways, gid).pay_url, "https://pay.example.com")
            for _ in range(2):
                gateways = await edits.set_request_method(session, SHOP_A, gid, "POST")
                gateways = await edits.set_flag(session, SHOP_A, gid, "enabled", on=False)
            gateway = edits.find_gateway(gateways, gid)
            self.assertEqual((gateway.request_method, gateway.enabled), ("POST", False))
            with self.assertRaisesRegex(ValueError, edits.NOT_USED):
                await edits.set_flag(session, SHOP_A, gid, "sandbox", on=True)
            with self.assertRaisesRegex(ValueError, edits.NOT_USED):
                await edits.set_text_field(session, SHOP_A, gid, "webhook_secret", "HOOK")
            _, zid = await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="K2", enabled=True)
            with self.assertRaisesRegex(ValueError, edits.NOT_USED):
                await edits.set_text_field(session, SHOP_A, zid, "pay_url", "https://pay.example.com")

    async def test_move_and_delete_on_the_shops_own_list(self) -> None:
        async with self.sessions() as session:
            _, first = await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="K1", enabled=True)
            _, second = await edits.add_gateway(session, SHOP_A, provider="sunpay", key="K2", enabled=True)
            gateways = await edits.move_gateway(session, SHOP_A, second, up=True)
            self.assertEqual([g.id for g in gateways], [second, first])
            gateways = await edits.delete_gateway(session, SHOP_A, second)
            self.assertEqual([g.id for g in gateways], [first])
            self.assertEqual(await edits.list_gateways(session, SHOP_B), [])

    async def test_another_shop_cannot_touch_a_gateway_by_id(self) -> None:
        async with self.sessions() as session:
            _, gid = await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="K1", enabled=True)
            await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="K2", enabled=True)
            with self.assertRaises(ValueError):
                await edits.delete_gateway(session, SHOP_B, gid)
            with self.assertRaises(ValueError):
                await edits.set_text_field(session, SHOP_B, gid, "key", "STOLEN")
            gateways = await edits.list_gateways(session, SHOP_A)
        self.assertEqual(edits.find_gateway(gateways, gid).merchant_id, "K1")

    async def test_the_last_gateway_stays_and_a_full_list_is_refused(self) -> None:
        async with self.sessions() as session:
            _, gid = await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="K0", enabled=True)
            with self.assertRaisesRegex(ValueError, edits.LAST_GATEWAY):
                await edits.delete_gateway(session, SHOP_A, gid)
            for i in range(1, MAX_PSP_GATEWAYS):
                await edits.add_gateway(session, SHOP_A, provider="zarinpal", key=f"K{i}", enabled=True)
            with self.assertRaisesRegex(ValueError, edits.FULL_LIST):
                await edits.add_gateway(session, SHOP_A, provider="zarinpal", key="KX", enabled=True)
            stored = json.loads(await get_setting(session, "psp_gateways", reseller_id=SHOP_A))
        self.assertEqual(len(stored), MAX_PSP_GATEWAYS)


class AddFlowTests(DatabaseCase):
    """The whole add flow against the database, with Telegram calls replaced."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.state = FakeState()
        self.actor = editor.Actor("r", SHOP_A)
        self.shown: list[str] = []
        for name in ("ask_text", "finish_text_step", "safe_edit_text"):
            patcher = patch.object(editor, name, AsyncMock(side_effect=self._record))
            patcher.start()
            self.addCleanup(patcher.stop)
        deleter = patch.object(editor, "delete_user_message", AsyncMock())
        self.deleted = deleter.start()
        self.addCleanup(deleter.stop)

    async def _record(self, *args: Any, **kwargs: Any) -> None:
        self.shown.append(str(kwargs.get("prompt") or kwargs.get("text") or (args[1] if len(args) > 1 else "")))
        if "fsm_state" in kwargs:
            await self.state.set_state(kwargs["fsm_state"])

    async def tap(self, data: str) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
        async with self.sessions() as session:
            await editor.handle_callback(callback, session, self.state, self.actor)
            await session.commit()
        return callback

    async def send(self, text: str) -> MagicMock:
        message = MagicMock(text=text, answer=AsyncMock())
        async with self.sessions() as session:
            await editor.handle_message(message, session, self.state, self.actor)
            await session.commit()
        return message

    async def gateways(self) -> list[PspGateway]:
        clear_settings_cache()
        async with self.sessions() as session:
            return await edits.list_gateways(session, SHOP_A)

    async def test_sunpay_asks_key_address_and_method_then_switches_on(self) -> None:
        await self.tap("pge:r:n")
        await self.tap("pge:r:N:sunpay")
        key_message = await self.send("SUN-SECRET")
        [gateway] = await self.gateways()
        self.assertFalse(gateway.enabled)
        self.deleted.assert_awaited_with(key_message)
        await self.send("https://pay.example.com")
        await self.tap(f"pge:r:z:{gateway.id}:POST")
        [gateway] = await self.gateways()
        self.assertEqual(
            (gateway.provider, gateway.merchant_id, gateway.pay_url, gateway.request_method, gateway.enabled),
            ("sunpay", "SUN-SECRET", "https://pay.example.com", "POST", True),
        )
        self.assertFalse(any("SUN-SECRET" in shown for shown in self.shown))
        self.assertIn("اضافه و روشن شد", self.shown[-1])

    async def test_a_required_webhook_secret_cannot_be_skipped(self) -> None:
        await self.tap("pge:r:N:variza")
        await self.send("VAR-KEY")
        [gateway] = await self.gateways()
        callback = await self.tap(f"pge:r:z:{gateway.id}:-")
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)
        await self.send("-")
        [gateway] = await self.gateways()
        self.assertFalse(gateway.enabled)
        await self.send("HOOK-SECRET")
        [gateway] = await self.gateways()
        self.assertEqual((gateway.webhook_secret, gateway.enabled), ("HOOK-SECRET", True))

    async def test_an_optional_webhook_secret_can_be_skipped(self) -> None:
        await self.tap("pge:r:N:tonpays")
        await self.send("TON-KEY")
        [gateway] = await self.gateways()
        await self.tap(f"pge:r:z:{gateway.id}:-")
        [gateway] = await self.gateways()
        self.assertEqual((gateway.webhook_secret, gateway.enabled), ("", True))

    async def test_a_provider_without_a_key_is_added_at_once(self) -> None:
        await self.tap("pge:r:N:mock")
        [gateway] = await self.gateways()
        self.assertEqual((gateway.provider, gateway.enabled), ("mock", True))

    async def test_a_refused_key_is_deleted_and_adds_nothing(self) -> None:
        await self.tap("pge:r:N:blupal")
        message = await self.send("blu_test_123")
        self.deleted.assert_awaited_with(message)
        message.answer.assert_awaited_once_with(edits.BAD_BLUPAL_KEY)
        self.assertEqual(await self.gateways(), [])

    async def test_cancel_in_the_middle_leaves_the_new_gateway_off(self) -> None:
        await self.tap("pge:r:N:zarinpal")
        await self.send("Z-KEY")
        await self.send("انصراف")
        [gateway] = await self.gateways()
        self.assertFalse(gateway.enabled)
        self.assertIsNone(self.state.data.get(editor._STATE_KEY))

    async def test_editing_a_secret_deletes_the_message_and_keeps_it_hidden(self) -> None:
        await self.tap("pge:r:N:cubepay")
        await self.send("OLD-KEY")
        [gateway] = await self.gateways()
        await self.tap(f"pge:r:t:{gateway.id}:k")
        message = await self.send("NEW-KEY")
        [gateway] = await self.gateways()
        self.assertEqual(gateway.merchant_id, "NEW-KEY")
        self.deleted.assert_awaited_with(message)
        self.assertFalse(any("NEW-KEY" in shown for shown in self.shown))


def _gateway(gid: str = "abc123", **fields: object) -> PspGateway:
    base = dict(
        id=gid, name="درگاه", provider="zarinpal", merchant_id="SECRET-KEY", pay_url="", request_method="GET",
        sandbox=False, enabled=True,
    )
    return PspGateway(**{**base, **fields})


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def callback(self, data: str) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())

    async def test_shop_without_settings_permission_is_refused(self) -> None:
        callback = self.callback("pge:r:l")
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=None)),
            patch.object(edits, "list_gateways", AsyncMock()) as listed,
        ):
            await editor.shop_gateways(callback, MagicMock(), SimpleNamespace(id=1), FakeState())
        listed.assert_not_awaited()
        callback.answer.assert_awaited_once_with(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)

    async def test_shop_actions_use_the_authenticated_shop(self) -> None:
        callback = self.callback("pge:r:X:abc123")
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=SHOP_A)),
            patch.object(edits, "list_gateways", AsyncMock(return_value=[_gateway()])),
            patch.object(edits, "delete_gateway", AsyncMock(return_value=[])) as deleted,
            patch.object(editor, "safe_edit_text", AsyncMock()),
        ):
            await editor.shop_gateways(callback, MagicMock(), SimpleNamespace(id=1), FakeState())
        self.assertEqual(deleted.await_args.args[1:], (SHOP_A, "abc123"))

    async def test_unknown_view_is_refused(self) -> None:
        callback = self.callback("pge:a:zz:abc123")
        with patch.object(edits, "list_gateways", AsyncMock(return_value=[_gateway()])):
            await editor.owner_gateways(callback, MagicMock(), FakeState())
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    def test_views_hide_credentials_escape_names_and_fit_callback_limits(self) -> None:
        actor = editor.Actor("r", SHOP_A)
        gateway = _gateway("b" * 12, name="<b>x</b>", provider="aqayepardakht", webhook_secret="HOOK")
        for text, markup in (
            editor.item_view(actor, gateway, count=2),
            editor.list_view(actor, [gateway]),
            editor.provider_view(actor),
            editor.setup_choice_view(actor, gateway, "sandbox"),
            editor.confirm_view(actor, gateway),
        ):
            self.assertNotIn("SECRET-KEY", text)
            self.assertNotIn("<b>x</b>", text)
            for row in markup.inline_keyboard:
                for button in row:
                    self.assertNotIn("SECRET-KEY", button.text)
                    self.assertLessEqual(len(button.callback_data.encode()), 64)

    def test_the_item_screen_offers_only_the_providers_fields(self) -> None:
        actor = editor.Actor("a", None)
        zarinpal = _callbacks(editor.item_view(actor, _gateway(), count=1)[1])
        sunpay = _callbacks(editor.item_view(actor, _gateway(provider="sunpay"), count=1)[1])
        self.assertIn("pge:a:s:abc123:1", zarinpal)
        self.assertNotIn("pge:a:t:abc123:u", zarinpal)
        self.assertNotIn("pge:a:o:abc123:u", zarinpal)
        self.assertIn("pge:a:t:abc123:u", sunpay)
        self.assertIn("pge:a:q:abc123:POST", sunpay)
        self.assertNotIn("pge:a:s:abc123:1", sunpay)

    def test_the_list_offers_add_settings_and_back_to_the_payment_section(self) -> None:
        callbacks = _callbacks(editor.list_view(editor.Actor("r", SHOP_A), [])[1])
        self.assertEqual(callbacks, ["pge:r:n", "res:st:sub:pay:psp", "res:st:sec:pay"])
        picker = _callbacks(editor.provider_view(editor.Actor("a", None))[1])
        self.assertEqual(len(picker), len(edits.PROVIDERS) + 1)

    def test_the_api_gateway_settings_screen_links_the_list(self) -> None:
        for for_reseller, audience in ((False, "a"), (True, "r")):
            rows = payment_destinations_editor.destination_list_rows("pay", "psp", for_reseller=for_reseller)
            self.assertIn(f"pge:{audience}:l", [button.callback_data for row in rows for button in row])


class WiringTests(unittest.TestCase):
    def test_owner_editor_is_behind_the_owner_gate(self) -> None:
        create_isolated_dispatcher(self)
        names = {type(m).__name__ for m in editor.owner_router.callback_query.middleware}
        self.assertIn("_RequireBotOwnerPrincipal", names)
        self.assertIn("_BlockPlatformAdminOnResellerBot", names)
        message_names = {type(m).__name__ for m in editor.owner_router.message.middleware}
        self.assertIn("_RequireBotOwnerPrincipal", message_names)


if __name__ == "__main__":
    unittest.main()
