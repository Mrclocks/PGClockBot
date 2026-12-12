"""The bot's renewal preview as a rich message: warnings first, then one table of the figures and the price.

Rich blocks carry plain text, so nothing here is HTML-escaped.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from aiogram.types import InputRichBlockParagraph, InputRichBlockSectionHeading, InputRichMessage

from app.services.catalog_pricing import PriceQuote
from app.services.delivery_card import right_to_left_lines
from app.services.formatting import format_toman
from app.services.gift_codes import expiry_input
from app.services.rich_report import TITLE_SIZE, RichValue, Verbatim, edge_aligned_table

RENEWAL_PREVIEW_TITLE = "🔄 پیش‌نمایش تمدید"
PLAN_LABEL = "پلن"
PRICE_LABEL = "مبلغ"
DISCOUNT_UNTIL_LABEL = "تخفیف تا"


def price_rows(quote: PriceQuote, currency: str) -> list[tuple[str, RichValue]]:
    """The price, the struck-out price beside it while a discount runs, and when that discount ends."""
    current = format_toman(quote.price, currency)
    if quote.original_price is None:
        return [(PRICE_LABEL, current)]
    rows: list[tuple[str, RichValue]] = [(PRICE_LABEL, f"{format_toman(quote.original_price, currency)} ← {current}")]
    if quote.ends_at:
        rows.append((DISCOUNT_UNTIL_LABEL, expiry_input(quote.ends_at) + " (تهران)"))
    return rows


def build_renewal_preview_rich(
    *,
    plan_name: str,
    rows: Sequence[tuple[str, str]],
    warnings: Sequence[str],
    notice: str,
    quote: PriceQuote,
    currency: str,
) -> InputRichMessage:
    """Warnings come before the numbers: a plan that drops the remaining quota must be read first."""
    blocks: list[Any] = [InputRichBlockSectionHeading(text=RENEWAL_PREVIEW_TITLE, size=TITLE_SIZE)]
    if warnings:
        blocks.append(InputRichBlockParagraph(text=right_to_left_lines("\n".join(warnings))))
    table: list[tuple[str, RichValue]] = [(PLAN_LABEL, Verbatim(plan_name)), *rows, *price_rows(quote, currency)]
    blocks.append(edge_aligned_table(table))
    if notice:
        blocks.append(InputRichBlockParagraph(text=right_to_left_lines(notice)))
    return InputRichMessage(blocks=blocks, is_rtl=True, skip_entity_detection=True)
