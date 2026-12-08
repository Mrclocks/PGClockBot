"""v6.2.6 — plan audience + addon packs strip extras; catalog gated."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEYBOARDS = (ROOT / "app/bot/reply_keyboards.py").read_text(encoding="utf-8")
RESELLER_BOT = (ROOT / "app/bot/handlers/reseller.py").read_text(encoding="utf-8")


class PlanAudienceAddonUxTests(unittest.TestCase):
    def test_bot_menu_fail_closed_for_addons(self):
        block = KEYBOARDS[
            KEYBOARDS.find("def _reseller_capacity_entries") : KEYBOARDS.find(
                "def _reseller_submenu_entries"
            )
        ]
        self.assertIn("is_subscription_plan", block)
        self.assertIn('entries.append(("res_addon_packs"', block)
        except_tail = block[block.rfind("except Exception:") :]
        self.assertIn("Fail closed", except_tail)
        self.assertNotIn('entries.append(("res_addon_packs"', except_tail)
        submenu = KEYBOARDS[
            KEYBOARDS.find("def _reseller_submenu_entries") : KEYBOARDS.find(
                "def reseller_hub_main_keyboard"
            )
        ]
        self.assertIn("_reseller_capacity_entries", submenu)

    def test_res_addons_requires_subscription_plan(self):
        fn = RESELLER_BOT[
            RESELLER_BOT.find("async def res_addons") : RESELLER_BOT.find(
                "async def res_addon_buy"
            )
        ]
        self.assertIn("is_subscription_plan", fn)
        self.assertIn("اشتراک فعال", fn)
        buy = RESELLER_BOT[RESELLER_BOT.find("async def res_addon_buy") :]
        self.assertIn("is_addon_plan", buy)
        self.assertIn("is_subscription_plan", buy)


if __name__ == "__main__":
    unittest.main()
