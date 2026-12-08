"""Shareable buttons and the channel migration: start links of screen and plan buttons, their parsing, broadcasts
whose buttons survive a forward, and the 0146 migration (upgrade twice, downgrade keeps rows)."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.db.models import BroadcastLog
from app.services import share_links
from app.services.broadcast_queue import BroadcastRequest, broadcast_keyboard, queue_broadcast
from app.services.message_buttons import ButtonInput, ButtonRules, ButtonSpec, ScreenLabel, broadcast_buttons, make_buttons
from tests.postgres_support import PostgresTestCase, add_rows, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "0123abcdef"


class ShareLinkTests(unittest.TestCase):
    def test_screen_and_plan_buttons_become_start_links_with_the_post_token(self) -> None:
        self.assertEqual(share_links.share_payload(ButtonSpec("screen", "", "wallet")), "go_wallet")
        self.assertEqual(share_links.share_payload(ButtonSpec("screen", "", "shop"), TOKEN), f"go_shop_{TOKEN}")
        self.assertEqual(share_links.share_payload(ButtonSpec("plan", "x", "42"), TOKEN), f"go_p42_{TOKEN}")
        with self.assertRaises(ValueError):
            share_links.share_payload(ButtonSpec("renew", "x", "5"))
        with self.assertRaises(ValueError):
            share_links.share_payload(ButtonSpec("screen", "", "shop"), "not-a-token")

    def test_parsing_accepts_only_what_was_built(self) -> None:
        self.assertEqual(share_links.parse_share_payload(f"go_shop_{TOKEN}"), share_links.ShareTarget("shop", None, TOKEN))
        self.assertEqual(share_links.parse_share_payload("go_p42"), share_links.ShareTarget(None, 42, None))
        for hostile in ("go_admin", "go_p0", "go_p-1", "go_p1234567890", "go_shop_ZZZZ", "go_shop_x_y", "ref_go_shop",
                        "go_adm:dash", "go_", "", None, f"go_wallet_{TOKEN}_extra"):
            with self.subTest(payload=hostile):
                self.assertIsNone(share_links.parse_share_payload(hostile))

    def test_every_screen_link_fits_telegrams_start_parameter(self) -> None:
        for key in share_links.SCREENS:
            payload = share_links.share_payload(ButtonSpec("screen", "", key), TOKEN)
            self.assertLessEqual(len(payload), share_links.START_PARAM_MAX)
            self.assertRegex(payload, r"^[A-Za-z0-9_-]+$")

    def test_keyboard_keeps_text_colour_and_premium_emoji_and_drops_per_recipient_buttons(self) -> None:
        buttons = [
            ButtonSpec("screen", "", "shop", "success"),
            ButtonSpec("url", "سایت", "https://example.com", "", "5368324170671202286"),
            ButtonSpec("renew", "تمدید", "9"),
        ]
        labels = {"shop": ScreenLabel("🛒 خرید", "5370869711888194012")}
        rows = share_links.share_keyboard(buttons, labels, bot_username="@my_shop_bot", token=TOKEN)
        flat = [button for row in rows for button in row]
        self.assertEqual(len(flat), 2)
        self.assertEqual(flat[0].url, f"https://t.me/my_shop_bot?start=go_shop_{TOKEN}")
        self.assertEqual((flat[0].text, flat[0].style, flat[0].icon_custom_emoji_id), ("🛒 خرید", "success", "5370869711888194012"))
        self.assertEqual((flat[1].url, flat[1].icon_custom_emoji_id), ("https://example.com", "5368324170671202286"))
        self.assertTrue(all(button.callback_data is None for button in flat))

    def test_a_bot_without_a_username_cannot_build_links(self) -> None:
        with self.assertRaises(ValueError):
            share_links.share_keyboard([ButtonSpec("screen", "", "shop")], None, bot_username=None)

    def test_a_link_button_still_needs_the_permission(self) -> None:
        with self.assertRaises(ValueError):
            make_buttons([ButtonInput("link", "x", "https://example.com")], ButtonRules(allow_links=False))


class _Bot:
    def __init__(self, username: str | None) -> None:
        self.username = username

    async def me(self) -> SimpleNamespace:
        return SimpleNamespace(username=self.username)


class ShareableBroadcastTests(PostgresTestCase):
    async def test_a_shareable_broadcast_is_stored_and_sent_with_links(self) -> None:
        from app.db.models import BotUser

        async with self.Session() as session:
            await add_rows(session, [BotUser(telegram_id=5, referral_code="sb-1")])
            await session.commit()
            buttons = await broadcast_buttons(session, [ButtonInput("support")], shop_id=None)
            log = await queue_broadcast(
                session, text="سلام", audience="all", created_by="t",
                request=BroadcastRequest("f" * 32, buttons, share_buttons=True),
            )
            self.assertTrue((await session.scalar(select(BroadcastLog.share_buttons).where(BroadcastLog.id == log.id))))
            shared = await broadcast_keyboard(session, _Bot("plat_bot"), buttons, shop_id=None, share=True)
            plain = await broadcast_keyboard(session, _Bot("plat_bot"), buttons, shop_id=None, share=False)
            fallback = await broadcast_keyboard(session, _Bot(None), buttons, shop_id=None, share=True)
        self.assertEqual(shared[0][0].url, "https://t.me/plat_bot?start=go_support")
        self.assertIsNone(shared[0][0].callback_data)
        self.assertIsNotNone(plain[0][0].callback_data)
        self.assertIsNotNone(fallback[0][0].callback_data)


class ChannelMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_rows(self) -> None:
        spec = importlib.util.spec_from_file_location("m0146", ROOT / "alembic/versions/0146_shop_channels.py")
        migration = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        tables = {"shop_channels", "channel_posts", "channel_post_visits"}
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE broadcast_logs (id INTEGER PRIMARY KEY, text TEXT)"))
            conn.execute(sa.text("INSERT INTO broadcast_logs (id, text) VALUES (1, 'old')"))
            for down in (False, False, True):
                with Operations.context(MigrationContext.configure(conn)):
                    (migration.downgrade if down else migration.upgrade)()
                present = set(sa.inspect(conn).get_table_names())
                columns = {c["name"] for c in sa.inspect(conn).get_columns("broadcast_logs")}
                if not down:
                    self.assertTrue(tables <= present)
                    self.assertIn("share_buttons", columns)
                    indexes = {i["name"] for i in sa.inspect(conn).get_indexes("channel_posts")}
                    self.assertTrue({"uq_channel_posts_message", "uq_channel_posts_request_key"} <= indexes)
                    self.assertFalse(conn.execute(sa.text("SELECT share_buttons FROM broadcast_logs")).scalar())
            self.assertFalse(tables & present)
            self.assertNotIn("share_buttons", columns)
            self.assertEqual(conn.execute(sa.text("SELECT text FROM broadcast_logs")).scalar(), "old")


class ChannelModesMigrationTests(unittest.TestCase):
    def test_upgrade_twice_and_downgrade_keep_rows(self) -> None:
        modules = {}
        for name in ("0146_shop_channels", "0147_channel_post_modes"):
            spec = importlib.util.spec_from_file_location(f"m{name}", ROOT / f"alembic/versions/{name}.py")
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(module)
            modules[name] = module
        migration = modules["0147_channel_post_modes"]
        engine = scoped_sync_engine()
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE broadcast_logs (id INTEGER PRIMARY KEY, text TEXT)"))
            with Operations.context(MigrationContext.configure(conn)):
                modules["0146_shop_channels"].upgrade()
            conn.execute(sa.text("INSERT INTO shop_channels (id, chat_id) VALUES (1, -100)"))
            conn.execute(sa.text("INSERT INTO channel_posts (id, channel_id, token) VALUES (1, 1, 'tok')"))
            for down in (False, False, True):
                with Operations.context(MigrationContext.configure(conn)):
                    (migration.downgrade if down else migration.upgrade)()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("channel_posts")}
                if not down:
                    self.assertTrue({"button_mode", "taps", "send_after", "media_file"} <= columns)
                    self.assertIn("channel_post_taps", sa.inspect(conn).get_table_names())
                    row = conn.execute(sa.text("SELECT button_mode, taps FROM channel_posts")).one()
                    self.assertEqual(tuple(row), ("link", 0))
            self.assertNotIn("taps", columns)
            self.assertNotIn("channel_post_taps", sa.inspect(conn).get_table_names())
            self.assertEqual(conn.execute(sa.text("SELECT token FROM channel_posts")).scalar(), "tok")


if __name__ == "__main__":
    unittest.main()
