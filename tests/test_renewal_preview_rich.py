"""The bot's renewal preview as a rich message: warnings, then one table with the figures and the price."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InputRichBlockParagraph, InputRichBlockSectionHeading, InputRichBlockTable

from app.bot.handlers import services
from app.services.catalog_pricing import PriceQuote
from app.services.renewal_preview_rich import (
    DISCOUNT_UNTIL_LABEL,
    PLAN_LABEL,
    PRICE_LABEL,
    RENEWAL_PREVIEW_TITLE,
    build_renewal_preview_rich,
    price_rows,
)

ROWS = [("حجم مانده", "7 GB (منتقل می‌شود)"), ("حجم پس از تمدید", "17 GB")]
NOTICE = "پیش‌نمایش بر اساس مانده فعلی است."


def flat(value) -> str:
    """All the text of a rich value, with the direction marks the table adds removed."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(flat(part) for part in value)
    for attr in ("text", "texts"):
        if hasattr(value, attr):
            return flat(getattr(value, attr))
    return ""


def table_text(rich) -> str:
    (table,) = [block for block in rich.blocks if isinstance(block, InputRichBlockTable)]
    return "\n".join(flat(cell.text) for row in table.cells for cell in row).replace("\xa0", " ")


def build(**overrides):
    values = {
        "plan_name": "VIP <30>",
        "rows": ROWS,
        "warnings": [],
        "notice": NOTICE,
        "quote": PriceQuote(price=150_000),
        "currency": "تومان",
    }
    values.update(overrides)
    return build_renewal_preview_rich(**values)


class RenewalPreviewRichTests(unittest.TestCase):
    def test_one_table_holds_the_plan_the_figures_and_the_price(self) -> None:
        rich = build()
        self.assertIsInstance(rich.blocks[0], InputRichBlockSectionHeading)
        self.assertEqual(rich.blocks[0].text, RENEWAL_PREVIEW_TITLE)
        text = table_text(rich)
        for label in (PLAN_LABEL, "حجم مانده", "حجم پس از تمدید", PRICE_LABEL):
            self.assertIn(label, text)
        self.assertIn("VIP <30>", text)
        self.assertIn(NOTICE, flat(rich.blocks[-1].text))

    def test_warnings_come_before_the_table(self) -> None:
        rich = build(warnings=["حجم باقی‌مانده از بین می‌رود."])
        kinds = [type(block) for block in rich.blocks]
        self.assertLess(kinds.index(InputRichBlockParagraph), kinds.index(InputRichBlockTable))
        self.assertIn("از بین می‌رود", flat(rich.blocks[1].text))

    def test_a_discount_shows_both_prices_and_its_end(self) -> None:
        quote = PriceQuote(price=120_000, original_price=150_000, ends_at=datetime(2026, 12, 31, tzinfo=timezone.utc))
        labels = [label for label, _value in price_rows(quote, "تومان")]
        self.assertEqual(labels, [PRICE_LABEL, DISCOUNT_UNTIL_LABEL])
        self.assertIn("←", price_rows(quote, "تومان")[0][1])

    def test_a_plain_price_is_one_row(self) -> None:
        self.assertEqual([label for label, _value in price_rows(PriceQuote(price=1), "تومان")], [PRICE_LABEL])


class RenewPreviewScreenTests(unittest.IsolatedAsyncioTestCase):
    async def open_preview(self, ui: dict, *, allowed: bool = True):
        svc = SimpleNamespace(id=7)
        plan = SimpleNamespace(id=3, name="VIP")
        preview = {
            "price": 150_000, "terms": {}, "request_key": "k", "warnings": [], "rows": ROWS,
            "lines": [f"{label}: {value}" for label, value in ROWS], "notice": NOTICE,
        }
        callback = MagicMock(data="svc:renewpay:7:3", answer=AsyncMock(), message=MagicMock())
        session = MagicMock(get=AsyncMock(return_value=svc))
        state = MagicMock(update_data=AsyncMock())
        with (
            patch.object(services, "get_catalog_plan", AsyncMock(return_value=plan)),
            patch.object(services, "customer_may_use_service", AsyncMock(return_value=allowed)),
            patch("app.services.service_renewals.preview_renewal", AsyncMock(return_value=preview)) as load,
            patch.object(services, "displayed_quote", return_value=PriceQuote(price=150_000)),
            patch.object(services, "get_all_settings", AsyncMock(return_value=ui)),
            patch.object(services, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await services.svc_renew_preview(callback, session, SimpleNamespace(id=1), state)
        return SimpleNamespace(callback=callback, edit=edit, load=load)

    async def test_the_preview_is_a_rich_table_with_the_text_kept_as_fallback(self) -> None:
        run = await self.open_preview({})
        args = run.edit.await_args
        self.assertIn("حجم مانده", args.args[1])
        self.assertIn("حجم مانده", table_text(args.kwargs["rich_message"]))

    async def test_with_the_service_card_switch_off_the_preview_stays_text(self) -> None:
        run = await self.open_preview({services.SERVICE_CARD: "0"})
        self.assertIsNone(run.edit.await_args.kwargs["rich_message"])

    async def test_another_customers_service_gets_no_preview(self) -> None:
        run = await self.open_preview({}, allowed=False)
        run.load.assert_not_awaited()
        run.edit.assert_not_awaited()
