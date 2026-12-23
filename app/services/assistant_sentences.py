"""One ready Persian sentence per result, so a plain request needs no second model step, or no model at all.

Each sentence is built from the result the tool returned, never from what a model wrote.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from app.services.assistant_queries import ROWS_MAX
from app.services.numbers import to_fa_digits

Data = Mapping[str, object]
Arguments = Mapping[str, object]

NOTHING = "موردی پیدا نشد."
_PERIODS = {"today": "امروز", "yesterday": "دیروز", "week": "۷ روز اخیر", "month": "۳۰ روز اخیر"}
_SERVICES = {
    "active": "سرویس فعال است", "expired": "سرویس تمام شده است", "volume_low": "سرویس حجمش رو به پایان است",
    "volume_finished": "سرویس حجمش تمام شده است", "disabled": "سرویس غیرفعال است",
}
_ORDERS = {
    "pending": "در انتظار پرداخت", "awaiting_receipt": "منتظر رسید", "awaiting_approval": "منتظر تأیید", "paid": "پرداخت‌شده",
    "delivering": "در حال تحویل", "delivered": "تحویل‌شده", "rejected": "ردشده", "cancelled": "لغوشده",
}
_PAYMENTS = {"pending": "رسید منتظر بررسی", "approved": "پرداخت تأییدشده", "rejected": "پرداخت ردشده", "voided": "پرداخت باطل‌شده"}
_TICKETS = {"waiting": "تیکت منتظر جواب", "answered": "تیکت جواب‌داده‌شده", "closed": "تیکت بسته"}
_CUSTOMERS = {"blocked": "مشتری مسدود است", "no_service": "مشتری سرویسی ندارد"}


def _fa(value: object) -> str:
    return to_fa_digits(str(value).strip("\u200f"))


def _counted(data: Data, text: str) -> str:
    """«۲۳ … است؛ ۸ مورد آخر را می‌بینید.»: the count, and what part of it is on the screen."""
    total = int(data["total"])  # type: ignore[call-overload]
    if not total:
        return NOTHING
    more = f" {_fa(ROWS_MAX)} مورد را می‌بینید." if total > ROWS_MAX else ""
    return f"{_fa(total)} {text}.{more}"


def _when(arguments: Arguments) -> str:
    label = _PERIODS.get(str(arguments.get("period")))
    return f"، {label}" if label else ""


def _customers(data: Data, arguments: Arguments) -> str:
    return _counted(data, _CUSTOMERS.get(str(arguments.get("state")), "مشتری پیدا شد"))


def _customer(data: Data, _arguments: Arguments) -> str:
    services = len(data["services"])  # type: ignore[arg-type]
    return f"{data['name']}: {_fa(services)} سرویس، {_fa(data['orders_total'])} سفارش، کیف پول {_fa(data['wallet'])}."


def _services(data: Data, arguments: Arguments) -> str:
    if arguments.get("state") == "expiring":
        return _counted(data, f"سرویس تا {_fa(arguments['days'])} روز دیگر تمام می‌شود")
    return _counted(data, _SERVICES.get(str(arguments.get("state")), "سرویس پیدا شد"))


def _orders(data: Data, arguments: Arguments) -> str:
    label = _ORDERS.get(str(arguments.get("status")))
    text = f"سفارش{f' {label}' if label else ''}{_when(arguments)}، جمعاً {_fa(data['total_amount'])}"
    return _counted(data, text)


def _payments(data: Data, arguments: Arguments) -> str:
    label = _PAYMENTS.get(str(arguments.get("status")), "پرداخت")
    return _counted(data, f"{label}{_when(arguments)}، جمعاً {_fa(data['total_amount'])}")


def _tickets(data: Data, arguments: Arguments) -> str:
    return _counted(data, _TICKETS.get(str(arguments.get("status")), "تیکت پیدا شد"))


def _report(data: Data, _arguments: Arguments) -> str:
    return (
        f"فروش {data['period']}: {_fa(data['revenue'])} از {_fa(data['delivered_orders'])} سفارش تحویل‌شده. "
        f"{_fa(data['new_customers'])} مشتری تازه آمده است."
    )


def _places(data: Data, _arguments: Arguments) -> str:
    places = data["places"]
    return f"اینجاست: {places[0]['where']}" if places else NOTHING  # type: ignore[index]


def _plans(data: Data, arguments: Arguments) -> str:
    state = {"active": "پلن فعال دارید", "inactive": "پلن خاموش دارید"}.get(str(arguments.get("state")), "پلن دارید")
    return _counted(data, state)


def _settings(data: Data, arguments: Arguments) -> str:
    rows = data["settings"]
    if not rows:
        return NOTHING
    if isinstance(rows[0], str):  # type: ignore[index]
        state = "روشن" if arguments.get("state") == "on" else "خاموش"
        return f"{_fa(data['total'])} گزینه {state} است: {'، '.join(rows)}."  # type: ignore[arg-type]
    if len(rows) == 1:  # type: ignore[arg-type]
        return f"«{rows[0]['label']}»: {rows[0]['value']}."  # type: ignore[index]
    return "این تنظیم‌ها به آن می‌خورند:"


def _resellers(data: Data, _arguments: Arguments) -> str:
    return _counted(data, "نماینده دارید")


def _top(data: Data, arguments: Arguments) -> str:
    rows = data["top"]
    if not rows:
        return NOTHING
    what = "پرفروش‌ترین پلن" if arguments.get("by") == "plan" else "بهترین مشتری"
    best = rows[0]  # type: ignore[index]
    return f"{what}{_when(arguments)}: «{best['name']}» با {_fa(best['sales'])} فروش و {_fa(best['amount'])}."


def _panel(data: Data, _arguments: Arguments) -> str:
    broken = data["nodes_with_problem"]
    nodes = f" مشکل در نود: {'، '.join(broken)}." if broken else " همهٔ نودهای روشن وصل‌اند."  # type: ignore[arg-type]
    return (
        f"پاسارگارد {_fa(data['users_total'])} کاربر دارد: {_fa(data['active'])} فعال، {_fa(data['online'])} آنلاین، "
        f"{_fa(data['expired'])} منقضی، {_fa(data['volume_finished'])} اتمام حجم و {_fa(data['disabled'])} غیرفعال."
        f"{nodes if data['nodes_total'] else ''}"
    )


_SENTENCES: dict[str, Callable[[Data, Arguments], str]] = {
    "find_customers": _customers, "customer_details": _customer, "find_services": _services, "find_orders": _orders,
    "find_payments": _payments, "find_tickets": _tickets, "sales_report": _report, "find_places": _places,
    "find_plans": _plans, "find_settings": _settings, "find_resellers": _resellers, "top_sellers": _top,
    "panel_status": _panel,
}


def sentence_of(tool: str, data: Data, arguments: Arguments) -> str:
    return _SENTENCES[tool](data, arguments)


def is_empty(data: Data) -> bool:
    """Nothing was found, so a model may still want to look another way."""
    return data.get("total") == 0 or data.get("places") == []
