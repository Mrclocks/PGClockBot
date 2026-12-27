"""REAL browser E2E: a shop's Mini App colour tints every accent token, in both themes, the lucky wheel's included."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

ROOT = Path(__file__).resolve().parents[1]
SHEET = ROOT / "app" / "web" / "static" / "miniapp.css"
BLUE = "#2563eb"
# Tokens drawn in the accent: the wheel's slices, pointer, hub ring and glow use these, as do buttons and pills.
ACCENT_TOKENS = ("--accent", "--accent-soft", "--accent-line", "--link", "--sel-bg", "--sel-line")
PAGE = """<!doctype html><html lang="fa" dir="rtl" data-theme="{theme}"{style}><head><meta charset="utf-8" />
<link rel="stylesheet" href="{sheet}" /></head><body>{probes}</body></html>"""
PROBE = '<i id="p{index}" style="color: var({token})"></i>'
READ = "() => Array.from(document.querySelectorAll('i'), (el) => getComputedStyle(el).color)"


def _colours(page, theme: str, accent: str | None, tmp: Path) -> list[str]:
    probes = "".join(PROBE.format(index=i, token=token) for i, token in enumerate(ACCENT_TOKENS))
    style = f' style="--brand-custom: {accent}"' if accent else ""
    page_file = tmp / f"{theme}-{accent or 'default'}.html"
    page_file.write_text(PAGE.format(theme=theme, style=style, sheet=SHEET.as_uri(), probes=probes), encoding="utf-8")
    page.goto(page_file.as_uri())
    return page.evaluate(READ)


class BrandTintTests(unittest.TestCase):
    def test_every_accent_token_changes_with_the_shop_colour_in_both_themes(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                page = browser.new_page()
                found = {
                    theme: (_colours(page, theme, None, Path(tmp)), _colours(page, theme, BLUE, Path(tmp)))
                    for theme in ("dark", "light")
                }
            finally:
                browser.close()
        for theme, (default, branded) in found.items():
            for token, before, after in zip(ACCENT_TOKENS, default, branded, strict=True):
                with self.subTest(theme=theme, token=token):
                    self.assertNotEqual(before, after, f"{token} stays the default orange under a shop colour")

    def test_the_words_have_the_panels_inks(self) -> None:
        pairs = {"--ok": "--ok-text", "--warn": "--warn-fg", "--danger": "--destructive-fg", "--link": "--brand-fg", "--muted-fg": "--muted-fg"}
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                page = browser.new_page()
                for theme in ("dark", "light"):
                    inks = []
                    for sheet, tokens in ((SHEET, pairs), (SHEET.with_name("panel.css"), pairs.values())):
                        probes = "".join(PROBE.format(index=i, token=token) for i, token in enumerate(tokens))
                        page_file = Path(tmp) / f"{theme}-{sheet.stem}.html"
                        page_file.write_text(PAGE.format(theme=theme, style="", sheet=sheet.as_uri(), probes=probes), encoding="utf-8")
                        page.goto(page_file.as_uri())
                        inks.append(dict(zip(pairs, page.evaluate(READ), strict=True)))
                    with self.subTest(theme=theme):
                        self.assertEqual(inks[0], inks[1])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
