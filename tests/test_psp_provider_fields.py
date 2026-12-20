"""The bot asks each API gateway provider for the same fields the web form shows for it."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from app.services import psp_provider_fields as fields

ROOT = Path(__file__).resolve().parents[1]
BROWSER_TABLE = ROOT / "app" / "web" / "static" / "psp-fields.js"
DUMP = "const m = require(process.argv[1]); console.log(JSON.stringify({p: m.PROVIDERS, f: m.FIELD_PROVIDERS, n: m.NOTES}));"


@unittest.skipUnless(shutil.which("node"), "Node.js is required to load the web form's table")
class ProviderFieldTableTests(unittest.TestCase):
    def test_the_bot_and_the_web_form_use_the_same_table(self) -> None:
        result = subprocess.run(
            [shutil.which("node") or "node", "-e", DUMP, str(BROWSER_TABLE)],
            capture_output=True, text=True, check=True, timeout=30,
        )
        web = json.loads(result.stdout)
        self.assertEqual([list(pair) for pair in fields.PROVIDERS], web["p"])
        self.assertEqual({key: list(owners) for key, owners in fields.FIELD_PROVIDERS.items()}, web["f"])
        self.assertEqual(fields.NOTES, web["n"])


if __name__ == "__main__":
    unittest.main()
