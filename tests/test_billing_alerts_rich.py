"""PAYG and credit alerts reach the reseller and their owner as rich cards, the HTML card where refused."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InputRichBlockParagraph, InputRichBlockTable

from app.services import billing_alerts
from app.services.billing_alerts import (
    BILLING_SCREEN_CALLBACK,
    TickIssue,
    notify_credit_use,
    notify_low_balance,
    notify_statement,
    report_tick_issue,
)

RESELLER_USER = 41
RESELLER_CHAT = 4100
OWNER_CHAT = 9001


def _rows(rich) -> dict[str, str]:
    (table,) = [block for block in rich.blocks if isinstance(block, InputRichBlockTable)]
    cells = {}
    for label, value in table.cells:
        text = value.text if isinstance(value.text, str) else getattr(value.text, "text", None)
        if text is None:  # a copyable value is a copy button labelled with the value
            text = value.text.button.text
        cells[str(label.text).replace(" ", " ")] = text
    return cells


def _notes(rich) -> list[str]:
    return [str(block.text).strip("‏") for block in rich.blocks if isinstance(block, InputRichBlockParagraph)]


class BillingAlertCardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.profile = SimpleNamespace(user_id=RESELLER_USER, pg_admin_username="<b>shop7</b>", web_username=None)
        self.sent: list[dict] = []

        async def fake_send(_session, shop_user_id, chat_ids, text, *, markup=None, rich=None) -> None:
            self.sent.append({"shop": shop_user_id, "chats": list(chat_ids), "text": text, "markup": markup, "rich": rich})

        session = MagicMock()
        session.get = AsyncMock(return_value=SimpleNamespace(telegram_id=RESELLER_CHAT))
        self.session = session
        for target, value in (
            ("_send", fake_send),
            ("_owner_recipients", AsyncMock(return_value=(None, [OWNER_CHAT]))),
            ("_claim_issue", AsyncMock(return_value=True)),
        ):
            active = patch.object(billing_alerts, target, value)
            active.start()
            self.addCleanup(active.stop)

    def _to(self, chat: int) -> dict:
        (item,) = [item for item in self.sent if item["chats"] == [chat]]
        return item

    async def test_low_balance_says_the_balance_and_the_warning_level_to_both(self) -> None:
        await notify_low_balance(self.session, self.profile, 50_000, 40_000)
        reseller, owner = self._to(RESELLER_CHAT), self._to(OWNER_CHAT)
        self.assertIn("۴۰٬۰۰۰", _rows(reseller["rich"])["💰 موجودی فعلی"].replace(",", "٬"))
        self.assertNotIn("🤝 نماینده", _rows(reseller["rich"]), "the reseller is not told their own name")
        self.assertEqual(reseller["markup"].inline_keyboard[0][0].callback_data, BILLING_SCREEN_CALLBACK)
        self.assertIn("<b>shop7</b>", _rows(owner["rich"])["🤝 نماینده"])
        self.assertIn("&lt;b&gt;shop7&lt;/b&gt;", owner["text"])
        self.assertNotIn("<b>shop7", owner["text"])

    async def test_credit_use_shows_used_and_limit(self) -> None:
        await notify_credit_use(self.session, self.profile, level=80, used=800_000, limit=1_000_000)
        rows = _rows(self._to(OWNER_CHAT)["rich"])
        self.assertEqual(set(rows), {"🤝 نماینده", "📊 استفاده‌شده", "💳 سقف اعتبار"})
        self.assertIn("٪", self._to(OWNER_CHAT)["rich"].blocks[0].text)

    async def test_a_statement_step_keeps_its_due_date_as_written_and_says_what_it_means(self) -> None:
        await notify_statement(self.session, self.profile, notice=3, amount_due=120_000, due_text="1405/02/10")
        rich = self._to(RESELLER_CHAT)["rich"]
        self.assertIn("1405/02/10", _rows(rich)["📅 سررسید"])
        self.assertEqual(_notes(rich), ["به دلیل بدهی سررسیدگذشته."])
        self.assertIn("⛔️ ساخت کاربر تازه بسته شد", self._to(RESELLER_CHAT)["text"])

    async def test_an_unknown_statement_step_sends_nothing(self) -> None:
        await notify_statement(self.session, self.profile, notice=99, amount_due=1, due_text="x")
        self.assertEqual(self.sent, [])

    async def test_a_billing_problem_names_the_reseller_and_the_problem(self) -> None:
        await report_tick_issue(self.session, self.profile, TickIssue.NO_ADMIN)
        owner = self._to(OWNER_CHAT)
        self.assertIn("<b>shop7</b>", _rows(owner["rich"])["🤝 نماینده"])
        self.assertTrue(_notes(owner["rich"])[0].startswith("هیچ ادمین پاسارگاردی"))


class BillingSendTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_rich_card_and_its_text_go_through_the_shops_own_bot(self) -> None:
        shop_bot = MagicMock(session=SimpleNamespace(close=AsyncMock()))
        send = AsyncMock(return_value=1)
        rich = MagicMock()
        with patch("app.services.reseller_bots.open_notify_bot_for_reseller", AsyncMock(return_value=(shop_bot, True))), \
                patch("app.services.notifications._send_to_chats", send):
            await billing_alerts._send(MagicMock(), 5, [7], "text", rich=rich)
        self.assertIs(send.await_args.args[0], shop_bot)
        self.assertIs(send.await_args.kwargs["rich"], rich)
        shop_bot.session.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
