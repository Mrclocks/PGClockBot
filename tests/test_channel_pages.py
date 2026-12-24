"""Channel pages of the web panel: the owner's and a shop's, scoped to the tenant from the session, publishing
once, buttons on an existing post by its link, automatic buttons, and escaping of channel text."""

from __future__ import annotations

import unittest
from urllib.parse import unquote
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select

from app.api.channel_routes import register_channel_pages
from app.db.models import ChannelPost, ShopChannel
from app.services import channel_posts as posts
from app.services import shop_channels as channels
from tests.postgres_support import PostgresTestCase, add_shop_users
from tests.test_channel_posts import CHAT, OTHER_SHOP, SHOP, FakeBot

OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None, "org_status": "active"}
SHOP_STAFF = {"role": "reseller", "permissions": ["channel_posts"], "bot_user_id": SHOP}
OTHER_STAFF = {"role": "reseller", "permissions": ["channel_posts"], "bot_user_id": OTHER_SHOP}
NO_PERMISSION = {"role": "reseller", "permissions": ["broadcast"], "bot_user_id": SHOP}
BUTTON_ROW = {"btn_target": "shop", "btn_label": "", "btn_url": "", "btn_style": "", "btn_plan": ""}


def _render(request, name, ctx):
    from app.api.app import render

    return render(request, name, ctx)


class ChannelPageCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        self.bot = FakeBot()
        self.session = self.Session()
        self.addAsyncCleanup(self.session.close)

    async def channel(self, *, shop_key: int, title: str = "کانال من", status: str = channels.STATUS_ACTIVE) -> ShopChannel:
        async with self.Session() as session:
            row = ShopChannel(shop_key=shop_key, chat_id=CHAT, title=title, username="mychan", status=status,
                              can_post=True, can_edit=True)
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    def app(self, staff: dict) -> FastAPI:
        app = FastAPI()

        async def db():
            yield self.session

        async def guard():
            return staff

        @asynccontextmanager
        async def opener(_session, _shop_id):
            yield self.bot

        register_channel_pages(app, render=_render, require_admin=guard, require_staff=guard, get_db=db, open_bot=opener)
        return app

    async def call(self, staff: dict, method: str, url: str, **kw) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app(staff))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, follow_redirects=False, **kw)


class ChannelPageAccessTests(ChannelPageCase):
    async def test_shop_staff_without_the_permission_get_403(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        for method, path in (("GET", "/shop-channels"), ("POST", "/shop-channels/publish"),
                             ("GET", f"/shop-channels/{channel.id}"), ("POST", f"/shop-channels/{channel.id}/remove")):
            with self.subTest(path=path):
                response = await self.call(NO_PERMISSION, method, path)
                self.assertEqual(response.status_code, 403)

    async def test_another_shops_channel_and_post_are_404(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        async with self.Session() as session:
            session.add(ChannelPost(shop_key=SHOP, channel_id=channel.id, kind=posts.KIND_ATTACHED, message_id=4,
                                    token="00112233aa", status=posts.STATUS_SENT))
            await session.commit()
            post_id = await session.scalar(select(ChannelPost.id))
        for method, path in (("GET", f"/shop-channels/{channel.id}"), ("POST", f"/shop-channels/{channel.id}/remove"),
                             ("POST", f"/shop-channels/{channel.id}/auto"), ("GET", f"/shop-channels/posts/{post_id}"),
                             ("POST", f"/shop-channels/posts/{post_id}/clear"),
                             ("POST", f"/shop-channels/posts/{post_id}/forget")):
            with self.subTest(path=path):
                response = await self.call(OTHER_STAFF, method, path)
                self.assertEqual(response.status_code, 404)
        self.assertEqual(self.bot.edits, [])
        async with self.Session() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(ShopChannel)), 1)

    async def test_the_owner_page_lists_only_platform_channels(self) -> None:
        await self.channel(shop_key=SHOP, title="مال فروشگاه")
        await self.channel(shop_key=0, title="مال پلتفرم")
        html = (await self.call(OWNER, "GET", "/channels")).text
        self.assertIn("مال پلتفرم", html)
        self.assertNotIn("مال فروشگاه", html)

    async def test_hostile_channel_title_is_escaped(self) -> None:
        await self.channel(shop_key=SHOP, title="<script>alert(1)</script>")
        response = await self.call(SHOP_STAFF, "GET", "/shop-channels")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("<script>alert(1)</script>", response.text)
        self.assertIn("&lt;script&gt;", response.text)


class ChannelPagePostTests(ChannelPageCase):
    async def test_publish_from_the_web_sends_once_for_one_request_token(self) -> None:
        channel = await self.channel(shop_key=0)
        form = {"channel_id": str(channel.id), "text": "<b>سلام</b>", "request_token": "d" * 32, **BUTTON_ROW}
        first = await self.call(OWNER, "POST", "/channels/publish", data=form)
        again = await self.call(OWNER, "POST", "/channels/publish", data=form)
        self.assertEqual(first.status_code, 303)
        self.assertIn("/channels/posts/", first.headers["location"])
        self.assertEqual(first.headers["location"].split("?")[0], again.headers["location"].split("?")[0])
        self.assertEqual(len(self.bot.sent), 1)
        self.assertTrue(self.bot.sent[0]["reply_markup"].inline_keyboard[0][0].url.startswith("https://t.me/shop_test_bot?start=go_shop_"))

    async def test_a_shop_cannot_publish_to_another_shops_channel(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        form = {"channel_id": str(channel.id), "text": "x", "request_token": "e" * 32}
        response = await self.call(OTHER_STAFF, "POST", "/shop-channels/publish", data=form)
        self.assertIn("err=", response.headers["location"])
        self.assertEqual(self.bot.sent, [])

    async def test_buttons_go_under_an_existing_post_by_its_link(self) -> None:
        await self.channel(shop_key=SHOP)
        form = {"post_link": "https://t.me/mychan/77", **BUTTON_ROW}
        response = await self.call(SHOP_STAFF, "POST", "/shop-channels/attach", data=form)
        self.assertIn("/shop-channels/posts/", response.headers["location"])
        self.assertEqual(self.bot.edits[0]["message_id"], 77)

    async def test_a_link_into_a_channel_that_is_not_connected_is_refused(self) -> None:
        await self.channel(shop_key=SHOP)
        for link in ("https://t.me/otherchan/5", "https://evil.example/mychan/5", "javascript:alert(1)"):
            with self.subTest(link=link):
                response = await self.call(SHOP_STAFF, "POST", "/shop-channels/attach", data={"post_link": link, **BUTTON_ROW})
                self.assertIn("err=", response.headers["location"])
        self.assertEqual(self.bot.edits, [])

    async def test_automatic_buttons_are_saved_and_turned_off(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        response = await self.call(SHOP_STAFF, "POST", f"/shop-channels/{channel.id}/auto", data={"auto_enabled": "1", **BUTTON_ROW})
        self.assertIn("ok=", response.headers["location"])
        async with self.Session() as session:
            row = await session.get(ShopChannel, channel.id)
            self.assertTrue(row.auto_enabled)
            self.assertIn('"t": "shop"', row.auto_buttons)
        await self.call(SHOP_STAFF, "POST", f"/shop-channels/{channel.id}/auto", data={})
        async with self.Session() as session:
            self.assertFalse((await session.get(ShopChannel, channel.id)).auto_enabled)

    async def test_detail_pages_render(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        await self.call(SHOP_STAFF, "POST", "/shop-channels/attach", data={"post_link": "https://t.me/mychan/9", **BUTTON_ROW})
        async with self.Session() as session:
            post_id = await session.scalar(select(ChannelPost.id))
        for path in (f"/shop-channels/{channel.id}", f"/shop-channels/posts/{post_id}", "/shop-channels"):
            with self.subTest(path=path):
                response = await self.call(SHOP_STAFF, "GET", path)
                self.assertEqual(response.status_code, 200)

    async def test_removing_a_channel_makes_the_bot_leave(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        left: list[int] = []

        async def leave_chat(chat_id: int) -> bool:
            left.append(chat_id)
            return True

        self.bot.leave_chat = leave_chat
        response = await self.call(SHOP_STAFF, "POST", f"/shop-channels/{channel.id}/remove")
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual(left, [CHAT])


class ChannelPageScheduleTests(ChannelPageCase):
    async def test_a_post_scheduled_on_the_web_waits_and_can_be_cancelled(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        form = {"channel_id": str(channel.id), "text": "بعداً", "request_token": "f" * 32, "schedule": "1",
                "send_day": "1", "send_time": "09:00"}
        response = await self.call(SHOP_STAFF, "POST", "/shop-channels/publish", data=form)
        self.assertIn("ok=", response.headers["location"])
        self.assertEqual(self.bot.sent, [])
        async with self.Session() as session:
            post = await session.scalar(select(ChannelPost))
        self.assertEqual(post.status, posts.STATUS_SCHEDULED)
        self.assertEqual((await self.call(OTHER_STAFF, "POST", f"/shop-channels/posts/{post.id}/cancel")).status_code, 404)
        cancelled = await self.call(SHOP_STAFF, "POST", f"/shop-channels/posts/{post.id}/cancel")
        self.assertIn("ok=", cancelled.headers["location"])
        async with self.Session() as session:
            self.assertEqual((await session.get(ChannelPost, post.id)).status, posts.STATUS_CANCELLED)

    async def test_the_button_mode_is_saved_from_the_channel_page(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        await self.call(SHOP_STAFF, "POST", f"/shop-channels/{channel.id}/mode", data={"button_mode": "tap"})
        bad = await self.call(SHOP_STAFF, "POST", f"/shop-channels/{channel.id}/mode", data={"button_mode": "<x>"})
        self.assertIn("err=", bad.headers["location"])
        async with self.Session() as session:
            self.assertEqual((await session.get(ShopChannel, channel.id)).button_mode, "tap")
        self.assertEqual((await self.call(OTHER_STAFF, "POST", f"/shop-channels/{channel.id}/mode",
                                          data={"button_mode": "link"})).status_code, 404)


class ChannelPagePremiumEmojiTests(ChannelPageCase):
    async def test_publishing_premium_emoji_from_the_web_warns_they_will_not_show(self) -> None:
        channel = await self.channel(shop_key=0)
        form = {"channel_id": str(channel.id), "text": '<tg-emoji emoji-id="1">🔥</tg-emoji> سلام',
                "request_token": "9" * 32}
        response = await self.call(OWNER, "POST", "/channels/publish", data=form)
        location = unquote(response.headers["location"])
        self.assertIn("ایموجی‌های پریمیوم در کانال نمایش داده نمی‌شوند", location)
        plain = await self.call(OWNER, "POST", "/channels/publish",
                                data={"channel_id": str(channel.id), "text": "سلام", "request_token": "8" * 32})
        self.assertNotIn("پریمیوم", unquote(plain.headers["location"]))

    async def test_the_post_page_shows_a_forward_and_missing_buttons(self) -> None:
        channel = await self.channel(shop_key=SHOP)
        async with self.Session() as session:
            session.add(ChannelPost(shop_key=SHOP, channel_id=channel.id, kind=posts.KIND_PUBLISHED, message_id=7,
                                    token="aaaa000011", status=posts.STATUS_SENT, source_chat_id=1, source_message_id=2,
                                    error=posts.ERROR_BUTTONS_MISSING))
            await session.commit()
            post_id = await session.scalar(select(ChannelPost.id))
        html = (await self.call(SHOP_STAFF, "GET", f"/shop-channels/posts/{post_id}")).text
        self.assertIn("ارسال با فوروارد", html)
        self.assertIn("پست رفت ولی دکمه ندارد", html)

    async def test_the_compose_form_points_to_forwarding_for_premium_emoji(self) -> None:
        await self.channel(shop_key=SHOP)
        html = (await self.call(SHOP_STAFF, "GET", "/shop-channels")).text
        self.assertIn("پست را از خود ربات فوروارد کنید", html)
        self.assertNotIn("&lt;tg-emoji", html)


if __name__ == "__main__":
    unittest.main()
