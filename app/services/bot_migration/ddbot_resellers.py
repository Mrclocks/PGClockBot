"""Read the representatives of ddbot: owners of a reseller bot, and buyers of an admin on the panel.

The customers of a reseller bot are not in the main bot's database, so such a representative waits for the owner's
decision even when the others are approved by themselves.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import timezone

from app.services.bot_migration.ddbot_ledger import text_of
from app.services.bot_migration.ddbot_money import Money, decimal_value
from app.services.bot_migration.mysql_dump import Row
from app.services.bot_migration.source_data import (
    BOT_TOKEN,
    SourceData,
    SourceRepresentative,
    clean,
    moment,
    telegram_id,
    toman,
    whole,
)
from app.services.date_display import format_date
from app.services.numbers import to_fa_digits

_Rows = Mapping[str, list[Row]]

LACKS_CUSTOMERS = "مشتری‌ها و کیف پول‌های ربات او در این فایل نبود"
_SUSPENSIONS = {
    "expired": "تاریخش گذشته بود", "insufficient_balance": "موجودی‌اش تمام شده بود",
    "account_not_found": "حسابش در پنل پیدا نشده بود",
}


def _terms(row: Row, money: Money) -> str:
    """Money and fees of a reseller bot, for the owner to carry over by hand."""
    parts = [
        f"{title} {toman(amount)}" for title, column in (("موجودی ربات", "balance"), ("اعتبار", "credit"), ("کارمزد دوره‌ای", "subscription_fee"))
        if (amount := money.signed(row.get(column)))
    ]
    if discount := whole(row.get("discount")):
        parts.append(f"تخفیف {to_fa_digits(discount)}٪")
    return "، ".join(parts)


def _bots(rows: list[Row], money: Money, data: SourceData) -> dict[str, int]:
    """Adds the owners of reseller bots; returns reseller id -> owner."""
    owners: dict[str, int] = {}
    for row in rows:
        owner, name = telegram_id(row.get("owner_id")), clean(row.get("bot_username"), limit=32).lstrip("@")
        if owner is None:
            data.report("shop_without_owner", f"@{name}" if name else "-", "صاحب این ربات نماینده معتبر نیست")
            continue
        owners[clean(row.get("id"))] = owner
        if terms := _terms(row, money):
            data.report("rep_terms", str(owner), f"ربات @{name}: {terms}؛ خودکار منتقل نمی‌شود، بعد از تأیید در حسابش ثبت کنید")
        if owner in data.representatives:
            data.report("rep_terms", str(owner), f"ربات دیگری هم داشت (@{name})؛ هر نماینده اینجا یک ربات دارد")
            continue
        token, suspended = clean(row.get("bot_token")), text_of(row, "suspension_reason")
        reasons = [LACKS_CUSTOMERS, *([f"در ربات قبلی تعلیق بود ({suspended})"] if suspended else [])]
        data.representatives[owner] = SourceRepresentative(
            telegram_id=owner, label="صاحب ربات نمایندگی", bot_username=name or None,
            bot_token=token if BOT_TOKEN.fullmatch(token) else "", hold_reason="؛ ".join(reasons),
        )
    return owners


def _panel_admins(rows: list[Row], money: Money, data: SourceData) -> None:
    with_bot = dict.fromkeys(data.representatives)
    own_panels = {panel.code for panel in data.panels if panel.kind in {"pasarguard", "marzban"}}
    for row in rows:
        owner, admin = telegram_id(row.get("user_id")), clean(row.get("username"), limit=128)
        if clean(row.get("server_id")) not in own_panels:
            data.leave_out("other_panel", "ادمین نمایندگی روی پنلی غیر از پاسارگارد")
            continue
        if owner is None or not admin:
            data.report("bad_user", admin or "-", "آیدی یا ادمین این نماینده ثبت نشده بود")
            continue
        rep = data.representatives.setdefault(owner, SourceRepresentative(telegram_id=owner, label="نماینده با ادمین پنل"))
        if owner in with_bot and not rep.panel_admins:
            data.report("rep_terms", str(owner), f"ربات @{rep.bot_username or '-'} هم داشت؛ بعد از وصل‌کردن ادمینش، ربات را هم دستی وصل کنید")
        rep.panel_admins.append(admin)
        data.report("rep_terms", str(owner), _admin_terms(admin, row, money))


def _admin_terms(admin: str, row: Row, money: Money) -> str:
    limit = decimal_value(row.get("traffic_limit_override")) or decimal_value(row.get("traffic_limit"))
    parts = ["پرداخت به‌اندازهٔ مصرف" if text_of(row, "billing_mode") == "payg" else "پیش‌پرداخت"]
    if limit > 0:
        parts.append(f"سقف {to_fa_digits(f'{limit.normalize():f}')} گیگ")
    if expires_at := moment(row.get("expires_at"), zone=timezone.utc):
        parts.append(f"پایان {format_date(expires_at)}")
    if unbilled := money.paid(row.get("unbilled_amount")):
        parts.append(f"{toman(unbilled)} مصرف فاکتورنشده")
    if text_of(row, "status") not in {"", "active"}:
        reason = text_of(row, "suspension_reason")
        parts.append(f"تعلیق: {_SUSPENSIONS.get(reason, reason[:32] or 'بدون دلیل')}")
    return f"ادمین {admin}: {'، '.join(parts)}"


def _debts(rows: list[Row], owners: Mapping[str, int], money: Money, data: SourceData) -> None:
    debts: defaultdict[str, int] = defaultdict(int)
    for row in rows:
        if clean(row.get("paid")) not in {"", "0"}:
            data.leave_out("rep_charges", "فاکتور تسویه‌شدهٔ ربات نماینده")
            continue
        reseller = clean(row.get("reseller_id"), limit=32)
        debts[str(owners.get(reseller, reseller))] += money.paid(row.get("amount"))
    for subject, amount in debts.items():
        data.report("rep_terms", subject, f"{toman(amount)} فاکتور پرداخت‌نشده دارد؛ در موجودی‌اش حساب نشده است")


def read_resellers(rows: _Rows, money: Money, data: SourceData) -> None:
    """Add the representatives. The panels must be read already."""
    owners = _bots(rows["reseller_bot"], money, data)
    _panel_admins(rows["reseller_panel_subscription"], money, data)
    _debts(rows["reseller_invoice"], owners, money, data)
    data.report_many("rep_products", len(rows["reseller_product"]), "قیمت ویژهٔ ربات‌های نماینده؛ اینجا نماینده برای هر گیگ می‌پردازد")
