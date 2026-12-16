"""A settings image is kept only when its bytes are the format its extension names."""

from __future__ import annotations

import unittest

from app.services.image_signatures import matches_image_extension

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 8
GIF = b"GIF89a" + b"\x00" * 6
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 "


class ImageSignatureTests(unittest.TestCase):
    def test_each_format_matches_its_own_extension(self) -> None:
        for ext, content in ((".png", PNG), (".jpg", JPEG), (".jpeg", JPEG), (".gif", GIF), (".webp", WEBP)):
            with self.subTest(ext=ext):
                self.assertTrue(matches_image_extension(ext, content))

    def test_extension_case_does_not_matter(self) -> None:
        self.assertTrue(matches_image_extension(".PNG", PNG))

    def test_html_or_script_renamed_to_an_image_is_refused(self) -> None:
        for content in (b"<html><script>alert(1)</script>", b"<svg onload=alert(1)>", b""):
            for ext in (".png", ".jpg", ".gif", ".webp"):
                with self.subTest(ext=ext, content=content[:8]):
                    self.assertFalse(matches_image_extension(ext, content))

    def test_a_real_image_under_another_extension_is_refused(self) -> None:
        self.assertFalse(matches_image_extension(".png", JPEG))
        self.assertFalse(matches_image_extension(".webp", b"RIFF\x10\x00\x00\x00WAVE"))

    def test_unknown_extension_is_refused(self) -> None:
        self.assertFalse(matches_image_extension(".svg", PNG))


if __name__ == "__main__":
    unittest.main()
