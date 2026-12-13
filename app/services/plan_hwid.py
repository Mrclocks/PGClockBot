"""A sales plan's PasarGuard device (HWID) limit: storage, form input and what delivery sends.

The plan's value wins: delivery writes it on every new service (on a template plan as an
edit right after the create), and a renewal freezes it with the rest of the renewal terms.
``panel`` keeps today's behaviour of sending nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.services.device_limit import (
    INVALID_DEVICE_LIMIT_MSG,
    PANEL_DEFAULT,
    UNLIMITED_DEVICES,
    DeviceLimit,
    HwidPolicy,
    device_limit_from_count,
    device_limit_from_panel,
    device_limit_label,
    is_valid_device_count,
    parse_device_limit_text,
)
from app.services.pasarguard import PasarGuardError, build_user_modify_payload
from app.services.pg_quota import PgQuotaError, assert_plan_devices_within_limits

logger = logging.getLogger(__name__)

# Device-list reads answer these when the admin lacks ``hwids.read`` or the panel predates it;
# the write then goes ahead and PasarGuard itself refuses a limit below the device count.
_DEVICE_LIST_UNAVAILABLE = (403, 404)
TERMS_KEY = "hwid_limit"
POLICY_FIELD = "hwid_policy"
LIMIT_FIELD = "hwid_limit"
LIMIT_REQUIRED_MSG = "برای «تعداد مشخص»، سقف دستگاه را بین ۱ و ۱۰۰ وارد کنید"


def plan_device_limit(plan: Any) -> DeviceLimit:
    """The plan's stored device limit; rows from before the column read as ``panel``."""
    policy = getattr(plan, POLICY_FIELD, None) or HwidPolicy.PANEL.value
    try:
        return DeviceLimit(HwidPolicy(policy), getattr(plan, LIMIT_FIELD, None))
    except ValueError as exc:
        # The database check constraint forbids this; refuse rather than guess.
        raise ValueError("سقف دستگاه پلن نامعتبر است؛ پلن را دوباره ذخیره کنید") from exc


def set_plan_device_limit(plan: Any, limit: DeviceLimit) -> None:
    plan.hwid_policy = limit.policy.value
    plan.hwid_limit = limit.limit


def device_limit_from_values(policy: object, limit_text: object) -> DeviceLimit:
    """Build a limit from the policy choice and the number field of a form or an import."""
    try:
        chosen = HwidPolicy(str(policy or HwidPolicy.PANEL.value).strip())
    except ValueError:
        raise ValueError(INVALID_DEVICE_LIMIT_MSG) from None
    if chosen is HwidPolicy.PANEL:
        return PANEL_DEFAULT
    if chosen is HwidPolicy.UNLIMITED:
        return UNLIMITED_DEVICES
    parsed = parse_device_limit_text(None if limit_text is None else str(limit_text))
    if parsed.policy is not HwidPolicy.LIMIT:
        raise ValueError(LIMIT_REQUIRED_MSG)
    return parsed


def device_limit_from_form(form: Mapping[str, Any]) -> DeviceLimit | None:
    """The form's choice, or ``None`` when the form has no device field (keep the plan's)."""
    if POLICY_FIELD not in form:
        return None
    return device_limit_from_values(form.get(POLICY_FIELD), form.get(LIMIT_FIELD))


def form_template_id(mode: object, raw: object) -> int | None:
    """The template a plan form chose, or ``None`` for a group plan or an unreadable id."""
    text = str(raw or "").strip()
    return int(text) if str(mode) == "template" and text.isdigit() else None


async def resolve_plan_device_limit(
    staff: dict | None,
    form: Mapping[str, Any],
    *,
    current: DeviceLimit,
    template_id: int | None,
    label: str,
    session: Any,
) -> DeviceLimit:
    """The device limit a plan form saves, checked against the staff's PasarGuard role.

    A form without the device field keeps ``current``. Raises ``ValueError`` with a safe
    Persian message.
    """
    requested = device_limit_from_form(form)
    limit = current if requested is None else requested
    await _check_for_staff(staff, limit, template_id=template_id, label=label, session=session)
    return limit


async def _check_for_staff(
    staff: dict | None, limit: DeviceLimit, *, template_id: int | None, label: str, session: Any
) -> None:
    if not staff:
        return
    try:
        await assert_plan_devices_within_limits(staff, limit, template_id=template_id, label=label, session=session)
    except PgQuotaError as exc:
        raise ValueError(exc.message) from exc


BOT_DEVICE_PROMPT = (
    "سقف دستگاه (HWID) پلن را بفرستید:\n"
    "• یک عدد بین ۱ و ۱۰۰: همان تعداد دستگاه\n"
    "• <code>0</code>: نامحدود\n"
    "• <code>-</code>: پیش‌فرض پنل (تمپلیت، نقش یا تنظیمات پاسارگارد)"
)


def device_limit_from_bot_text(text: str | None) -> DeviceLimit:
    """Bot input: ``-`` is the panel default (a chat message cannot be empty)."""
    raw = (text or "").strip()
    if raw in {"-", "—", "ـ"}:
        return PANEL_DEFAULT
    if not raw:
        raise ValueError(INVALID_DEVICE_LIMIT_MSG)
    return parse_device_limit_text(raw)


async def change_plan_device_limit(
    staff: dict | None, plan: Any, limit: DeviceLimit, *, session: Any
) -> None:
    """Set a saved plan's device limit after checking it against the staff's role (``ValueError``)."""
    template_id = getattr(plan, "pg_template_id", None) or None
    await _check_for_staff(staff, limit, template_id=template_id, label="پلن", session=session)
    set_plan_device_limit(plan, limit)


def plan_device_status(plan: Any) -> str:
    """Operator-facing text, including the panel default."""
    return device_limit_label(plan_device_limit(plan))


def plan_hwid_value(plan: Any) -> int | None:
    """The ``hwid_limit`` delivery writes: ``None`` sends nothing, ``0`` is unlimited.

    On a group plan it goes into the create payload; on a template plan it is written
    right after the create, and ``None`` keeps the template's value.
    """
    return plan_device_limit(plan).panel_value


def template_followup_payload(
    plan: Any, *, is_custom: bool, data_limit: int | None, expire_ts: int | None
) -> dict[str, Any]:
    """The edit written right after a template create; empty when the template's values stand.

    A template brings its own volume, expiry and device limit. A custom order paid for its
    own volume and expiry, and a plan with its own device limit overrides the template's.
    """
    if not getattr(plan, "pg_template_id", None):
        return {}
    hwid = plan_hwid_value(plan)
    if is_custom:
        return build_user_modify_payload(data_limit=data_limit, expire_ts=expire_ts, hwid_limit=hwid)
    if hwid is None:
        return {}
    return build_user_modify_payload(hwid_limit=hwid)


def plan_device_label(plan: Any) -> str | None:
    """Customer-facing text («۲ دستگاه» / «نامحدود»), or ``None`` when the plan sets nothing."""
    limit = plan_device_limit(plan)
    return None if limit.policy is HwidPolicy.PANEL else device_limit_label(limit)


def device_limit_export(plan: Any) -> dict[str, Any]:
    limit = plan_device_limit(plan)
    return {POLICY_FIELD: limit.policy.value, LIMIT_FIELD: limit.limit}


def device_limit_from_import(raw: Mapping[str, Any]) -> DeviceLimit:
    """Bundles exported before device limits carry no field and import as ``panel``."""
    return device_limit_from_values(raw.get(POLICY_FIELD), raw.get(LIMIT_FIELD))


def terms_hwid_limit(terms: Mapping[str, Any]) -> int | None:
    """The device limit frozen on renewal terms; ``None`` (or terms from before) sends nothing."""
    value = terms.get(TERMS_KEY)
    return value if is_valid_device_count(value) else None


def renewal_device_terms(plan: Any) -> dict[str, int]:
    """The device limit to freeze on renewal terms (empty when the plan sets none)."""
    hwid_limit = plan_hwid_value(plan)
    return {} if hwid_limit is None else {TERMS_KEY: hwid_limit}


def renewal_device_payload(terms: Mapping[str, Any]) -> dict[str, int]:
    """The device part of a renewal's panel write (empty: the user's own limit stays)."""
    hwid_limit = terms_hwid_limit(terms)
    return {} if hwid_limit is None else {"hwid_limit": hwid_limit}


def renewal_device_summary(
    current_value: object, terms: Mapping[str, Any]
) -> tuple[list[tuple[str, str]], list[str]]:
    """Preview row and warning for the device limit a renewal writes.

    The warning appears when the new limit is lower than the current one (or the current
    one is unlimited or the panel default): extra devices are reset at renewal.
    """
    hwid_limit = terms_hwid_limit(terms)
    if hwid_limit is None:
        return [], []
    rows = [("دستگاه پس از تمدید", device_limit_label(device_limit_from_count(hwid_limit)))]
    current = device_limit_from_panel(current_value)
    lowers = hwid_limit > 0 and not (current.policy is HwidPolicy.LIMIT and current.limit <= hwid_limit)
    if not lowers:
        return rows, []
    return rows, [
        f"⚠️ این پلن حداکثر {device_limit_label(device_limit_from_count(hwid_limit))} دارد؛ "
        "اگر دستگاه بیشتری به سرویس وصل شده باشد، دستگاه‌ها بازنشانی می‌شوند و باید دوباره متصل شوید."
    ]


async def make_room_for_device_limit(pg: Any, pg_user_id: int, hwid_limit: int | None) -> bool:
    """Reset the user's devices when more are registered than the limit about to be written.

    PasarGuard refuses to lower a limit below the registered device count, which would fail
    a paid renewal; the plan's limit wins, so the devices are cleared and the customer's apps
    register again up to the new limit. Safe to repeat. True when devices were reset.
    """
    if hwid_limit is None or hwid_limit <= 0:
        return False
    try:
        listing = await pg.get_user_hwids(int(pg_user_id))
    except PasarGuardError as exc:
        if exc.status_code in _DEVICE_LIST_UNAVAILABLE:
            logger.info("Device list of PasarGuard user %s unavailable (%s)", pg_user_id, exc.status_code)
            return False
        raise
    count = listing.get("count") if isinstance(listing, Mapping) else None
    if not isinstance(count, int) or isinstance(count, bool) or count <= hwid_limit:
        return False
    await pg.reset_user_hwids(int(pg_user_id))
    logger.info("Reset %s devices of PasarGuard user %s for a limit of %s", count, pg_user_id, hwid_limit)
    return True
