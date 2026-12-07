"""One rich message delivers a single subscription: the text, the QR, one table, then the link and the actions."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import (
    InputRichBlockButtons,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockTable,
    ReplyKeyboardMarkup,
    RichTextBold,
    RichTextCode,
    RichTextUrl,
)

from app.services.rich_report import COPY_TEXT_LIMIT
from app.services.delivery_card import (
    GUIDES_FROM_DELIVERY_CALLBACK,
    LINK_HEADING,
    LINK_HEADING_WITH_COPY,
    RTL_MARK,
    SERVICE_NAME_LABEL,
    DeliveryCard,
    PurchaseRecord,
    build_delivery_rich,
    delivery_rows,
    mentions_number,
    service_summary,
    validity_text,
    volume_text,
)
from app.services.rich_report import LTR_ISOLATE, LTR_MARK, POP_ISOLATE, RTL_ISOLATE, Verbatim

GIB = 1024**3
SUB_URL = "https://p.example:8000/sub/tok123"
QR_PNG = b"\x89PNG-fake"


def _card(**overrides) -> DeliveryCard:
    values = {
        "title": "✅ سرویس آماده است",
        "sub_url": SUB_URL,
        "body": "پرداخت شما تأیید شد.",
        "rows": [("🏷 نام اشتراک", Verbatim("vip_u1", ltr=True)), ("📦 حجم", "10 گیگ")],
        "guides_label": "📘 آموزش اتصال",
    }
    values.update(overrides)
    return DeliveryCard(**values)


def _blocks_of(kind, rich) -> list:
    return [block for block in rich.blocks if isinstance(block, kind)]


def _photo(rich):
    (photo,) = _blocks_of(InputRichBlockPhoto, rich)
    return photo


def _table(rich):
    (table,) = _blocks_of(InputRichBlockTable, rich)
    return table


def _labels(table) -> list[str]:
    return [row[0].text.replace("\u00a0", " ") for row in table.cells]


def _pieces(rich) -> list:
    """Every rich-text piece of the paragraphs, a paragraph made of several pieces flattened."""
    pieces: list = []
    for block in _blocks_of(InputRichBlockParagraph, rich):
        pieces.extend(block.text if isinstance(block.text, list) else [block.text])
    return pieces


def _headings(rich) -> list[str]:
    return [piece.text for piece in _pieces(rich) if isinstance(piece, RichTextBold)]


def _codes(rich) -> list[str]:
    return [piece.text for piece in _pieces(rich) if isinstance(piece, RichTextCode)]


def _buttons(rich) -> list:
    return [button for block in _blocks_of(InputRichBlockButtons, rich) for button in block.buttons]


class DeliveryRichLayoutTests(unittest.TestCase):
    def test_text_then_qr_then_one_table_then_link_and_actions_with_nothing_folded(self):
        rich = build_delivery_rich(_card(), QR_PNG)
        kinds = [type(block).__name__ for block in rich.blocks]
        self.assertTrue(rich.is_rtl)
        self.assertEqual(
            kinds,
            [
                "InputRichBlockSectionHeading",
                "InputRichBlockParagraph",
                "InputRichBlockPhoto",
                "InputRichBlockTable",
                "InputRichBlockParagraph",
                "InputRichBlockButtons",
            ],
        )

    def test_without_rows_the_qr_still_follows_the_text(self):
        rich = build_delivery_rich(_card(rows=[]), QR_PNG)
        self.assertEqual(_blocks_of(InputRichBlockTable, rich), [])
        self.assertIs(rich.blocks[2], _photo(rich))

    def test_link_heading_points_at_the_copy_button_not_at_a_tap(self):
        self.assertEqual(_headings(build_delivery_rich(_card(), QR_PNG)), [LINK_HEADING_WITH_COPY])
        self.assertNotIn("لمس", LINK_HEADING_WITH_COPY)

    def test_link_without_copy_button_has_the_plain_heading(self):
        long_url = "https://p.example/sub/" + "x" * COPY_TEXT_LIMIT
        rich = build_delivery_rich(_card(sub_url=long_url), QR_PNG)
        self.assertEqual(_headings(rich), [LINK_HEADING])

    def test_copy_button_copies_the_link_and_guides_button_opens_a_new_list(self):
        rich = build_delivery_rich(_card(), QR_PNG)
        copy_button, guides_button = _buttons(rich)
        self.assertEqual(copy_button.copy_text.text, SUB_URL)
        self.assertEqual(copy_button.style, "primary")
        self.assertEqual(guides_button.callback_data, GUIDES_FROM_DELIVERY_CALLBACK)
        self.assertLessEqual(len(GUIDES_FROM_DELIVERY_CALLBACK.encode()), 64)

    def test_link_is_tap_to_copy_code(self):
        rich = build_delivery_rich(_card(), QR_PNG)
        self.assertEqual(_codes(rich), [SUB_URL])

    def test_an_empty_line_separates_the_link_heading_from_the_link(self):
        link_block = build_delivery_rich(_card(), QR_PNG).blocks[-2]
        heading, gap, link = link_block.text
        self.assertEqual(heading.text, LINK_HEADING_WITH_COPY)
        self.assertEqual(gap, "\n\n")
        self.assertEqual(link.text, SUB_URL)

    def test_hidden_link_has_neither_code_nor_copy_button(self):
        rich = build_delivery_rich(_card(show_link=False, guides_label=None), QR_PNG)
        self.assertEqual(_codes(rich), [])
        self.assertEqual(_buttons(rich), [])
        self.assertIsInstance(rich.blocks[-1], InputRichBlockTable)

    def test_link_longer_than_copy_limit_is_a_long_press_copyable_link(self):
        long_url = "https://p.example/sub/" + "x" * COPY_TEXT_LIMIT
        rich = build_delivery_rich(_card(sub_url=long_url, guides_label=None), QR_PNG)
        self.assertEqual(_buttons(rich), [])
        link = rich.blocks[-1].text[-1]
        self.assertIsInstance(link, RichTextUrl)
        self.assertEqual((link.text, link.url), (long_url, long_url))

    def test_hostile_text_stays_plain_text(self):
        hostile = "<b>x</b> & <a href='tg://x'>y</a>"
        rich = build_delivery_rich(_card(body=hostile), QR_PNG)
        bodies = [b.text for b in _blocks_of(InputRichBlockParagraph, rich) if isinstance(b.text, str)]
        self.assertIn(RTL_MARK + hostile, bodies)
        self.assertFalse(rich.html)

    def test_the_qr_has_no_caption(self):
        self.assertIsNone(_photo(build_delivery_rich(_card(), QR_PNG)).caption)

    def test_every_body_line_starts_right_to_left(self):
        rich = build_delivery_rich(_card(body="#59 ok\n\nپرداخت"), QR_PNG)
        bodies = [b.text for b in _blocks_of(InputRichBlockParagraph, rich) if isinstance(b.text, str)]
        self.assertIn(f"{RTL_MARK}#59 ok\n\n{RTL_MARK}پرداخت", bodies)

    def test_table_labels_stay_on_one_line_and_values_sit_at_the_left_edge(self):
        rows = [("🏷 نام اشتراک", Verbatim("u_1", ltr=True)), ("💳 قیمت خرید", "150 تومان")]
        (label, user), (price_label, price) = _table(build_delivery_rich(_card(rows=rows), QR_PNG)).cells
        self.assertEqual(label.text, "🏷\u00a0نام\u00a0اشتراک")
        self.assertEqual(price_label.text, "💳\u00a0قیمت\u00a0خرید")
        self.assertEqual(user.text, f"{LTR_MARK}{LTR_ISOLATE}u_1{POP_ISOLATE}")
        self.assertEqual(price.text.text, f"{LTR_MARK}{RTL_ISOLATE}۱۵۰ تومان{POP_ISOLATE}")


class DeliverySummaryTests(unittest.TestCase):
    def _future(self, days: float):
        from datetime import datetime, timedelta, timezone

        return datetime.now(timezone.utc) + timedelta(days=days)

    def test_fresh_service_shows_the_limit_not_zero_used(self):
        self.assertEqual(volume_text({"data_limit": 10 * GIB, "used_traffic": 0}), "10 گیگ")

    def test_used_service_shows_the_total_and_what_is_left(self):
        info = {"data_limit": 10 * GIB, "used_traffic": 1.5 * GIB, "status": "active"}
        self.assertEqual(volume_text(info), "10 گیگ")
        rows = dict(service_summary(info, plan_name=""))
        self.assertEqual(rows["🔋 حجم باقی‌مانده"], "8.5 گیگ")
        self.assertNotIn("از", repr(rows))

    def test_fresh_service_has_no_left_row(self):
        rows = dict(service_summary({"data_limit": 10 * GIB, "used_traffic": 0}, plan_name=""))
        self.assertNotIn("🔋 حجم باقی‌مانده", rows)

    def test_no_limit_is_unlimited(self):
        self.assertEqual(volume_text({"data_limit": 0}), "نامحدود")
        self.assertEqual(validity_text({"expire": None, "status": "active"}), "نامحدود")

    def test_validity_rounds_to_whole_days(self):
        self.assertTrue(validity_text({"expire": self._future(29.98), "status": "active"}).endswith("30 روز"))

    def test_on_hold_service_waits_for_first_connection(self):
        shown = validity_text({"expire": None, "status": "on_hold", "on_hold_expire_duration": 30 * 86400})
        self.assertIn("در انتظار اتصال", shown)

    def test_active_status_is_not_repeated_but_a_limited_one_is_shown(self):
        active = service_summary({"data_limit": GIB, "status": "active"}, plan_name="پلن")
        self.assertNotIn("📶 وضعیت", [label for label, _ in active])
        limited = service_summary({"data_limit": GIB, "status": "limited"}, plan_name="پلن")
        self.assertIn("📶 وضعیت", [label for label, _ in limited])

    def _record(self, **overrides) -> PurchaseRecord:
        values = {
            "service_name": "12-ali_x",
            "plan_name": "بسته ویژه",
            "order_id": 59,
            "price": "150,000 تومان",
            "purchased_at": datetime(2026, 11, 17, tzinfo=timezone.utc),
        }
        values.update(overrides)
        return PurchaseRecord(**values)

    def test_one_table_names_the_service_first_then_the_service_then_the_purchase(self):
        info = {"data_limit": 10 * GIB, "used_traffic": GIB, "expire": self._future(30), "status": "active"}
        rows = delivery_rows(self._record(), info)
        self.assertEqual(
            [label for label, _ in rows],
            [SERVICE_NAME_LABEL, "💎 پلن", "📦 حجم", "🔋 حجم باقی‌مانده", "⏱ اعتبار", "🛒 سفارش", "💳 قیمت خرید", "📅 تاریخ خرید"],
        )
        values = dict(rows)
        self.assertEqual(values[SERVICE_NAME_LABEL], Verbatim("12-ali_x", ltr=True))
        self.assertEqual(values["🛒 سفارش"], "59")
        self.assertEqual(values["💳 قیمت خرید"], "150,000 تومان")

    def test_order_number_already_in_the_success_text_is_not_repeated(self):
        for body in ("شماره سفارش: #59", "سفارش ۵۹ ثبت شد"):
            with self.subTest(body=body):
                labels = [label for label, _ in delivery_rows(self._record(), None, body=body)]
                self.assertNotIn("🛒 سفارش", labels)
        labels = [label for label, _ in delivery_rows(self._record(), None, body="سفارش 590")]
        self.assertIn("🛒 سفارش", labels)

    def test_mentions_number_matches_whole_numbers_in_either_digit_set(self):
        self.assertTrue(mentions_number("#61", 61))
        self.assertTrue(mentions_number("سفارش ۶۱.", 61))
        self.assertFalse(mentions_number("سفارش 610", 61))
        self.assertFalse(mentions_number("", 61))

    def test_without_panel_info_or_a_name_the_plan_and_purchase_remain(self):
        rows = delivery_rows(self._record(service_name=" ", price=None), None)
        self.assertEqual([label for label, _ in rows], ["💎 پلن", "🛒 سفارش", "📅 تاریخ خرید"])

    def test_panel_read_failure_keeps_only_the_plan(self):
        rows = service_summary(None, plan_name="بسته ویژه")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], Verbatim("بسته ویژه"))


def _order(**overrides) -> MagicMock:
    order = MagicMock(
        id=59,
        status="delivered",
        note=None,
        service_id=9,
        user_id=1,
        reseller_id=None,
        plan_id=None,
        quantity=1,
        subscription_url=None,
    )
    order.plan = MagicMock(is_trial=False, billing_mode=None, plan_kind=None)
    order.plan.name = "👑 بسته ویژه"
    for key, value in overrides.items():
        setattr(order, key, value)
    return order


class DeliveryFlowTests(unittest.IsolatedAsyncioTestCase):
    ui = {
        "qr_enabled": "1",
        "delivery_title": "✅ سرویس آماده است",
        "purchase_success_text": "پرداخت شما تأیید شد.",
        "show_sub_link_in_text": "1",
    }

    async def _deliver(self, bot, *, order=None, guides: bool = True):
        from app.services.delivery import send_delivery_to_user

        order = order or _order()
        svc = MagicMock(subscription_url=SUB_URL, pg_username="vip_u1", pg_user_id=5)
        session = AsyncMock()
        session.get = AsyncMock(return_value=svc)
        payload = {
            "text": "SHORT",
            "send_kw": {},
            "detail_text": None,
            "ui": self.ui,
            "sub_url": SUB_URL,
            "sub_info": {"username": "vip_u1", "status": "active", "data_limit": 10 * GIB, "used_traffic": 0},
            "skip_qr": False,
            "is_subscription": True,
        }
        self.reply_kb = ReplyKeyboardMarkup(keyboard=[])
        self.qr_photo = AsyncMock(return_value=True)
        self.wireguard = AsyncMock(return_value=0)
        self.guides_bubble = AsyncMock()
        with (
            patch("app.services.delivery.get_all_settings", AsyncMock(return_value=self.ui)),
            patch("app.services.delivery._buyer_reply_markup", AsyncMock(return_value=self.reply_kb)),
            patch("app.services.orders.order_quantity", return_value=1),
            patch("app.services.delivery.build_delivery_content", AsyncMock(return_value=payload)),
            patch("app.services.delivery.send_subscription_qr_photo", self.qr_photo),
            patch("app.services.delivery.deliver_wireguard", self.wireguard),
            patch("app.services.delivery.service_has_wireguard", AsyncMock(return_value=False)),
            patch("app.services.delivery._send_delivery_guides", self.guides_bubble),
            patch("app.services.delivery._guides_on_delivery", AsyncMock(return_value=guides)),
        ):
            await send_delivery_to_user(bot, 100, session, None, order)

    async def test_single_rich_message_replaces_photo_and_guides_bubble(self):
        bot = AsyncMock()
        await self._deliver(bot)

        bot.send_rich_message.assert_awaited_once()
        kwargs = bot.send_rich_message.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], 100)
        self.assertIs(kwargs["reply_markup"], self.reply_kb)
        rich = kwargs["rich_message"]
        guides_buttons = [b for b in _buttons(rich) if b.callback_data == GUIDES_FROM_DELIVERY_CALLBACK]
        self.assertEqual(len(guides_buttons), 1)
        self.qr_photo.assert_not_awaited()
        self.guides_bubble.assert_not_awaited()
        bot.send_message.assert_not_awaited()
        self.wireguard.assert_awaited_once()

    async def test_the_table_under_the_qr_names_the_subscription_and_the_order_without_hash(self):
        bot = AsyncMock()
        await self._deliver(bot)

        rich = bot.send_rich_message.await_args.kwargs["rich_message"]
        self.assertLess(rich.blocks.index(_photo(rich)), rich.blocks.index(_table(rich)))
        table = _table(rich)
        self.assertEqual(_labels(table)[:2], [SERVICE_NAME_LABEL, "💎 پلن"])
        cells = [cell.text for row in table.cells for cell in row]
        self.assertIn(f"{LTR_MARK}{LTR_ISOLATE}vip_u1{POP_ISOLATE}", cells)
        flat = repr(cells)
        self.assertIn("۵۹", flat)
        self.assertNotIn("#", flat)
        self.assertNotIn("RichTextCode", flat)

    async def _price_cell(self, amount) -> str | None:
        bot = AsyncMock()
        await self._deliver(bot, order=_order(amount=amount))
        rich = bot.send_rich_message.await_args.kwargs["rich_message"]
        rows = {row[0].text.replace("\u00a0", " "): row[1].text for row in _table(rich).cells}
        price = rows.get("💳 قیمت خرید")
        return None if price is None else price.text.strip(f"{LTR_MARK}{RTL_ISOLATE}{POP_ISOLATE}")

    async def test_details_show_the_price_paid(self):
        price = await self._price_cell(150000)
        self.assertIn("۱۵۰", price)
        self.assertNotIn("150", price)

    async def test_a_free_order_says_free_and_an_unknown_amount_shows_nothing(self):
        self.assertEqual(await self._price_cell(0), "رایگان")
        self.assertIsNone(await self._price_cell(None))
        self.assertIsNone(await self._price_cell(True))

    async def test_the_qr_follows_the_order_number_and_the_table_does_not_repeat_it(self):
        bot = AsyncMock()
        self.ui = {**self.ui, "purchase_success_text": "پرداخت تأیید شد.\nشماره سفارش: #{order_id}"}
        await self._deliver(bot)

        rich = bot.send_rich_message.await_args.kwargs["rich_message"]
        body = rich.blocks[1]
        self.assertIn("#59", body.text)
        self.assertIs(rich.blocks[2], _photo(rich))
        labels = _labels(_table(rich))
        self.assertNotIn("🛒 سفارش", labels)
        self.assertEqual(len(labels), len(set(labels)))
        self.assertIn("📅 تاریخ خرید", labels)

    async def test_generic_plan_kind_is_not_shown(self):
        bot = AsyncMock()
        await self._deliver(bot)

        rich = bot.send_rich_message.await_args.kwargs["rich_message"]
        table = _blocks_of(InputRichBlockTable, rich)[0]
        flat = repr([cell.text for row in table.cells for cell in row])
        self.assertIn("بسته ویژه", flat)
        self.assertNotIn("ثابت", flat)

    async def test_no_guides_means_no_guides_button(self):
        bot = AsyncMock()
        await self._deliver(bot, guides=False)

        rich = bot.send_rich_message.await_args.kwargs["rich_message"]
        self.assertEqual([b.callback_data for b in _buttons(rich) if b.callback_data], [])

    async def test_refused_rich_message_sends_the_qr_photo_instead(self):
        bot = AsyncMock()
        bot.send_rich_message.side_effect = TelegramBadRequest(method=MagicMock(), message="Bad Request: refused")
        await self._deliver(bot)

        self.qr_photo.assert_awaited_once()
        self.assertIs(self.qr_photo.await_args.kwargs["reply_markup"], self.reply_kb)
        self.guides_bubble.assert_awaited_once()

    async def test_unknown_rich_outcome_is_not_sent_again(self):
        bot = AsyncMock()
        bot.send_rich_message.side_effect = TelegramNetworkError(method=MagicMock(), message="timeout")
        await self._deliver(bot)

        bot.send_rich_message.assert_awaited_once()
        self.qr_photo.assert_not_awaited()
        bot.send_message.assert_not_awaited()
        self.guides_bubble.assert_not_awaited()


class GuidesOnDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_renewal_gets_no_guides_button(self):
        from app.services.delivery import _guides_on_delivery

        session = AsyncMock()
        with patch("app.services.delivery.get_connection_guides", AsyncMock()) as read_guides:
            shown = await _guides_on_delivery(session, _order(note="renew:9"), None)
        self.assertFalse(shown)
        read_guides.assert_not_awaited()

    async def test_first_purchase_with_user_guides_gets_the_button(self):
        from app.services.delivery import _guides_on_delivery

        guides = [{"id": "a", "title": "Android", "enabled": True, "audience": "user"}]
        with patch("app.services.delivery.get_connection_guides", AsyncMock(return_value=guides)):
            shown = await _guides_on_delivery(AsyncMock(), _order(), None)
        self.assertTrue(shown)


class GuidesListFromDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def _open(self, data: str) -> MagicMock:
        from aiogram.types import CallbackQuery

        from app.bot.handlers.guides import guide_list_cb

        callback = MagicMock(spec=CallbackQuery)
        callback.data = data
        callback.answer = AsyncMock()
        callback.message = MagicMock()
        callback.message.answer = AsyncMock()
        guides = [{"id": "a", "title": "Android", "enabled": True, "audience": "user"}]
        with (
            patch("app.bot.handlers.guides.get_all_settings", AsyncMock(return_value={})),
            patch("app.bot.handlers.guides.get_connection_guides", AsyncMock(return_value=guides)),
            patch("app.bot.handlers.guides.safe_edit_text", AsyncMock()) as edit,
        ):
            await guide_list_cb(callback, AsyncMock(), MagicMock())
        callback.edit = edit
        return callback

    async def test_delivery_button_sends_a_new_list_and_keeps_the_card(self):
        callback = await self._open(GUIDES_FROM_DELIVERY_CALLBACK)
        callback.message.answer.assert_awaited_once()
        callback.edit.assert_not_awaited()

    async def test_other_list_buttons_still_edit_in_place(self):
        callback = await self._open("guide:list:0:user")
        callback.edit.assert_awaited_once()
        callback.message.answer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
