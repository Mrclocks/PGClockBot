"""Staff report screens of the bot as Telegram rich messages: the user funnel, the staff action log,
the shop's account summary, a group message's delivery card, the PasarGuard overview and nodes, and
the loyalty club overview and the active discounts.

Each builder takes the same data as the text screen it stands in for, so both show the same
numbers; the text stays the fallback for a client that refuses the rich message. Rich blocks
are plain text that Telegram never parses, so customer and staff text goes in unescaped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from aiogram.types import InputRichMessage

from app.services.formatting import SYSTEM_STATS_EMPTY, format_number, node_status_fa, system_stat_rows
from app.services.rich_report import EMPTY_VALUE, RichGrid, RichSection, Verbatim, build_rich_report
from app.services.staff_audit import StaffActionView

FUNNEL_HEADER = ["مرحله", "تعداد", "سهم"]
AUDIT_TITLE = "🧾 گزارش اقدامات کارکنان"
AUDIT_EMPTY = "هنوز اقدامی ثبت نشده است."
AUDIT_REASON_PREVIEW = 120
SHOP_STATS_TITLE = "🔢 آمار"
BROADCAST_TITLE = "📜 وضعیت ارسال"
PG_OVERVIEW_TITLE = "🏠 نمای کلی پاسارگارد"
PG_NODES_TITLE = "🕸 نودهای پاسارگارد"
PG_NODES_EMPTY = "نودی یافت نشد."
PG_NODES_HEADER = ["نود", "وضعیت", "آدرس"]
PG_NODES_LIMIT = 25
DISCOUNTS_TITLE = "🏷 تخفیف‌ها"
LOYALTY_OVERVIEW_TITLE = "📊 نمای کلی باشگاه"
LOYALTY_STATE_ON = "فعال"
LOYALTY_STATE_OFF = "غیرفعال"
LOYALTY_METRICS = (
    ("👥 دعوت‌ها", "total_referrals"),
    ("✅ واجد شرایط", "qualified_referrals"),
    ("⭐ امتیاز صادرشده", "points_issued"),
    ("♻️ امتیاز بازخرید", "points_redeemed"),
    ("💰 اعتبار کیف از جایزه", "wallet_credits_issued"),
    ("🎁 جوایز فعال", "active_rewards"),
)


@dataclass(frozen=True, slots=True)
class BroadcastCard:
    """One group message as its status card shows it."""

    log_id: int
    status: str
    audience: str
    ok_count: int
    fail_count: int
    review_count: int
    total: int
    text: str


@dataclass(frozen=True, slots=True)
class DiscountSummary:
    """One active discount as its list shows it; every field is already readable Persian text."""

    title: str
    mode: str
    reduction: str
    scope: str
    ends: str


def funnel_rich(steps: Sequence[tuple[str, int]], *, title: str, subtitle: str) -> InputRichMessage:
    """One row per step with its count and its share of the first step."""
    first = max(steps[0][1], 0) if steps else 0
    rows = []
    for index, (label, count) in enumerate(steps):
        value = max(int(count), 0)
        share = f"{round(value * 100 / first)}٪" if first and index else EMPTY_VALUE
        rows.append([label, str(value), share])
    grid = RichGrid(header=FUNNEL_HEADER, rows=rows)
    return build_rich_report(title, [RichSection(text=subtitle, grid=grid)])


def staff_actions_rich(views: Sequence[StaffActionView]) -> InputRichMessage:
    """One titled block per action, newest first, as the text log lists them."""
    if not views:
        return build_rich_report(AUDIT_TITLE, [RichSection(text=AUDIT_EMPTY)])
    return build_rich_report(AUDIT_TITLE, [_action_section(view) for view in views])


def _action_section(view: StaffActionView) -> RichSection:
    rows: list[tuple[str, str | Verbatim]] = [("هدف", view.target)]
    if view.amount is not None:
        rows.append(("مبلغ", format_number(view.amount)))
    rows.append((view.actor_kind, Verbatim(view.actor)))
    if view.reason:
        rows.append(("دلیل", Verbatim(view.reason[:AUDIT_REASON_PREVIEW])))
    return RichSection(heading=f"{view.when} — {view.action}", rows=rows)


def shop_stats_rich(
    *, approves_receipts: bool, web_username: str, bot_username: str, panel_admin: str
) -> InputRichMessage:
    """The shop's account names, each with a copy button."""
    rows: list[tuple[str, str | Verbatim]] = [
        ("تأیید رسید", "بله" if approves_receipts else "خیر"),
        ("وب‌پنل", _account_name(web_username)),
        ("ربات", _account_name(f"@{bot_username}" if bot_username else "")),
        ("ادمین پاسارگارد", _account_name(panel_admin)),
    ]
    return build_rich_report(SHOP_STATS_TITLE, [RichSection(rows=rows)])


def _account_name(value: str) -> Verbatim:
    return Verbatim(value, code=bool(value), ltr=True)


def broadcast_card_rich(card: BroadcastCard) -> InputRichMessage:
    rows: list[tuple[str, str | Verbatim]] = [
        ("🔢 شناسه", f"#{card.log_id}"),
        ("📌 وضعیت", card.status),
        ("🎯 مخاطبان", Verbatim(card.audience)),
        ("✅ موفق", format_number(card.ok_count)),
        ("❌ ناموفق", format_number(card.fail_count)),
        ("❓ نتیجهٔ نامعلوم", format_number(card.review_count)),
        ("👥 کل", format_number(card.total)),
    ]
    sections = [RichSection(rows=rows), RichSection(heading="💬 متن", text=card.text or EMPTY_VALUE)]
    return build_rich_report(BROADCAST_TITLE, sections)


def pg_overview_rich(stats: Mapping[str, Any]) -> InputRichMessage:
    """The same stats as the text overview, one label and value per row; panel values stay plain text."""
    rows = system_stat_rows(dict(stats))
    if not rows:
        return build_rich_report(PG_OVERVIEW_TITLE, [RichSection(text=SYSTEM_STATS_EMPTY)])
    return build_rich_report(PG_OVERVIEW_TITLE, [RichSection(rows=[(label, Verbatim(value)) for label, value in rows])])


def pg_nodes_rich(nodes: Sequence[Any]) -> InputRichMessage:
    """One row per node: its id and name, status and address, as the text list shows them."""
    rows = [_node_row(node) for node in list(nodes)[:PG_NODES_LIMIT] if isinstance(node, Mapping)]
    if not rows:
        return build_rich_report(PG_NODES_TITLE, [RichSection(text=PG_NODES_EMPTY)])
    grid = RichGrid(header=PG_NODES_HEADER, rows=rows, text_columns=frozenset({0, 1, 2}))
    return build_rich_report(PG_NODES_TITLE, [RichSection(grid=grid)])


def _node_row(node: Mapping[str, Any]) -> list[str]:
    node_id = node.get("id")
    name = str(node.get("name") or node.get("address") or node_id)
    address = str(node.get("address") or node.get("host") or EMPTY_VALUE)
    port = node.get("port")
    return [
        f"#{node_id} {name}",
        node_status_fa(node.get("status") or node.get("connection_status")),
        f"{address}:{port}" if port else address,
    ]


def loyalty_overview_rich(metrics: Mapping[str, Any], *, enabled: bool) -> InputRichMessage:
    rows: list[tuple[str, str | Verbatim]] = [("🔘 وضعیت", LOYALTY_STATE_ON if enabled else LOYALTY_STATE_OFF)]
    rows.extend((label, format_number(_whole(metrics.get(key)))) for label, key in LOYALTY_METRICS)
    return build_rich_report(LOYALTY_OVERVIEW_TITLE, [RichSection(rows=rows)])


def _whole(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def active_discounts_rich(discounts: Sequence[DiscountSummary], *, note: str) -> InputRichMessage:
    """The note, then one titled block per discount; titles are staff text and stay plain."""
    sections = [RichSection(text=note)]
    sections.extend(
        RichSection(
            heading=item.title,
            rows=[("نوع", item.mode), ("کاهش", item.reduction), ("دامنه", item.scope), ("پایان", item.ends or EMPTY_VALUE)],
        )
        for item in discounts
    )
    return build_rich_report(DISCOUNTS_TITLE, sections)
