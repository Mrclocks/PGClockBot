"""Values a reader copies (ids, usernames, links, addresses) stay copyable inside rich messages."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from aiogram.methods import SendRichMessage
from aiogram.types import InputRichBlockParagraph, InputRichBlockTable, RichTextButton, RichTextCode

from app.services.notifications import _buyer_rows, _crypto_quote_rows
from app.services.rich_report import (
    COPY_TEXT_LIMIT,
    LTR_ISOLATE,
    POP_ISOLATE,
    Verbatim,
    copyable_rich,
    edge_aligned_table,
    key_value_table,
)
from app.services.service_card_rich import build_service_card_rich
from app.services.staff_notice_card import NoticeCard, NoticeRow
from app.services.trial_notify import trial_claimed_card

WALLET = "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"


def _row_values(table: InputRichBlockTable) -> dict[str, object]:
    return {str(row[0].text).replace(" ", " "): row[1].text for row in table.cells}


class CopyableRichTests(unittest.TestCase):
    def test_a_copyable_value_is_a_button_that_copies_it(self) -> None:
        piece = copyable_rich("123456789")
        self.assertIsInstance(piece, RichTextButton)
        self.assertEqual(piece.button.text, "123456789")
        self.assertEqual(piece.button.copy_text.text, "123456789")

    def test_layout_marks_are_shown_but_not_copied(self) -> None:
        piece = copyable_rich(f"‎{LTR_ISOLATE}@ali_99{POP_ISOLATE}")
        self.assertEqual(piece.button.copy_text.text, "@ali_99")

    def test_a_value_too_long_to_copy_stays_code(self) -> None:
        long_value = "a" * (COPY_TEXT_LIMIT + 1)
        self.assertEqual(copyable_rich(long_value), RichTextCode(text=long_value))

    def test_code_table_values_are_copy_buttons_and_plain_values_are_not(self) -> None:
        table = key_value_table([("id", Verbatim("42", code=True)), ("name", Verbatim("Ali"))])
        values = _row_values(table)
        self.assertEqual(values["id"].button.copy_text.text, "42")
        self.assertEqual(values["name"], "Ali")

    def test_edge_aligned_values_copy_without_bidi_marks(self) -> None:
        table = edge_aligned_table([("user", Verbatim("@ali_99", code=True, ltr=True))])
        self.assertEqual(_row_values(table)["user"].button.copy_text.text, "@ali_99")

    def test_hostile_text_in_a_copy_button_stays_plain_text(self) -> None:
        hostile = "<b>x</b>&"
        piece = copyable_rich(hostile)
        self.assertEqual((piece.button.text, piece.button.copy_text.text), (hostile, hostile))

    def test_a_notice_with_copy_buttons_is_a_valid_rich_message(self) -> None:
        card = NoticeCard("title", [NoticeRow("🆔", "آیدی", "123", code=True, ltr=True)])
        SendRichMessage(chat_id=1, rich_message=card.rich())


class CopyableRowsTests(unittest.TestCase):
    def test_buyer_username_and_id_are_copyable(self) -> None:
        user = SimpleNamespace(full_name="Ali", username="ali_99", telegram_id=987654321)
        rows = {row.label: row for row in _buyer_rows(user)}
        self.assertTrue(rows["یوزرنیم"].code)
        self.assertTrue(rows["آیدی"].code)
        self.assertFalse(rows["کاربر"].code)

    def test_buyer_without_name_has_a_copyable_username(self) -> None:
        user = SimpleNamespace(full_name="", username="ali_99", telegram_id=None)
        (row,) = _buyer_rows(user)
        self.assertEqual((row.value, row.code), ("@ali_99", True))

    def test_crypto_review_shows_the_full_wallet_address_as_copyable(self) -> None:
        payment = SimpleNamespace(
            crypto_address=WALLET, crypto_asset="USDT", crypto_network="TRC20", crypto_amount_micro=None
        )
        rows = {row.label: row for row in _crypto_quote_rows(payment)}
        self.assertEqual((rows["آدرس ولت"].value, rows["آدرس ولت"].code), (WALLET, True))

    def test_trial_notice_username_is_copyable(self) -> None:
        user = SimpleNamespace(full_name="Ali", username="ali_99", telegram_id=987654321)
        card = trial_claimed_card(user=user, plan_name="Trial", order_id=5)
        rows = {row.label: row for row in card.rows}
        self.assertTrue(rows["یوزرنیم"].code)
        self.assertTrue(rows["آیدی تلگرام"].code)

    def test_service_card_username_is_a_copy_button(self) -> None:
        rich = build_service_card_rich({"username": "svc_01", "status": "active"}, ui={})
        assert rich is not None
        (line,) = [b for b in rich.blocks if isinstance(b, InputRichBlockParagraph)][:1]
        (button,) = [piece for piece in line.text if isinstance(piece, RichTextButton)]
        self.assertEqual(button.button.copy_text.text, "svc_01")


if __name__ == "__main__":
    unittest.main()
