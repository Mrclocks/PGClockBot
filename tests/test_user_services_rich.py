"""A customer's services on the admin and shop screens are drawn as rich messages."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from aiogram.types import InputRichBlockButtons, InputRichBlockFooter

from app.services.bot_user_admin import ServiceSnapshot
from app.services.user_services_rich import service_snapshot_rich, user_services_rich


def _snap(service_id: int, *, username: str = "ali_99", url: str | None = "https://sub.example/abc",
          error: str | None = None) -> ServiceSnapshot:
    svc = SimpleNamespace(id=service_id, pg_username=username, plan=SimpleNamespace(name="ماهانه ۵۰ گیگ"))
    return ServiceSnapshot(
        service=svc,
        pg={"status": "active"},
        status_fa="فعال",
        used_text="10 گیگ",
        limit_text="50 گیگ",
        volume_text="10 / 50 گیگ",
        remain_gb_text="40 گیگ",
        days_left=12,
        expire_text="2026/12/20",
        subscription_url=url,
        error=error,
    )


def _dump(rich) -> str:
    return rich.model_dump_json()


def _copy_buttons(rich) -> list:
    return [b for block in rich.blocks if isinstance(block, InputRichBlockButtons) for b in block.buttons if b.copy_text]


class UserServicesListRichTests(unittest.TestCase):
    def test_each_service_is_listed_under_its_own_heading(self) -> None:
        rich = user_services_rich(7, [_snap(1, username="first"), _snap(2, username="second")], subject="کاربر")
        dumped = _dump(rich)
        self.assertIn("سرویس‌های کاربر #۷", dumped)
        self.assertIn("سرویس #۱", dumped)
        self.assertIn("سرویس #۲", dumped)
        self.assertIn("first", dumped)
        self.assertIn("second", dumped)
        self.assertIn("ماهانه ۵۰ گیگ", dumped)
        self.assertTrue(rich.is_rtl)

    def test_list_leaves_out_links_and_copy_buttons(self) -> None:
        rich = user_services_rich(7, [_snap(1), _snap(2)], subject="کاربر")
        self.assertNotIn("sub.example", _dump(rich))
        self.assertEqual(_copy_buttons(rich), [])

    def test_the_page_line_closes_the_list_as_its_footer(self) -> None:
        rich = user_services_rich(7, [_snap(1)], subject="مشتری", footer="صفحه ۲ از ۳")
        footers = [b for b in rich.blocks if isinstance(b, InputRichBlockFooter)]
        self.assertEqual(len(footers), 1)
        self.assertIn("صفحه ۲ از ۳", str(footers[0].text))

    def test_a_single_page_has_no_footer(self) -> None:
        rich = user_services_rich(7, [_snap(1)], subject="مشتری")
        self.assertEqual([b for b in rich.blocks if isinstance(b, InputRichBlockFooter)], [])

    def test_panel_error_is_shown(self) -> None:
        rich = user_services_rich(7, [_snap(1, error="سرویس به پاسارگارد وصل نیست")], subject="کاربر")
        self.assertIn("سرویس به پاسارگارد وصل نیست", _dump(rich))

    def test_hostile_username_is_plain_text(self) -> None:
        rich = user_services_rich(7, [_snap(1, username="<b>x</b>")], subject="کاربر")
        self.assertIn("<b>x</b>", _dump(rich))
        self.assertTrue(rich.skip_entity_detection)


class SingleServiceRichTests(unittest.TestCase):
    def test_username_and_link_get_blue_copy_buttons(self) -> None:
        rich = service_snapshot_rich(_snap(5, username="ali_99", url="https://sub.example/abc"))
        copies = {b.copy_text.text: b.style for b in _copy_buttons(rich)}
        self.assertEqual(copies, {"ali_99": "primary", "https://sub.example/abc": "primary"})

    def test_notice_leads_the_card(self) -> None:
        rich = service_snapshot_rich(_snap(5), notice="✅ تمدید انجام شد")
        self.assertIn("✅ تمدید انجام شد", _dump(rich))

    def test_missing_link_has_no_link_row(self) -> None:
        rich = service_snapshot_rich(_snap(5, url=None))
        self.assertEqual([b.copy_text.text for b in _copy_buttons(rich)], ["ali_99"])


if __name__ == "__main__":
    unittest.main()
