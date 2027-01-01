"""Staff message texts keep their formatting, links and premium emoji on the way to the customer."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from aiogram.types import (
    InputRichBlockBlockQuotation,
    InputRichBlockExpandableBlockQuotation,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockPreformatted,
    MessageEntity,
    RichTextBold,
    RichTextCode,
    RichTextCustomEmoji,
    RichTextItalic,
    RichTextSpoiler,
    RichTextUrl,
)

from app.bot.broadcast_media_input import source_html
from app.services.delivery import _compose_caption, _delivery_qr_header, _purchase_success_html
from app.services.delivery_card import DeliveryCard, build_delivery_rich, qr_caption_blocks
from app.services.message_html import entities_html, fit_html, html_visible_text
from app.services.message_variables import DOMAIN_PAYMENT
from app.services.rich_markup import RTL_MARK, html_rich_blocks
from app.services.rich_text import (
    merge_rich_settings_on_save,
    outbound_setting_text,
    pack_rich_text,
    pack_setting_from_message,
    prepare_settings_values_for_web,
    rich_setting_html,
    utf16_len,
)
from app.services.setting_text_check import check_changed_texts
from app.services.subscription_link_card import build_link_card_rich
from app.services.telegram_html import normalize_telegram_html, sendable_html
from app.services.terms import build_prompt
from app.services.users import DEFAULT_SETTINGS

URL = "https://p.example/sub/tok1024"
QR = b"\x89PNG-fake"


def entity(kind: str, text: str, part: str, **extra: object) -> MessageEntity:
    """The entity Telegram sends for ``part`` of ``text``."""
    return MessageEntity(type=kind, offset=utf16_len(text[: text.index(part)]), length=utf16_len(part), **extra)


def typed(text: str, *entities: MessageEntity) -> SimpleNamespace:
    return SimpleNamespace(text=text, entities=list(entities), caption=None, caption_entities=None)


def order(number: int = 1024) -> SimpleNamespace:
    return SimpleNamespace(id=number, note="", plan=None, service_id=7, amount=1000)


class EntitiesHtmlTests(unittest.TestCase):
    def test_typed_tags_survive_beside_a_mention_a_link_and_a_hashtag(self) -> None:
        text = "<b>سلام</b> @shop https://x.example #تخفیف"
        found = [
            entity("mention", text, "@shop"), entity("url", text, "https://x.example"), entity("hashtag", text, "#تخفیف"),
        ]
        self.assertEqual(entities_html(text, found), text)
        self.assertEqual(source_html(typed(text, *found)), text)
        self.assertEqual(pack_setting_from_message("welcome_text", typed(text, *found)), text)

    def test_typed_tags_and_telegram_formatting_work_together(self) -> None:
        text = "🎁 <b>هدیه</b> برای شما & دوستان"
        out = entities_html(text, [entity("italic", text, "برای شما")])
        self.assertEqual(out, "🎁 <b>هدیه</b> <i>برای شما</i> &amp; دوستان")

    def test_tags_inside_code_are_shown_not_applied(self) -> None:
        text = "نمونه <b>x</b>"
        self.assertEqual(entities_html(text, [entity("code", text, "<b>x</b>")]), "نمونه <code>&lt;b&gt;x&lt;/b&gt;</code>")

    def test_a_typed_tag_crossing_the_formatting_is_refused_or_shown_as_text(self) -> None:
        text = "a <b>b c</b> d"
        crossing = [entity("italic", text, "b c</b>")]
        with self.assertRaises(ValueError):
            entities_html(text, crossing, strict=True)
        self.assertEqual(normalize_telegram_html(entities_html(text, crossing)), entities_html(text, crossing))

    def test_a_link_and_a_person_become_links(self) -> None:
        text = "اینجا علی"
        out = entities_html(text, [entity("text_link", text, "اینجا", url='https://x.example/?a=1&b="2"')])
        self.assertIn('<a href="https://x.example/?a=1&amp;b=&quot;2&quot;">اینجا</a>', out)
        stored = pack_rich_text(text, [entity("text_mention", text, "علی", user={"id": 5, "is_bot": False, "first_name": "x"})])
        self.assertIn('<a href="tg://user?id=5">علی</a>', outbound_setting_text(stored)[0])


class SendableHtmlTests(unittest.TestCase):
    def test_a_stored_text_with_an_open_tag_is_sent_without_its_tags(self) -> None:
        self.assertEqual(sendable_html("<b>خوش آمدید {user_name} < ۳"), "خوش آمدید {user_name} &lt; ۳")

    def test_a_broken_welcome_text_still_makes_a_valid_message(self) -> None:
        text, kwargs = outbound_setting_text("<b>سلام", title_raw="فروشگاه <i>")
        self.assertEqual(kwargs, {})
        self.assertEqual(normalize_telegram_html(text), text)
        self.assertIn("سلام", text)

    def test_cutting_counts_visible_characters_and_never_cuts_a_tag(self) -> None:
        markup = "<b>" + "ا" * 10 + "</b>"
        self.assertEqual(fit_html(markup, 10), markup)
        cut = fit_html("<b>" + "a&lt;" * 10 + "</b>", 9)
        self.assertEqual(normalize_telegram_html(cut), cut)
        self.assertLessEqual(utf16_len(html_visible_text(cut)), 9)


class PlaceholderFormattingTests(unittest.TestCase):
    def test_formatting_covers_the_whole_value_of_a_placeholder(self) -> None:
        text = "کارت: {card} به نام {holder}"
        raw = pack_rich_text(text, [entity("code", text, "{card}"), entity("bold", text, "{holder}")])
        out, _ = outbound_setting_text(raw, domain=DOMAIN_PAYMENT, card="6037991234567890", holder="علی <رضایی>")
        self.assertEqual(out, "کارت: <code>6037991234567890</code> به نام <b>علی &lt;رضایی&gt;</b>")


class SavingATextTests(unittest.TestCase):
    def test_the_web_form_names_the_field_with_the_broken_tag(self) -> None:
        with self.assertRaises(ValueError) as refused:
            check_changed_texts({"support_text": "x"}, {"support_text": "<b>پشتیبانی"})
        self.assertIn("پشتیبانی", str(refused.exception))
        self.assertIn("بسته نشده", str(refused.exception))

    def test_an_older_broken_text_does_not_stop_the_rest_of_the_page(self) -> None:
        check_changed_texts({"support_text": "<b>x"}, {"support_text": "<b>x", "guide_text": "<b>راهنما</b>"})

    def test_the_bot_refuses_an_open_tag_too(self) -> None:
        for key in ("welcome_text", "user_alert_time_text"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                pack_setting_from_message(key, typed("<b>سلام"))

    def test_an_alert_text_keeps_bold_applied_in_telegram(self) -> None:
        text = "سرویس {service_name} رو به پایان است"
        stored = pack_setting_from_message("user_alert_time_text", typed(text, entity("bold", text, "{service_name}")))
        self.assertEqual(stored, "سرویس <b>{service_name}</b> رو به پایان است")

    def test_an_unchanged_packed_text_passes_and_stays_packed(self) -> None:
        raw = pack_rich_text("Hi\n2", [MessageEntity(type="bold", offset=0, length=2)])
        shown = prepare_settings_values_for_web({"welcome_text": raw})
        self.assertEqual(shown, {"welcome_text": "<b>Hi</b>\n2"})
        sent = {"welcome_text": "<b>Hi</b>\r\n2"}
        check_changed_texts({"welcome_text": raw}, sent)
        self.assertEqual(merge_rich_settings_on_save({"welcome_text": raw}, sent), {"welcome_text": raw})

    def test_a_web_edit_keeps_the_formatting_around_the_changed_word(self) -> None:
        raw = pack_rich_text("Hi a", [MessageEntity(type="bold", offset=0, length=2)])
        saved = merge_rich_settings_on_save({"welcome_text": raw}, {"welcome_text": "<b>Hi</b> b"})
        self.assertEqual(rich_setting_html(saved["welcome_text"]), "<b>Hi</b> b")
        # Taking the tags out in the form takes the formatting out of the message.
        self.assertEqual(merge_rich_settings_on_save({"welcome_text": raw}, {"welcome_text": "Hi a"}), {"welcome_text": "Hi a"})


class TermsPromptTests(unittest.TestCase):
    def test_rules_with_formatting_are_html(self) -> None:
        raw = pack_rich_text("قوانین <b>مهم</b>", [entity("italic", "قوانین <b>مهم</b>", "قوانین")])
        prompt = build_prompt({"terms_entry_enabled": "1", "terms_entry_text": raw}, "entry")
        self.assertEqual(prompt.text, "<i>قوانین</i> <b>مهم</b>")


class RichBlocksTests(unittest.TestCase):
    def test_every_supported_tag_becomes_its_rich_form(self) -> None:
        markup = (
            '<b>a <i>b</i></b> <code>c</code> <a href="https://x.example/?a=1&amp;b=2">d</a> '
            '<tg-spoiler>e</tg-spoiler> <tg-emoji emoji-id="5">🔥</tg-emoji> &lt;f&gt;'
        )
        (paragraph,) = html_rich_blocks(markup)
        mark, bold, _, code, _, link, _, spoiler, _, emoji, tail = paragraph.text
        self.assertEqual(mark, RTL_MARK)
        self.assertIsInstance(bold, RichTextBold)
        self.assertEqual(bold.text[0], "a ")
        self.assertIsInstance(bold.text[1], RichTextItalic)
        self.assertIsInstance(code, RichTextCode)
        self.assertIsInstance(link, RichTextUrl)
        self.assertEqual(link.url, "https://x.example/?a=1&b=2")
        self.assertIsInstance(spoiler, RichTextSpoiler)
        self.assertIsInstance(emoji, RichTextCustomEmoji)
        self.assertEqual(tail, " <f>")

    def test_quotes_and_code_blocks_stand_on_their_own(self) -> None:
        blocks = html_rich_blocks(
            "متن\n<blockquote>نقل</blockquote>\nبعد\n<blockquote expandable>بلند</blockquote><pre>x = 1</pre>"
        )
        self.assertEqual(
            [type(block) for block in blocks],
            [
                InputRichBlockParagraph, InputRichBlockBlockQuotation, InputRichBlockParagraph,
                InputRichBlockExpandableBlockQuotation, InputRichBlockPreformatted,
            ],
        )
        self.assertEqual(blocks[2].text, f"{RTL_MARK}بعد")

    def test_a_blank_text_makes_no_block(self) -> None:
        self.assertEqual(html_rich_blocks("  \n"), [])
        self.assertEqual(html_rich_blocks("<b></b>"), [])


class DeliveryTextTests(unittest.TestCase):
    def test_both_names_of_the_link_are_filled(self) -> None:
        for name in ("url", "sub_link"):
            with self.subTest(name=name):
                ui = {"purchase_success_text": f"لینک: {{{name}}}"}
                self.assertEqual(_purchase_success_html(ui, order(), url=URL), f"لینک: {URL}")

    def test_the_card_shows_the_shop_text_bold_and_a_plan_name_as_written(self) -> None:
        bought = order()
        bought.plan = SimpleNamespace(name="<i>طلایی</i>")
        body = html_rich_blocks(_purchase_success_html({"purchase_success_text": "<b>{plan_name}</b>"}, bought, url=URL))
        rich = build_delivery_rich(DeliveryCard(title="t", sub_url=URL, body=body), QR)
        _mark, bold = rich.blocks[1].text
        self.assertIsInstance(bold, RichTextBold)
        self.assertEqual(bold.text, "<i>طلایی</i>")

    def test_digits_of_the_link_do_not_count_as_the_order_number(self) -> None:
        header = _delivery_qr_header({"purchase_success_text": "{url}"}, order(1024), url="https://p.example/1024")
        self.assertIn("شماره سفارش: 1024", header)

    def test_a_long_caption_keeps_valid_tags_and_the_details(self) -> None:
        details = f"<code>{URL}</code>"
        caption = _compose_caption("<b>" + "متن " * 400 + "</b>", details)
        self.assertEqual(normalize_telegram_html(caption), caption)
        self.assertTrue(caption.endswith(details))
        self.assertLessEqual(utf16_len(html_visible_text(caption)), 1024)


class QrCaptionTests(unittest.TestCase):
    def test_the_shop_caption_sits_under_the_qr_in_both_cards(self) -> None:
        caption = qr_caption_blocks({"qr_caption": "<b>اسکن کنید</b> {sub_link}"}, URL)
        cards = (
            build_delivery_rich(DeliveryCard(title="t", sub_url=URL, qr_caption=caption), QR),
            build_link_card_rich(URL, QR, show_link=True, qr_caption=caption),
        )
        for rich in cards:
            index = next(i for i, block in enumerate(rich.blocks) if isinstance(block, InputRichBlockPhoto))
            _mark, bold, link = rich.blocks[index + 1].text
            self.assertEqual((type(bold), bold.text, link), (RichTextBold, "اسکن کنید", f" {URL}"))

    def test_the_built_in_caption_is_not_repeated_in_the_card(self) -> None:
        self.assertEqual(qr_caption_blocks({"qr_caption": DEFAULT_SETTINGS["qr_caption"]}, URL), [])
        self.assertEqual(qr_caption_blocks({}, URL), [])


if __name__ == "__main__":
    unittest.main()
