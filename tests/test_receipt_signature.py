"""The visual signature tells copies of one receipt from two receipts of the same bank and amount."""

from __future__ import annotations

import io
import itertools
import unittest

from PIL import Image, ImageDraw

from app.services.receipt_signature import looks_same, signature_of

SIZE = (1080, 1900)
THEMES = (((255, 255, 255), (30, 30, 30), (0, 120, 90)), ((18, 20, 30), (230, 230, 230), (240, 170, 20)))


def receipt(theme: int, tracking: str, time: str) -> Image.Image:
    back, ink, accent = THEMES[theme]
    image = Image.new("RGB", SIZE, back)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, SIZE[0], 260), fill=accent)
    draw.ellipse((440, 320, 640, 520), fill=accent)
    lines = (("Amount", "2,500,000"), ("Date", time), ("To card", "6037-99**-1234"), ("To", "ALI REZAEI"),
             ("Tracking", tracking), ("Reference", tracking * 2))
    for index, (label, value) in enumerate(lines):
        top = 720 + index * 150
        draw.text((80, top), label, fill=ink, font_size=44)
        draw.text((480, top), value, fill=ink, font_size=44)
        draw.line((60, top + 90, SIZE[0] - 60, top + 90), fill=accent)
    return image


def saved(image: Image.Image, quality: int = 90, size: tuple[int, int] | None = None) -> bytes:
    data = io.BytesIO()
    (image.resize(size) if size else image).save(data, "JPEG", quality=quality)
    return data.getvalue()


class SignatureTests(unittest.TestCase):
    def test_a_recompressed_or_smaller_copy_looks_the_same(self) -> None:
        for theme in range(len(THEMES)):
            image = receipt(theme, "483920", "1405/09/25 14:21")
            original = signature_of(saved(image))
            for name, copy in (("low quality", saved(image, 40)), ("telegram", saved(image, 80, (728, 1280))),
                               ("small", saved(image, 70, (450, 800)))):
                with self.subTest(theme=theme, copy=name):
                    self.assertTrue(looks_same(original, signature_of(copy)))

    def test_two_receipts_of_the_same_bank_and_amount_do_not_look_the_same(self) -> None:
        details = (("483920", "1405/09/25 14:21"), ("905117", "1405/09/25 18:47"), ("226834", "1405/09/11 10:05"))
        for theme in range(len(THEMES)):
            signatures = [signature_of(saved(receipt(theme, *detail))) for detail in details]
            for first, second in itertools.combinations(signatures, 2):
                self.assertFalse(looks_same(first, second))

    def test_a_blank_or_broken_image_has_no_signature(self) -> None:
        self.assertIsNone(signature_of(saved(Image.new("RGB", (400, 400), "white"))))
        self.assertIsNone(signature_of(b"not an image"))
        self.assertFalse(looks_same(None, None))


if __name__ == "__main__":
    unittest.main()
