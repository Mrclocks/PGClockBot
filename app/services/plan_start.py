"""When a sales plan's service period starts: at purchase, or at the customer's first connection.

A group plan set to start at the first connection creates its PasarGuard user «on hold»: no
expiry, the plan's period as ``on_hold_expire_duration`` and, when the plan caps it, the
longest wait as ``on_hold_timeout``. PasarGuard starts the clock at the first connection, or
when the wait ends; what it does then (start, disable or delete) is its own «on-hold timeout»
setting.

A template plan takes its start from the template, and a plan with an unlimited period has
nothing to start, so both create an ordinary user whatever the plan stores. A renewal already
keeps a waiting service waiting and a started one running (``service_renewals``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.numbers import normalize_number_text, to_fa_digits
from app.services.pasarguard import OnHoldStart
from app.services.pg_quota import PgQuotaError, assert_plan_start_within_limits

SECONDS_PER_DAY = 86400
MAX_WAIT_DAYS = 365
# The bot's one-tap choices for the longest wait; the web form takes any day count in range.
WAIT_DAY_CHOICES = (3, 7, 14, 30, 60, 90)
POLICY_FIELD = "start_policy"
WAIT_FIELD = "first_connect_wait_days"
AT_PURCHASE_VALUE = "purchase"
FIRST_CONNECT_VALUE = "first_connect"
EXPORT_FLAG = "start_on_first_connect"
INVALID_POLICY_MSG = "زمان شروع سرویس نامعتبر است"
INVALID_WAIT_MSG = f"حداکثر انتظار باید عدد صحیح روز بین ۱ و {to_fa_digits(MAX_WAIT_DAYS)} باشد"
WAIT_HELP = (
    "اگر مشتری تا پایان این مهلت وصل نشود، پاسارگارد طبق تنظیم «on-hold timeout» خودش "
    "سرویس را شروع، غیرفعال یا حذف می‌کند."
)

# PasarGuard serves a host only to the user statuses ticked in its Status field, so a waiting
# service gets an empty subscription, and never starts, unless the hosts include on_hold.
HOST_STATUS_NOTE = (
    "مهم: در پاسارگارد، بخش Status هر هاستی که مشتری از آن وصل می‌شود باید «On Hold» را هم داشته باشد. "
    "وگرنه لینک اشتراکِ سرویس در انتظار هیچ کانفیگی ندارد، مشتری نمی‌تواند وصل شود "
    "و زمان سرویس هیچ‌وقت شروع نمی‌شود."
)


@dataclass(frozen=True, slots=True)
class PlanStart:
    """A plan's start choice; ``wait_days`` is ``None`` for no cap on the wait."""

    on_first_connect: bool = False
    wait_days: int | None = None

    def __post_init__(self) -> None:
        if self.wait_days is not None and not is_valid_wait_days(self.wait_days):
            raise ValueError(INVALID_WAIT_MSG)

    @property
    def wait_seconds(self) -> int | None:
        return None if self.wait_days is None else self.wait_days * SECONDS_PER_DAY


AT_PURCHASE = PlanStart()


def is_valid_wait_days(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_WAIT_DAYS


def plan_start(plan: Any) -> PlanStart:
    """The plan's stored choice; rows from before the columns read as «at purchase»."""
    try:
        return PlanStart(
            bool(getattr(plan, "start_on_first_connect", False)), getattr(plan, "first_connect_wait_days", None)
        )
    except ValueError as exc:
        # The database check constraint forbids this; refuse rather than guess.
        raise ValueError("حداکثر انتظار پلن نامعتبر است؛ پلن را دوباره ذخیره کنید") from exc


def set_plan_start(plan: Any, start: PlanStart) -> None:
    plan.start_on_first_connect = start.on_first_connect
    plan.first_connect_wait_days = start.wait_days


def start_applies(plan: Any) -> bool:
    """True when delivery creates this plan's service waiting for its first connection."""
    return (
        plan_start(plan).on_first_connect
        and not getattr(plan, "pg_template_id", None)
        and int(getattr(plan, "duration_days", 0) or 0) > 0
    )


def delivery_on_hold(plan: Any, *, now_ts: int) -> OnHoldStart | None:
    """The on-hold fields a new service of ``plan`` gets; ``None`` starts it at once."""
    if not start_applies(plan):
        return None
    start = plan_start(plan)
    timeout = start.wait_seconds
    return OnHoldStart(
        duration_seconds=int(plan.duration_days) * SECONDS_PER_DAY,
        timeout_ts=None if timeout is None else int(now_ts) + timeout,
    )


def delivery_wait_seconds(plan: Any) -> int | None:
    """The longest wait the delivery gate checks against the role (``None``: none is sent)."""
    return plan_start(plan).wait_seconds if start_applies(plan) else None


def parse_wait_days(text: object) -> int | None:
    """A typed or posted wait in days; empty is no cap. Only whole days in range are taken."""
    raw = normalize_number_text(None if text is None else str(text))
    if not raw:
        return None
    if not raw.isdigit() or not is_valid_wait_days(int(raw)):
        raise ValueError(INVALID_WAIT_MSG)
    return int(raw)


def start_from_values(policy: object, wait: object) -> PlanStart:
    """Build a start from the policy choice and the wait field of a form or an import."""
    choice = str(policy or AT_PURCHASE_VALUE).strip()
    if choice not in {AT_PURCHASE_VALUE, FIRST_CONNECT_VALUE}:
        raise ValueError(INVALID_POLICY_MSG)
    # The wait is kept with «at purchase» too, so switching back brings the same cap.
    return PlanStart(choice == FIRST_CONNECT_VALUE, parse_wait_days(wait))


def start_from_form(form: Mapping[str, Any]) -> PlanStart | None:
    """The form's choice, or ``None`` when the form has no start field (keep the plan's)."""
    if POLICY_FIELD not in form:
        return None
    return start_from_values(form.get(POLICY_FIELD), form.get(WAIT_FIELD))


async def check_start_for_staff(
    staff: dict | None,
    start: PlanStart,
    *,
    template_id: int | None,
    duration_days: int,
    label: str,
    session: Any,
) -> None:
    """Refuse (``ValueError``) a start whose longest wait the staff's PasarGuard role refuses.

    Only a start delivery will use is checked: a template plan or an unlimited period sends
    no on-hold fields.
    """
    if not staff or not start.on_first_connect or template_id is not None or int(duration_days or 0) <= 0:
        return
    try:
        await assert_plan_start_within_limits(staff, wait_seconds=start.wait_seconds, label=label, session=session)
    except PgQuotaError as exc:
        raise ValueError(exc.message) from exc


async def resolve_plan_start(
    staff: dict | None,
    form: Mapping[str, Any],
    *,
    current: PlanStart,
    template_id: int | None,
    duration_days: int,
    label: str,
    session: Any,
) -> PlanStart:
    """The start a plan form saves, checked against the staff's role; a form without the field keeps ``current``."""
    requested = start_from_form(form)
    start = current if requested is None else requested
    await check_start_for_staff(
        staff, start, template_id=template_id, duration_days=duration_days, label=label, session=session
    )
    return start


async def change_plan_start(staff: dict | None, plan: Any, start: PlanStart, *, session: Any) -> None:
    """Set a saved plan's start after checking it against the staff's role (``ValueError``)."""
    await check_start_for_staff(
        staff,
        start,
        template_id=getattr(plan, "pg_template_id", None) or None,
        duration_days=int(getattr(plan, "duration_days", 0) or 0),
        label="پلن",
        session=session,
    )
    set_plan_start(plan, start)


def wait_label(wait_days: int | None) -> str:
    return "بدون سقف" if wait_days is None else f"{to_fa_digits(wait_days)} روز"


def plan_start_status(plan: Any) -> str:
    """Operator-facing text, including why a stored first-connection start has no effect."""
    start = plan_start(plan)
    if not start.on_first_connect:
        return "از لحظهٔ خرید"
    if getattr(plan, "pg_template_id", None):
        return "طبق تمپلیت (شروع از اولین اتصال فقط برای پلن گروهی است)"
    if int(getattr(plan, "duration_days", 0) or 0) <= 0:
        return "از لحظهٔ خرید (مدت نامحدود است)"
    return f"از اولین اتصال · حداکثر انتظار: {wait_label(start.wait_days)}"


def customer_start_label(plan: Any) -> str | None:
    """Customer-facing text when the service waits for the first connection; else ``None``."""
    return "از اولین اتصال" if start_applies(plan) else None


def start_export(plan: Any) -> dict[str, Any]:
    start = plan_start(plan)
    return {EXPORT_FLAG: start.on_first_connect, WAIT_FIELD: start.wait_days}


def start_from_import(raw: Mapping[str, Any]) -> PlanStart:
    """Bundles exported before this feature carry no field and import as «at purchase»."""
    flag = raw.get(EXPORT_FLAG, False)
    wait = raw.get(WAIT_FIELD)
    if not isinstance(flag, bool) or (wait is not None and not is_valid_wait_days(wait)):
        raise ValueError(INVALID_WAIT_MSG if isinstance(flag, bool) else INVALID_POLICY_MSG)
    return PlanStart(flag, wait)
