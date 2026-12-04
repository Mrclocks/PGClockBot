"""The QR size setting: large keeps today's picture, medium and small draw a smaller code in the same picture."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops

from app.services.bot_setting_values import SELECT_OPTIONS, next_select_value
from app.services.qrcode_gen import (
    QR_SIZE_CHOICES,
    QR_SIZE_KEY,
    make_shop_qr,
    make_subscription_qr,
    qr_size_value,
)
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS
from tests.test_tools_area import ToolsAreaHarness
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION

URL = "https://p.example:8000/sub/tok123"


def _image(buf) -> Image.Image:
    return Image.open(buf).convert("RGB")


def _dark_box_width(image: Image.Image) -> int:
    """Width of the area holding black modules (the code itself, without its white margin)."""
    mask = image.convert("L").point(lambda value: 255 if value < 60 else 0)
    left, _top, right, _bottom = mask.getbbox()
    return right - left


class QrSizeValueTests(unittest.TestCase):
    def test_unknown_or_missing_size_is_large(self):
        for raw in (None, "", "huge", "<b>", 3):
            self.assertEqual(qr_size_value(raw), "large")

    def test_known_sizes_are_kept(self):
        self.assertEqual(qr_size_value(" Medium "), "medium")
        self.assertEqual(qr_size_value("small"), "small")

    def test_default_setting_is_large(self):
        self.assertEqual(DEFAULT_SETTINGS[QR_SIZE_KEY], "large")


class QrSizeImageTests(unittest.TestCase):
    def test_sizes_share_the_picture_and_shrink_the_code(self):
        large = _image(make_subscription_qr(URL, size="large"))
        medium = _image(make_subscription_qr(URL, size="medium"))
        small = _image(make_subscription_qr(URL, size="small"))
        self.assertEqual(large.size, medium.size)
        self.assertEqual(large.size, small.size)
        self.assertGreater(_dark_box_width(large), _dark_box_width(medium))
        self.assertGreater(_dark_box_width(medium), _dark_box_width(small))

    def test_large_is_the_picture_before_the_setting(self):
        default = _image(make_subscription_qr(URL))
        large = _image(make_subscription_qr(URL, size="large"))
        self.assertEqual(default.tobytes(), large.tobytes())

    def test_smaller_code_on_a_background_shows_more_background(self):
        with tempfile.TemporaryDirectory() as folder:
            background = Path(folder) / "bg.png"
            Image.new("RGB", (64, 64), (200, 30, 30)).save(background)
            with patch("app.services.qrcode_gen.resolve_media_path", return_value=background):
                large = _image(make_subscription_qr(URL, background="bg.png", size="large"))
                small = _image(make_subscription_qr(URL, background="bg.png", size="small"))
        self.assertEqual(large.size, small.size)
        self.assertGreater(_red_share(small), _red_share(large))
        self.assertGreater(_dark_box_width(large), _dark_box_width(small))

    def test_unreadable_background_falls_back_to_the_plain_code(self):
        with tempfile.TemporaryDirectory() as folder:
            broken = Path(folder) / "bg.png"
            broken.write_bytes(b"not an image")
            with patch("app.services.qrcode_gen.resolve_media_path", return_value=broken):
                image = _image(make_subscription_qr(URL, background="bg.png", size="medium"))
        self.assertEqual(image.size, _image(make_subscription_qr(URL, size="medium")).size)

    def test_shop_qr_reads_the_size_from_the_settings(self):
        shop = _image(make_shop_qr(URL, {QR_SIZE_KEY: "small", "qr_background": ""}))
        small = _image(make_subscription_qr(URL, size="small"))
        self.assertEqual(shop.tobytes(), small.tobytes())

    def test_shop_qr_without_settings_is_large(self):
        self.assertEqual(
            _image(make_shop_qr(URL, None)).tobytes(), _image(make_subscription_qr(URL)).tobytes()
        )


class QrSizeSettingTests(unittest.TestCase):
    def test_web_field_offers_the_same_choices_as_the_bot(self):
        fields = {field[0]: field for field in SETTING_GROUPS["QR اشتراک"]}
        field = fields[QR_SIZE_KEY]
        self.assertEqual(field[2], "select")
        self.assertEqual(tuple(field[4]), QR_SIZE_CHOICES)
        self.assertEqual(SELECT_OPTIONS[QR_SIZE_KEY], QR_SIZE_CHOICES)

    def test_bot_cycles_through_every_size(self):
        self.assertEqual(next_select_value(QR_SIZE_KEY, "large"), "medium")
        self.assertEqual(next_select_value(QR_SIZE_KEY, "medium"), "small")
        self.assertEqual(next_select_value(QR_SIZE_KEY, "small"), "large")


def _red_share(image: Image.Image) -> float:
    red, green, blue = image.split()
    mask = ImageChops.multiply(
        ImageChops.multiply(red.point(lambda v: 255 if v > 150 else 0), green.point(lambda v: 255 if v < 90 else 0)),
        blue.point(lambda v: 255 if v < 90 else 0),
    )
    return mask.histogram()[255] / (image.size[0] * image.size[1])



class QrSizeWebFieldTests(ToolsAreaHarness):
    async def test_owner_and_shop_qr_pages_offer_the_size_with_large_selected(self) -> None:
        await self.grant_shop("dashboard", "shop_settings")
        for base, session in (("/settings", OWNER_SESSION), ("/shop-settings", SHOP_SESSION)):
            with self.subTest(base=base):
                page = await self.get(session, f"{base}?tab=qr")
                self.assertEqual(page.status_code, 200)
                select = re.search(r'<select name="s_qr_size"[^>]*>(.*?)</select>', page.text, re.S)
                self.assertIsNotNone(select)
                options = re.findall(r'<option value="(\w+)"\s*(selected)?\s*>', select.group(1))
                self.assertEqual(options, [("large", "selected"), ("medium", ""), ("small", "")])


if __name__ == "__main__":
    unittest.main()
