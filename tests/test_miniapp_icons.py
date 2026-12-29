"""The Mini App draws a thing with the web panel's icon, and a shortcut with the panel's colour too."""

from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from app.services.home_shortcuts import available_shortcuts

ROOT = Path(__file__).resolve().parents[1]
OWNER = {"id": 1, "role": "admin", "is_owner": True}
# The Mini App's name of an icon, and the panel's.
SAME = {name: name for name in (
    "home", "shop", "card", "download", "lock", "gift", "wallet", "users", "receipt", "help", "megaphone", "tag", "copy",
    "share", "qr", "send", "pause", "play", "key", "trash", "external", "phone", "reseller", "loyalty", "telegram",
    "server", "bot", "monitor", "unlock",
)} | {"account": "user", "timer": "trial", "pencil": "plan-edit", "shield": "shield-check", "chat": "message", "bell": "inbox"}


def _drawing(html: str) -> str:
    found = re.search(r"<svg[^>]*>(.*?)</svg>", html, re.S)
    return found[1].strip() if found else ""


class MiniAppIconTests(unittest.TestCase):
    def setUp(self) -> None:
        self.panel = Environment(loader=FileSystemLoader(ROOT / "app/web/templates"), autoescape=True).get_template("_icons.html").module
        self.offered = available_shortcuts(OWNER)
        asked = json.dumps({"icons": list(SAME), "shortcuts": [shortcut.key for shortcut in self.offered]})
        done = subprocess.run(
            ["node", str(ROOT / "tests/miniapp_icons.cjs"), asked], capture_output=True, text=True, check=True, timeout=30
        )
        self.mini = json.loads(done.stdout)

    def test_the_same_thing_has_the_same_drawing(self) -> None:
        for mini, panel in SAME.items():
            with self.subTest(icon=mini):
                self.assertEqual(_drawing(self.mini["icons"][mini]), _drawing(str(self.panel.icon(panel))))

    def test_a_shortcut_has_the_icon_and_the_colour_of_the_panels_window(self) -> None:
        self.assertGreater(len(self.offered), 5)
        for shortcut in self.offered:
            with self.subTest(shortcut=shortcut.key):
                mini, panel = self.mini["shortcuts"][shortcut.key], str(self.panel.icon_tile(shortcut.icon))
                self.assertEqual(_drawing(mini), _drawing(panel))
                self.assertEqual(re.search(r"is-(\w+)", mini)[1], re.search(r"tile--(\w+)", panel)[1])


if __name__ == "__main__":
    unittest.main()
