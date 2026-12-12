"""Connection facts on the service: the customer's cards, the staff card, the Mini App payload, escaping."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from aiogram.types import InputRichBlockDetails

from app.api.miniapp_pages import _serialize_service, _unavailable_service_row
from app.services.bot_user_admin import ServiceSnapshot, snapshot_telegram_lines
from app.services.formatting import service_card
from app.services.service_card_rich import build_service_card_rich
from app.services.service_connection_info import (
    client_label,
    connection_lines_html,
    connection_payload,
    SUB_NOT_FETCHED_LABEL,
    connection_rows,
    with_first_connection,
)
from app.services.user_services_rich import service_snapshot_rich

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
HOSTILE = "<b>evil</b>"
PANEL = {
    "username": "svc1",
    "status": "active",
    "used_traffic": 10,
    "data_limit": 100,
    "expire": 0,
    "online_at": "2026-12-11T10:00:00",
    "sub_updated_at": "2026-12-09T12:00:00",
    "sub_last_user_agent": "v2rayNG/1.8.19",
}
FIRST = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def labels(rows) -> list[str]:
    return [row.label for row in rows]


class ClientLabelTests(unittest.TestCase):
    def test_known_apps_get_their_name(self) -> None:
        self.assertEqual(client_label("v2rayNG/1.8.19"), "v2rayNG")
        self.assertEqual(client_label("v2rayN/6.42"), "v2rayN")
        self.assertEqual(client_label("HiddifyNext/2.5.7 (android)"), "Hiddify")
        self.assertEqual(client_label("ClashMetaForAndroid/2.10 mihomo"), "Clash Meta")
        self.assertEqual(client_label("Shadowrocket/2070 CFNetwork"), "Shadowrocket")

    def test_unknown_text_is_cleaned_and_cut(self) -> None:
        self.assertEqual(client_label("Some\nApp\x00 1.0"), "Some App 1.0")
        self.assertEqual(len(client_label("x" * 300)), 40)
        self.assertIsNone(client_label(None))
        self.assertIsNone(client_label(12))


class ConnectionRowsTests(unittest.TestCase):
    def test_every_reported_fact_becomes_a_row(self) -> None:
        rows = connection_rows({**PANEL, "first_connected_at": FIRST}, now=NOW)
        self.assertEqual(labels(rows), ["آخرین اتصال", "آخرین آپدیت اشتراک", "برنامه", "اولین اتصال"])
        self.assertIn("ساعت پیش", rows[0].value)
        self.assertEqual(rows[2].value, "v2rayNG")

    def test_a_service_that_never_connected_says_so(self) -> None:
        rows = connection_rows({"status": "on_hold", "online_at": None}, now=NOW)
        self.assertEqual([(row.label, row.value) for row in rows], [("آخرین اتصال", "هنوز وصل نشده")])

    def test_a_panel_that_did_not_answer_gives_no_rows(self) -> None:
        self.assertEqual(connection_rows({"error": "upstream_unavailable", "online_at": "2026-12-11T10:00:00"}), [])
        self.assertEqual(connection_rows(None), [])

    def test_the_client_name_is_escaped_in_telegram_html(self) -> None:
        lines = connection_lines_html(connection_rows({"sub_last_user_agent": HOSTILE}, now=NOW))
        self.assertNotIn(HOSTILE, "".join(lines))
        self.assertIn("&lt;b&gt;evil&lt;/b&gt;", "".join(lines))

    def test_the_first_connection_comes_from_the_stored_column(self) -> None:
        info = with_first_connection(dict(PANEL), SimpleNamespace(first_connected_at=FIRST))
        self.assertIn("اولین اتصال", labels(connection_rows(info, now=NOW)))
        self.assertEqual(with_first_connection(PANEL, SimpleNamespace(first_connected_at=None)), PANEL)


class CustomerCardTests(unittest.TestCase):
    def test_the_text_card_shows_the_connection_rows_instead_of_the_plain_last_online(self) -> None:
        card = service_card(PANEL, connection_lines=connection_lines_html(connection_rows(PANEL, now=NOW)))
        self.assertIn("آخرین آپدیت اشتراک", card)
        self.assertIn("v2rayNG", card)
        self.assertNotIn("آخرین آنلاین", card)

    def test_the_text_card_without_rows_keeps_the_old_last_online(self) -> None:
        self.assertIn("آخرین آنلاین", service_card(PANEL))

    def test_the_rich_card_folds_the_connection_rows_into_the_details(self) -> None:
        rich = build_service_card_rich({**PANEL, "first_connected_at": FIRST}, ui={})
        details = [block for block in rich.blocks if isinstance(block, InputRichBlockDetails)]
        self.assertEqual(len(details), 1)
        texts = [str(block.text) for block in details[0].blocks]
        self.assertEqual(len(texts), 4)
        self.assertTrue(any("v2rayNG" in t for t in texts))

    def test_the_rich_card_uses_the_shops_label(self) -> None:
        rich = build_service_card_rich(PANEL, ui={"service_card_label_client": "اپ"})
        details = next(block for block in rich.blocks if isinstance(block, InputRichBlockDetails))
        self.assertTrue(any(str(block.text).startswith("اپ") for block in details.blocks))


class StaffCardTests(unittest.TestCase):
    def snapshot(self, pg: dict | None) -> ServiceSnapshot:
        service = SimpleNamespace(id=7, plan=None, pg_username="svc1", first_connected_at=FIRST,
                                  display_name=None, customer_name=None)
        return ServiceSnapshot(
            service=service, pg=pg, status_fa="فعال", used_text="0", limit_text="1", volume_text="0 / 1",
            remain_gb_text="1", days_left=3, expire_text="—", subscription_url=None,
        )

    def test_the_owner_sees_the_connection_rows_on_the_service_card(self) -> None:
        text = snapshot_telegram_lines(self.snapshot({**PANEL, "sub_last_user_agent": HOSTILE}))
        self.assertIn("آخرین اتصال", text)
        self.assertIn("اولین اتصال", text)
        self.assertNotIn(HOSTILE, text)

    def test_the_list_view_stays_compact(self) -> None:
        self.assertNotIn("آخرین اتصال", snapshot_telegram_lines(self.snapshot(PANEL), with_link=False))

    def test_a_service_without_panel_answer_has_no_connection_rows(self) -> None:
        self.assertEqual(self.snapshot(None).connection, [])

    def test_the_rich_staff_card_lists_the_rows(self) -> None:
        rich = service_snapshot_rich(self.snapshot(PANEL))
        self.assertIn("آخرین آپدیت اشتراک", str(rich.blocks))

    def test_staff_see_that_a_link_was_never_fetched(self) -> None:
        never = {**PANEL, "online_at": None, "sub_updated_at": None, "sub_last_user_agent": None}
        rows = {row.label: row.value for row in self.snapshot(never).connection}
        self.assertEqual(rows["آخرین آپدیت اشتراک"], SUB_NOT_FETCHED_LABEL)
        self.assertIn(SUB_NOT_FETCHED_LABEL, snapshot_telegram_lines(self.snapshot(never)))
        self.assertIn(SUB_NOT_FETCHED_LABEL, str(service_snapshot_rich(self.snapshot(never)).blocks))

    def test_customers_and_panels_without_the_field_get_no_unfetched_row(self) -> None:
        never = {**PANEL, "sub_updated_at": None}
        self.assertNotIn("آخرین آپدیت اشتراک", labels(connection_rows(never, now=NOW)))
        without_field = {key: value for key, value in PANEL.items() if key != "sub_updated_at"}
        self.assertNotIn("آخرین آپدیت اشتراک", labels(connection_rows(without_field, now=NOW, show_unfetched=True)))

    def test_the_username_label_breaks_between_words_on_a_narrow_screen(self) -> None:
        # Telegram wraps the narrow label column; a label joined by a non-joiner broke mid-word.
        rich = str(service_snapshot_rich(self.snapshot(PANEL)).blocks)
        self.assertIn("نام کاربری", rich)
        self.assertNotIn("نام\u200cکاربری", rich)


class MiniAppPayloadTests(unittest.TestCase):
    def service(self) -> SimpleNamespace:
        return SimpleNamespace(id=3, pg_username="svc1", subscription_url="", plan_id=None, display_name=None,
                               alerts_muted=False, is_cancelled=False, cancellation_pending=False,
                               first_connected_at=FIRST)

    def test_the_payload_carries_the_connection_fields(self) -> None:
        row = _serialize_service(self.service(), dict(PANEL))
        self.assertEqual(row["client_app"], "v2rayNG")
        self.assertTrue(row["sub_updated_at"].startswith("2026-12-09T12:00:00"))
        self.assertEqual(row["first_connected_at"], FIRST.isoformat())

    def test_a_failed_read_and_the_fallback_row_carry_none(self) -> None:
        self.assertEqual(connection_payload({"error": "upstream_unavailable"})["client_app"], None)
        row = _unavailable_service_row(self.service())
        self.assertIsNone(row["client_app"])
        self.assertIsNone(row["first_connected_at"])


if __name__ == "__main__":
    unittest.main()
