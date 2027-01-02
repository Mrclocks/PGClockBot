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
    "money_unit": ("واحد پول ربات قبلی", True),
    "two_owners": ("سرویس با چند صاحب", True),
    "negative_balance": ("موجودی منفی مشتری", True),
    "bad_balance": ("موجودی نامعتبر", True),
    "rep_debt": ("بدهی نماینده", True),
    "rep_has_admin": ("نماینده با ادمین پاسارگارد", True),
    "rep_on_hold": ("نمایندهٔ متوقف‌شده", True),
    "rep_expiry": ("نمایندگی مدت‌دار", True),
    "shop_balances_missing": ("موجودی مشتری‌های ربات نماینده", True),
    "rep_terms": ("حساب نماینده", True),
    "link_domain": ("دامنهٔ لینک اشتراک", True),
    "customer_discount": ("تخفیف شخصی یا گروهی", True),
    "custom_plan": ("پلن با حجم دلخواه", True),
    "bot_links": ("لینک روی دامنهٔ ربات قبلی", True),
    "pending_payment": ("پرداخت تأییدنشده", True),
    "queued_renewal": ("تمدید رزروشدهٔ اعمال‌نشده", True),
    "referral_income": ("درآمد زیرمجموعهٔ پرداخت‌نشده", True),
    "order_in_doubt": ("سفارش تعیین‌تکلیف‌نشده", True),
    "unknown_status": ("وضعیت ناشناخته", True),
    "open_request": ("درخواست بی‌جواب", True),
    "open_tickets": ("تیکت باز", True),
    "plan_off": ("پلن غیرفعال", True),
    "plan_resets": ("پلن با ریست دوره‌ای", True),
    "bad_user": ("کاربر نامعتبر", True),
    "bad_service": ("سرویس بی‌صاحب", True),
    "shop_without_owner": ("ربات نمایندهٔ بی‌صاحب", True),
    "no_plan": ("سرویس بدون پلن", False),
    "plan_categories": ("پلن با چند دسته", False),
    "address_limit": ("محدودیت آی‌پی پلن", True),
    "bad_plan": ("پلن بی‌نام", False),
    "bad_phone": ("شمارهٔ نامعتبر", False),
    "not_on_panel": ("سرویسی که در پنل نیست", False),
    "other_panel": ("سرویس پنل دیگر", False),
    "plan_other_panel": ("پلن پنل دیگر", False),
    "rep_products": ("محصول ویژهٔ نماینده", False),
    "personal_code": ("کد تخفیف شخصی", False),
    "code_skipped": ("کد منتقل‌نشده", False),
    "cards_skipped": ("کارت منتقل‌نشده", False),
    "deleted_shop": ("ربات نمایندهٔ حذف‌شده", False),
    "made_by_hand": ("تنظیمی که خودتان می‌سازید", False),
    "removed_services": ("سرویس حذف‌شده", False),
    "merged_services": ("سرویس تکراری", False),
    "lost_referrer": ("معرف حذف‌شده", False),
    "orphan_history": ("سابقهٔ بی‌صاحب", False),
    "admin_adjustments": ("تغییر دستی موجودی", False),
    "service_events": ("رویداد سرویس", False),
    "open_invoices": ("فاکتور پرداخت‌نشده", False),
    "unpaid_orders": ("سفارش پرداخت‌نشده", False),
    "failed_payments": ("پرداخت ناموفق", False),
    "refunded_orders": ("سفارش برگشت‌خورده", False),
    "unpriced_orders": ("خرید با مبلغ نامعلوم", False),
    "unpriced_payments": ("پرداخت با مبلغ نامعلوم", False),
    "rep_charges": ("کسر موجودی نماینده", False),
    "test_payments": ("پرداخت آزمایشی", False),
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
    lines = Counter(issue.kind for issue in issues)
    counts: Counter[str] = Counter()
    examples: dict[str, str] = {}
    for issue in issues:
        counts[issue.kind] += issue.count
        examples.setdefault(issue.kind, issue.detail if lines[issue.kind] == 1 else "")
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
