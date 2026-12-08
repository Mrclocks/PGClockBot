"""Values a reader copies get a copy button inside the rich card, since code text is not copied on every app."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from aiogram.methods import SendRichMessage
from aiogram.types import InputRichBlockButtons, InputRichBlockTable

from app.services.club_rich import discounts_rich
from app.services.notifications import _buyer_rows, _crypto_quote_rows
from app.services.rich_report import (
    COPY_BUTTONS_PER_ROW,
    COPY_TEXT_LIMIT,
    CopyItem,
    RichSection,
    Verbatim,
    build_rich_report,
    copy_button_rows,
    plain_label,
)
from app.services.service_card_rich import build_service_card_rich
from app.services.staff_notice_card import NoticeCard, NoticeRow
from app.services.trial_notify import trial_claimed_card

WALLET = "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"


def _copies(rich) -> dict[str, str]:
    """Button text → copied text, for every copy button in the card."""
    rows = [block for block in rich.blocks if isinstance(block, InputRichBlockButtons)]
    return {b.text: b.copy_text.text for row in rows for b in row.buttons if b.copy_text}


class CopyButtonRowsTests(unittest.TestCase):
    def test_each_value_gets_a_button_that_copies_it(self) -> None:
        (row,) = copy_button_rows([CopyItem("آیدی تلگرام", "123"), CopyItem("یوزرنیم", "@ali_99")])
        self.assertEqual(
            [(b.text, b.copy_text.text) for b in row.buttons],
            [("📋 کپی آیدی تلگرام", "123"), ("📋 کپی یوزرنیم", "@ali_99")],
        )

    def test_every_copy_button_is_blue(self) -> None:
        rows = copy_button_rows([CopyItem(f"v{i}", f"value-{i}") for i in range(COPY_BUTTONS_PER_ROW + 1)])
        self.assertEqual({b.style for row in rows for b in row.buttons}, {"primary"})

    def test_buttons_wrap_into_rows(self) -> None:
        items = [CopyItem(f"v{i}", f"value-{i}") for i in range(COPY_BUTTONS_PER_ROW + 1)]
        rows = copy_button_rows(items)
        self.assertEqual([len(row.buttons) for row in rows], [COPY_BUTTONS_PER_ROW, 1])

    def test_empty_repeated_and_too_long_values_get_no_button(self) -> None:
        items = [
            CopyItem("a", ""),
            CopyItem("b", "—"),
            CopyItem("c", "x" * (COPY_TEXT_LIMIT + 1)),
            CopyItem("d", "same"),
            CopyItem("e", "same"),
        ]
        (row,) = copy_button_rows(items)
        self.assertEqual([b.text for b in row.buttons], ["📋 کپی d"])

    def test_nothing_to_copy_adds_no_row(self) -> None:
        self.assertEqual(copy_button_rows([]), [])

    def test_hostile_text_is_copied_as_written(self) -> None:
        (row,) = copy_button_rows([CopyItem("x", "<b>a</b>&")])
        self.assertEqual(row.buttons[0].copy_text.text, "<b>a</b>&")

    def test_the_label_drops_its_leading_emoji(self) -> None:
        self.assertEqual(plain_label("🆔 آیدی تلگرام"), "آیدی تلگرام")
        self.assertEqual(plain_label("کد"), "کد")


class CardCopyButtonTests(unittest.TestCase):
    def test_report_gives_code_values_a_button_and_keeps_them_as_code_in_the_table(self) -> None:
        rich = build_rich_report("t", [RichSection(rows=[
            ("🆔 آیدی تلگرام", Verbatim("42", code=True)),
            ("💎 پلن", Verbatim("Gold")),
        ])])
        self.assertEqual(_copies(rich), {"📋 کپی آیدی تلگرام": "42"})
        (table,) = [b for b in rich.blocks if isinstance(b, InputRichBlockTable)]
        self.assertEqual(table.cells[0][1].text.type, "code")
        SendRichMessage(chat_id=1, rich_message=rich)

    def test_discount_codes_are_told_apart_by_their_heading(self) -> None:
        def discount(percent: int, code: str) -> SimpleNamespace:
            return SimpleNamespace(percent=percent, code=code, min_purchase_toman=0,
                                   max_discount_toman=None, expires_at=None)

        copies = _copies(discounts_rich([discount(15, "A-1"), discount(20, "B-2")], "تومان"))
        self.assertEqual(sorted(copies.values()), ["A-1", "B-2"])
        self.assertEqual(len(copies), 2)

    def test_notice_card_copies_only_code_rows(self) -> None:
        card = NoticeCard("t", [
            NoticeRow("🆔", "آیدی", "123", code=True, ltr=True),
            NoticeRow("👤", "کاربر", "Ali", verbatim=True),
        ])
        self.assertEqual(_copies(card.rich()), {"📋 کپی آیدی": "123"})

    def test_buyer_username_and_id_are_copyable(self) -> None:
        user = SimpleNamespace(full_name="Ali", username="ali_99", telegram_id=987654321)
        copies = _copies(NoticeCard("t", _buyer_rows(user)).rich())
        self.assertEqual(copies, {"📋 کپی یوزرنیم": "@ali_99", "📋 کپی آیدی": "987654321"})

    def test_crypto_review_copies_the_full_wallet_address(self) -> None:
        payment = SimpleNamespace(
            crypto_address=WALLET, crypto_asset="USDT", crypto_network="TRC20", crypto_amount_micro=None
        )
        self.assertEqual(_copies(NoticeCard("t", _crypto_quote_rows(payment)).rich()), {"📋 کپی آدرس ولت": WALLET})

    def test_trial_notice_copies_username_and_id(self) -> None:
        user = SimpleNamespace(full_name="Ali", username="ali_99", telegram_id=987654321)
        copies = _copies(trial_claimed_card(user=user, plan_name="Trial", order_id=5).rich())
        self.assertEqual(copies, {"📋 کپی یوزرنیم": "@ali_99", "📋 کپی آیدی": "987654321"})

    def test_service_card_copies_the_service_name(self) -> None:
        rich = build_service_card_rich({"username": "svc_01", "status": "active"}, ui={})
        assert rich is not None
        self.assertEqual(_copies(rich), {"📋 کپی نام سرویس": "svc_01"})


if __name__ == "__main__":
    unittest.main()
