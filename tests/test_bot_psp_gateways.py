"""API payment gateways edited from the owner and shop bots.

The first change keeps the older single gateway (id ``default``) as the first row, so an open
checkout of it still verifies; credentials are never shown and the message that carried one is
deleted; each shop changes only its own list.
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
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


class CleanValueTests(unittest.TestCase):
    def test_hostile_values_are_refused(self) -> None:
        cases = {
            edits.clean_name: ("", "   "),
            edits.clean_provider: ("paypal", "<b>", ""),
            edits.clean_pay_url: ("http://pay.example.com", "javascript:alert(1)", "https://a b", ""),
            edits.clean_webhook_secret: ("has space", ""),
        }
        for cleaner, values in cases.items():
            for raw in values:
                with self.subTest(cleaner=cleaner.__name__, raw=raw), self.assertRaises(ValueError):
                    cleaner(raw)

    def test_the_dash_clears_optional_fields(self) -> None:
        self.assertEqual(edits.clean_pay_url("-"), "")
        self.assertEqual(edits.clean_webhook_secret("-"), "")
        self.assertEqual(edits.clean_provider(" SunPay "), "sunpay")


class GatewayListTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_first_change_keeps_the_older_gateway_with_its_id_and_credential(self) -> None:
        async with self.sessions() as session:
            await set_setting(session, "psp_provider", "sunpay", reseller_id=SHOP_A)
            await set_setting(session, "psp_merchant_id", "OLD-KEY", reseller_id=SHOP_A)
            gateways, new_id = await edits.add_gateway(
                session, SHOP_A, name="زرین", provider="zarinpal", merchant_id="NEW-KEY"
            )
            self.assertEqual([g.id for g in gateways], [LEGACY_GATEWAY_ID, new_id])
            ui = await get_all_settings(session, reseller_id=SHOP_A)
            legacy = find_psp_gateway(ui, LEGACY_GATEWAY_ID)
            self.assertEqual((legacy.provider, legacy.merchant_id), ("sunpay", "OLD-KEY"))
            self.assertEqual(find_psp_gateway(ui, new_id).merchant_id, "NEW-KEY")

    async def test_edit_toggle_move_and_delete_on_the_shops_own_list(self) -> None:
        async with self.sessions() as session:
            _, gid = await edits.add_gateway(session, SHOP_A, name="الف", provider="zarinpal", merchant_id="K1")
            gateways = await edits.set_text_field(session, SHOP_A, gid, "pay_url", "https://pay.example.com")
            self.assertEqual(edits.find_gateway(gateways, gid).pay_url, "https://pay.example.com")
            gateways = await edits.toggle_flag(session, SHOP_A, gid, "sandbox")
            self.assertTrue(edits.find_gateway(gateways, gid).sandbox)
            gateways = await edits.cycle_request_method(session, SHOP_A, gid)
            self.assertEqual(edits.find_gateway(gateways, gid).request_method, "POST")
            gateways = await edits.set_provider(session, SHOP_A, gid, "tonpays")
            self.assertEqual(edits.find_gateway(gateways, gid).provider, "tonpays")
            gateways = await edits.move_gateway(session, SHOP_A, gid, up=True)
            self.assertEqual(gateways[0].id, gid)
            gateways = await edits.toggle_flag(session, SHOP_A, gid, "enabled")
            self.assertFalse(gateways[0].enabled)
            gateways = await edits.delete_gateway(session, SHOP_A, gid)
            self.assertEqual([g.id for g in gateways], [LEGACY_GATEWAY_ID])
            self.assertEqual([g.id for g in await edits.list_gateways(session, SHOP_B)], [LEGACY_GATEWAY_ID])

    async def test_another_shop_cannot_touch_a_gateway_by_id(self) -> None:
        async with self.sessions() as session:
            _, gid = await edits.add_gateway(session, SHOP_A, name="الف", provider="zarinpal", merchant_id="K1")
            with self.assertRaises(ValueError):
                await edits.delete_gateway(session, SHOP_B, gid)
            with self.assertRaises(ValueError):
                await edits.set_text_field(session, SHOP_B, gid, "merchant_id", "STOLEN")
            gateways = await edits.list_gateways(session, SHOP_A)
            self.assertEqual(edits.find_gateway(gateways, gid).merchant_id, "K1")

    async def test_the_last_gateway_stays_and_a_full_list_is_refused(self) -> None:
        async with self.sessions() as session:
            with self.assertRaises(ValueError) as caught:
                await edits.delete_gateway(session, SHOP_A, LEGACY_GATEWAY_ID)
            self.assertEqual(str(caught.exception), edits.LAST_GATEWAY)
            for i in range(1, MAX_PSP_GATEWAYS):
                await edits.add_gateway(session, SHOP_A, name=f"g{i}", provider="zarinpal", merchant_id=f"K{i}")
            with self.assertRaises(ValueError) as caught:
                await edits.add_gateway(session, SHOP_A, name="x", provider="zarinpal", merchant_id="KX")
            self.assertEqual(str(caught.exception), edits.FULL_LIST)
            self.assertEqual(len(json.loads(await get_setting(session, "psp_gateways", reseller_id=SHOP_A))), MAX_PSP_GATEWAYS)


def _gateway(gid: str = "abc123", **fields: object) -> PspGateway:
    base = dict(
        id=gid, name="درگاه", provider="zarinpal", merchant_id="SECRET-KEY", pay_url="", request_method="GET",
        sandbox=False, enabled=True,
    )
    return PspGateway(**{**base, **fields})


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def callback(self, data: str) -> MagicMock:
        return MagicMock(data=data, answer=AsyncMock(), message=MagicMock())

    async def test_shop_without_settings_permission_is_refused(self) -> None:
        callback = self.callback("pge:r:l")
        with (
            patch.object(editor, "shop_settings_shop_id", AsyncMock(return_value=None)),
            patch.object(edits, "list_gateways", AsyncMock()) as listed,
        ):
            await editor.shop_gateways(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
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
            await editor.shop_gateways(callback, MagicMock(), SimpleNamespace(id=1), AsyncMock())
        self.assertEqual(deleted.await_args.args[1:], (SHOP_A, "abc123"))

    async def test_unknown_view_is_refused(self) -> None:
        callback = self.callback("pge:a:zz")
        with patch.object(edits, "list_gateways", AsyncMock(return_value=[])):
            await editor.owner_gateways(callback, MagicMock(), AsyncMock())
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    async def test_a_typed_credential_is_deleted_and_never_echoed(self) -> None:
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={editor._STATE_KEY: {"gid": "abc123", "field": "m"}})
        message = MagicMock(text="NEW-SECRET", answer=AsyncMock())
        with (
            patch.object(edits, "set_text_field", AsyncMock(return_value=[_gateway(merchant_id="NEW-SECRET")])) as saved,
            patch.object(editor, "delete_user_message", AsyncMock()) as deleted,
            patch.object(editor, "finish_text_step", AsyncMock()) as finished,
        ):
            await editor.handle_message(message, MagicMock(), state, editor.Actor("r", SHOP_A))
        self.assertEqual(saved.await_args.args[1:], (SHOP_A, "abc123", "merchant_id", "NEW-SECRET"))
        deleted.assert_awaited_once_with(message)
        self.assertNotIn("NEW-SECRET", finished.await_args.kwargs["text"])

    async def test_a_refused_credential_is_still_deleted(self) -> None:
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={editor._STATE_KEY: {"new": "merchant", "name": "x", "provider": "zarinpal"}})
        message = MagicMock(text="has a space", answer=AsyncMock())
        with patch.object(editor, "delete_user_message", AsyncMock()) as deleted:
            await editor.handle_message(message, MagicMock(), state, editor.Actor("a", None))
        deleted.assert_awaited_once_with(message)
        message.answer.assert_awaited_once()
        state.set_state.assert_not_awaited()

    def test_views_hide_credentials_escape_names_and_fit_callback_limits(self) -> None:
        actor = editor.Actor("r", SHOP_A)
        gateway = _gateway("b" * 32, name="<b>x</b>", provider="aqayepardakht", webhook_secret="HOOK")
        for text, markup in (
            editor.item_view(actor, gateway),
            editor.list_view(actor, [gateway]),
            editor.provider_view(actor, gateway_id=gateway.id),
        ):
            self.assertNotIn("SECRET-KEY", text)
            self.assertNotIn("<b>x</b>", text)
            for row in markup.inline_keyboard:
                for button in row:
                    self.assertNotIn("SECRET-KEY", button.text)
                    self.assertLessEqual(len(button.callback_data.encode()), 64)

    def test_the_api_gateway_settings_screen_links_the_list(self) -> None:
        for for_reseller, audience in ((False, "a"), (True, "r")):
            rows = payment_destinations_editor.destination_list_rows("pay", "psp", for_reseller=for_reseller)
            self.assertEqual(rows[-1][0].callback_data, f"pge:{audience}:l")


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
