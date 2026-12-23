"""The list of everything that did not move by itself, for the check page and as a spreadsheet file."""

from __future__ import annotations

import csv
import io
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from app.services.bot_migration.source_data import Issue

# kind -> (title, needs the operator's attention)
KINDS: dict[str, tuple[str, bool]] = {
    "two_owners": ("سرویس با چند صاحب", True),
    "negative_balance": ("موجودی منفی مشتری", True),
    "bad_balance": ("موجودی نامعتبر", True),
    "rep_debt": ("بدهی نماینده", True),
    "rep_has_admin": ("نماینده با ادمین پاسارگارد", True),
    "shop_balances_missing": ("موجودی مشتری‌های ربات نماینده", True),
    "pending_payment": ("پرداخت تأییدنشده", True),
    "open_tickets": ("تیکت باز", True),
    "plan_off": ("پلن غیرفعال", True),
    "plan_resets": ("پلن با ریست دوره‌ای", True),
    "bad_user": ("کاربر نامعتبر", True),
    "bad_service": ("سرویس بی‌صاحب", True),
    "not_on_panel": ("سرویسی که در پنل نیست", False),
    "other_panel": ("سرویس پنل دیگر", False),
    "plan_other_panel": ("پلن پنل دیگر", False),
    "rep_products": ("محصول ویژهٔ نماینده", False),
    "personal_code": ("کد تخفیف شخصی", False),
    "code_skipped": ("کد منتقل‌نشده", False),
    "cards_skipped": ("کارت منتقل‌نشده", False),
    "deleted_shop": ("ربات نمایندهٔ حذف‌شده", False),
}
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True, slots=True)
class IssueGroup:
    kind: str
    title: str
    count: int
    needs_attention: bool
    example: str


def group_issues(issues: Sequence[Issue]) -> list[IssueGroup]:
    """One line per kind, the ones that need a decision first."""
    counts = Counter(issue.kind for issue in issues)
    examples: dict[str, str] = {}
    for issue in issues:
        examples.setdefault(issue.kind, issue.detail if counts[issue.kind] == 1 else "")
    groups = [
        IssueGroup(kind, *KINDS.get(kind, (kind, False))[:1], count, KINDS.get(kind, (kind, False))[1], examples[kind])
        for kind, count in counts.items()
    ]
    order = {kind: index for index, kind in enumerate(KINDS)}
    return sorted(groups, key=lambda group: order.get(group.kind, len(order)))


def _cell(value: str) -> str:
    """Text that a spreadsheet would run as a formula stays text."""
    return f"'{value}" if value.startswith(_FORMULA_STARTS) else value


def issues_csv(issues: Sequence[Issue]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["نوع", "مورد", "توضیح"])
    for issue in issues:
        writer.writerow([_cell(KINDS.get(issue.kind, (issue.kind, False))[0]), _cell(issue.subject), _cell(issue.detail)])
    # The mark makes Excel read the file as UTF-8.
    return "\ufeff" + buffer.getvalue()
