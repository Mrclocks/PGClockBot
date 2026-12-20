"""The QR background and bot profile photo sent from the owner and shop bots.

Only a real JPEG, PNG or WebP within the size limits is kept, each shop changes only its own
image, the profile photo is stored only after Telegram took it, and the owner screen sits
behind the owner gate.
"""

from __future__ import annotations

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import bot_images_bot as images_bot
from app.db.models import Base, BotUser
from app.services import bot_feedback_texts as feedback
from app.services import bot_images
from app.services.bot_appearance import PROFILE_APPLY_FAILED, PROFILE_NO_TOKEN
from app.services.qrcode_gen import QR_BACKGROUND_KEY
from app.services.users import clear_settings_cache, get_setting
from tests.dispatcher_support import create_isolated_dispatcher
from tests.postgres_support import scoped_async_engine

SHOP_A, SHOP_B = 2, 3


def _image(image_format: str, size: tuple[int, int] = (8, 8)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format=image_format)
    return buffer.getvalue()


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class ImageCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_images_get_their_extension(self) -> None:
        self.assertEqual(await bot_images.checked_image(_image("PNG")), ".png")
        self.assertEqual(await bot_images.checked_image(_image("JPEG")), ".jpg")

    async def test_bytes_that_are_not_an_image_are_refused(self) -> None:
        for data in (b"", b"<script>alert(1)</script>", b"\x89PNG\r\n\x1a\nbroken"):
            with self.assertRaisesRegex(ValueError, bot_images.NOT_AN_IMAGE):
                await bot_images.checked_image(data)

    async def test_an_image_format_outside_the_list_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, bot_images.NOT_AN_IMAGE):
            await bot_images.checked_image(_image("GIF"))

    async def test_an_oversized_file_is_refused_before_it_is_opened(self) -> None:
        with self.assertRaisesRegex(ValueError, bot_images.TOO_LARGE):
            await bot_images.checked_image(b"0" * (bot_images.MAX_IMAGE_BYTES + 1))


class StoredImageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            session.add_all([
                BotUser(id=SHOP_A, telegram_id=9702, referral_code="ima", role="reseller"),
                BotUser(id=SHOP_B, telegram_id=9703, referral_code="imb", role="reseller"),
            ])
            await session.commit()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data_dir = Path(folder.name)
        data_dir_patch = patch.object(bot_images, "DATA_DIR", self.data_dir)
        data_dir_patch.start()
        self.addCleanup(data_dir_patch.stop)
        clear_settings_cache()

    async def asyncTearDown(self) -> None:
        clear_settings_cache()
        await self.engine.dispose()

    async def setting(self, session, key: str, shop_id: int) -> str:
        clear_settings_cache()
        return await get_setting(session, key, "", reseller_id=shop_id)

    async def test_a_qr_background_is_kept_for_the_signed_in_shop_only(self) -> None:
        actor = images_bot.Actor("r", SHOP_A)
        async with self.sessions() as session:
            await images_bot.save_image(session, actor, "q", _image("PNG"))
            await session.commit()
            stored = await self.setting(session, QR_BACKGROUND_KEY, SHOP_A)
            other = await self.setting(session, QR_BACKGROUND_KEY, SHOP_B)
        self.assertRegex(stored, rf"^uploads/r{SHOP_A}_{QR_BACKGROUND_KEY}_[0-9a-f]{{12}}\.png$")
        self.assertTrue((self.data_dir / stored).is_file())
        self.assertEqual(other, "")

    async def test_removing_the_qr_background_clears_only_this_shop(self) -> None:
        async with self.sessions() as session:
            for shop_id in (SHOP_A, SHOP_B):
                await images_bot.save_image(session, images_bot.Actor("r", shop_id), "q", _image("JPEG"))
            await images_bot.save_image(session, images_bot.Actor("r", SHOP_A), "q", None)
            await session.commit()
            self.assertEqual(await self.setting(session, QR_BACKGROUND_KEY, SHOP_A), "")
            self.assertNotEqual(await self.setting(session, QR_BACKGROUND_KEY, SHOP_B), "")

    async def test_hostile_bytes_store_nothing(self) -> None:
        async with self.sessions() as session:
            with self.assertRaises(ValueError):
                await images_bot.save_image(session, images_bot.Actor("r", SHOP_A), "q", b"not an image")
            self.assertEqual(await self.setting(session, QR_BACKGROUND_KEY, SHOP_A), "")
        self.assertFalse((self.data_dir / "uploads").exists())

    async def test_profile_photo_must_be_jpeg_and_telegram_is_not_called_otherwise(self) -> None:
        apply = AsyncMock()
        async with self.sessions() as session:
            with patch.object(bot_images, "apply_appearance", apply), self.assertRaisesRegex(
                ValueError, "JPG"
            ):
                await bot_images.update_bot_profile_photo(session, token="t", shop_id=SHOP_A, data=_image("PNG"))
        apply.assert_not_called()

    async def test_profile_photo_without_a_token_is_refused(self) -> None:
        async with self.sessions() as session:
            with self.assertRaisesRegex(ValueError, PROFILE_NO_TOKEN):
                await bot_images.update_bot_profile_photo(session, token="", shop_id=SHOP_A, data=_image("JPEG"))

    async def test_profile_photo_is_stored_after_telegram_took_it(self) -> None:
        current = SimpleNamespace(ok=True, name="n", description="d", short_description="s")
        apply = AsyncMock(return_value=SimpleNamespace(ok=True))
        async with self.sessions() as session:
            with patch.object(bot_images, "fetch_appearance", AsyncMock(return_value=current)), patch.object(
                bot_images, "apply_appearance", apply
            ):
                await bot_images.update_bot_profile_photo(session, token="t", shop_id=SHOP_A, data=_image("JPEG"))
            await session.commit()
            stored = await self.setting(session, bot_images.PROFILE_PHOTO_SETTING, SHOP_A)
            other = await self.setting(session, bot_images.PROFILE_PHOTO_SETTING, SHOP_B)
        kwargs = apply.await_args.kwargs
        self.assertEqual((kwargs["name"], kwargs["description"], kwargs["short_description"]), ("n", "d", "s"))
        self.assertFalse(kwargs["is_platform_bot"])
        self.assertTrue(stored.endswith(".jpg"))
        self.assertEqual(other, "")

    async def test_a_photo_telegram_refused_is_not_stored(self) -> None:
        current = SimpleNamespace(ok=True, name="n", description="d", short_description="s")
        async with self.sessions() as session:
            with patch.object(bot_images, "fetch_appearance", AsyncMock(return_value=current)), patch.object(
                bot_images, "apply_appearance", AsyncMock(return_value=SimpleNamespace(ok=False))
            ), self.assertRaisesRegex(ValueError, PROFILE_APPLY_FAILED):
                await bot_images.update_bot_profile_photo(session, token="t", shop_id=SHOP_A, data=_image("JPEG"))
            self.assertEqual(await self.setting(session, bot_images.PROFILE_PHOTO_SETTING, SHOP_A), "")
        self.assertFalse((self.data_dir / "uploads").exists())


class ImageScreenTests(unittest.IsolatedAsyncioTestCase):
    def test_buttons_appear_only_in_the_qr_and_profile_subsections(self) -> None:
        self.assertEqual(images_bot.image_rows("pay", "card", for_reseller=True), [])
        qr = images_bot.image_rows("access", "qr", for_reseller=True)
        profile = images_bot.image_rows("shop", "profile", for_reseller=False)
        self.assertEqual(qr[0][0].callback_data, "img:r:q:h")
        self.assertEqual(profile[0][0].callback_data, "img:a:p:h")

    def test_home_offers_removal_only_when_an_image_is_set(self) -> None:
        actor = images_bot.Actor("r", SHOP_A)
        _text, empty = images_bot.home_view(actor, "q", "")
        _text, filled = images_bot.home_view(actor, "q", "uploads/x.png")
        self.assertNotIn("img:r:q:x", _callbacks(empty))
        self.assertIn("img:r:q:x", _callbacks(filled))
        self.assertIn("res:st:sub:access:qr", _callbacks(filled))
        self.assertTrue(all(len(data.encode()) <= 64 for data in _callbacks(filled)))

    async def test_a_bad_callback_is_refused(self) -> None:
        callback = MagicMock(data="img:r:z:h", answer=AsyncMock(), message=MagicMock())
        await images_bot.handle_callback(callback, MagicMock(), MagicMock(), images_bot.Actor("r", SHOP_A))
        callback.answer.assert_awaited_once_with(feedback.INVALID, show_alert=True)

    async def test_staff_without_shop_settings_is_refused(self) -> None:
        callback = MagicMock(data="img:r:q:X", answer=AsyncMock(), message=MagicMock())
        save = AsyncMock()
        with patch.object(images_bot, "shop_settings_shop_id", AsyncMock(return_value=None)), patch.object(
            images_bot, "save_image", save
        ):
            await images_bot.shop_images(callback, MagicMock(), MagicMock(), MagicMock(), is_reseller_bot=True)
        callback.answer.assert_awaited_once_with(feedback.NO_SHOP_SETTINGS_ACCESS, show_alert=True)
        save.assert_not_called()

    async def test_the_shop_comes_from_the_signed_in_staff(self) -> None:
        callback = MagicMock(data="img:r:q:X", answer=AsyncMock(), message=MagicMock())
        save = AsyncMock()
        with patch.object(images_bot, "shop_settings_shop_id", AsyncMock(return_value=SHOP_B)), patch.object(
            images_bot, "save_image", save
        ), patch.object(images_bot, "_home", AsyncMock(return_value=("t", MagicMock()))), patch.object(
            images_bot, "safe_edit_text", AsyncMock()
        ):
            await images_bot.shop_images(callback, MagicMock(), MagicMock(), MagicMock(), is_reseller_bot=True)
        self.assertEqual(save.await_args.args[1], images_bot.Actor("r", SHOP_B))
        self.assertIsNone(save.await_args.args[3])

    def test_owner_screen_is_behind_the_owner_gate(self) -> None:
        create_isolated_dispatcher(self)
        for observer in (images_bot.owner_router.callback_query, images_bot.owner_router.message):
            names = {type(m).__name__ for m in observer.middleware}
            self.assertIn("_RequireBotOwnerPrincipal", names)


if __name__ == "__main__":
    unittest.main()
