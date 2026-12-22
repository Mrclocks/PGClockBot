"""Creating and editing a PasarGuard user template from the web form.

PasarGuard ignores an empty volume, period, prefix or suffix when a template is edited, so clearing one is sent as
``0`` or an empty text. An edit sends only what changed, which leaves the settings this form does not show alone.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.services.device_limit import DeviceLimit, device_limit_from_panel
from app.services.numbers import parse_float
from app.services.pasarguard import as_list
from app.services.pg_form_numbers import BYTES_PER_GB, NO_RESET, gigabytes_to_bytes, number_text, reset_strategy
from app.services.plan_hwid import device_limit_from_form
from app.services.plan_start import SECONDS_PER_DAY, WAIT_FIELD, start_from_form
from app.services.plans_catalog import filter_groups_for_staff

ACTIVE = "active"
ON_HOLD = "on_hold"
MAX_PERIOD_SECONDS = 2_147_483_647
AFFIX_MAX = 20
NAME_MAX = 64
GROUP_FIELD_PREFIX = "g_"
# Posted by the form that has the switch, so an unticked box is told apart from a form without one.
ENABLED_MARKER = "has_enabled"

NAME_MSG = "نام تمپلیت را وارد کنید"
VOLUME_MSG = "حجم تمپلیت نامعتبر است"
PERIOD_MSG = "مدت تمپلیت نامعتبر است"
AFFIX_MSG = "پیشوند و پسوند فقط حرف انگلیسی، عدد و - _ @ . می‌پذیرند؛ حداکثر ۲۰ نویسه و بدون دو علامت پشت هم"
GROUPS_MSG = "حداقل یک گروه انتخاب کنید"
GROUP_SCOPE_MSG = "گروه خارج از دسترسی شماست"
ON_HOLD_PERIOD_MSG = "برای شروع از اولین اتصال، مدت تمپلیت نمی‌تواند نامحدود باشد"

_AFFIX = re.compile(r"[A-Za-z0-9\-_@.]+")
_DOUBLE_SIGN = re.compile(r"[-_@.]{2,}")


@dataclass(frozen=True, slots=True)
class TemplateValues:
    """What the form shows; the defaults are those of a new template."""

    name: str = ""
    volume_gb: str = "30"
    period_days: str = "30"
    devices: DeviceLimit = field(default_factory=lambda: device_limit_from_panel(None))
    on_first_connect: bool = False
    wait_days: str = ""
    reset_period: str = NO_RESET
    prefix: str = ""
    suffix: str = ""
    group_ids: frozenset[int] = frozenset()
    is_enabled: bool = True


def template_values(template: Mapping[str, Any]) -> TemplateValues:
    wait = int(template.get("on_hold_timeout") or 0)
    return TemplateValues(
        name=str(template.get("name") or ""),
        volume_gb=number_text(int(template.get("data_limit") or 0) / BYTES_PER_GB),
        period_days=number_text(int(template.get("expire_duration") or 0) / SECONDS_PER_DAY),
        devices=device_limit_from_panel(template.get("hwid_limit")),
        on_first_connect=template.get("status") == ON_HOLD,
        wait_days=number_text(wait / SECONDS_PER_DAY) if wait else "",
        reset_period=str(template.get("data_limit_reset_strategy") or NO_RESET),
        prefix=str(template.get("username_prefix") or ""),
        suffix=str(template.get("username_suffix") or ""),
        group_ids=frozenset(int(group_id) for group_id in template.get("group_ids") or []),
        is_enabled=not template.get("is_disabled"),
    )


def _text(form: Mapping[str, Any], key: str) -> str:
    return str(form.get(key) or "").strip()


def _name(text: str) -> str:
    if not text or len(text) > NAME_MAX:
        raise ValueError(NAME_MSG if not text else f"نام تمپلیت حداکثر {NAME_MAX} نویسه است")
    return text


def _period_seconds(text: str) -> int:
    try:
        seconds = parse_float(text or "0") * SECONDS_PER_DAY
    except ValueError:
        raise ValueError(PERIOD_MSG) from None
    if not 0 <= seconds <= MAX_PERIOD_SECONDS:  # also refuses NaN
        raise ValueError(PERIOD_MSG)
    return int(seconds)


def _affix(text: str) -> str:
    if text and (len(text) > AFFIX_MAX or not _AFFIX.fullmatch(text) or _DOUBLE_SIGN.search(text)):
        raise ValueError(AFFIX_MSG)
    return text


def _group_ids(form: Mapping[str, Any]) -> set[int]:
    chosen = (str(value) for key, value in form.items() if str(key).startswith(GROUP_FIELD_PREFIX))
    return {int(value) for value in chosen if value.isascii() and value.isdigit()}


def _start_terms(form: Mapping[str, Any], shown: TemplateValues) -> dict[str, Any]:
    # An unchanged wait is not read: it may be one this form could not produce, such as half a day.
    wait_changed = _text(form, WAIT_FIELD) != shown.wait_days
    start = start_from_form(form if wait_changed else {**form, WAIT_FIELD: ""})
    if start is None:
        return {}
    terms: dict[str, Any] = {}
    if start.on_first_connect != shown.on_first_connect:
        terms["status"] = ON_HOLD if start.on_first_connect else ACTIVE
    if start.on_first_connect and wait_changed:
        terms["on_hold_timeout"] = start.wait_seconds or 0
    return terms


def _changed_terms(form: Mapping[str, Any], shown: TemplateValues) -> dict[str, Any]:
    """The posted values that differ from ``shown``; a field the form does not have is not a change."""
    readers = (
        ("name", "name", shown.name, _name),
        ("data_limit_gb", "data_limit", shown.volume_gb, lambda text: gigabytes_to_bytes(text or "0", message=VOLUME_MSG)),
        ("expire_days", "expire_duration", shown.period_days, _period_seconds),
        ("username_prefix", "username_prefix", shown.prefix, _affix),
        ("username_suffix", "username_suffix", shown.suffix, _affix),
        ("data_limit_reset_strategy", "data_limit_reset_strategy", shown.reset_period, reset_strategy),
    )
    terms = {
        term: read(_text(form, name)) for name, term, value, read in readers
        if name in form and _text(form, name) != value
    }
    devices = device_limit_from_form(form)
    if devices is not None and devices != shown.devices:
        terms["hwid_limit"] = devices.panel_value
    is_enabled = bool(_text(form, "is_enabled"))
    if ENABLED_MARKER in form and is_enabled != shown.is_enabled:
        terms["is_disabled"] = not is_enabled
    return {**terms, **_start_terms(form, shown)}


def template_create_payload(form: Mapping[str, Any]) -> dict[str, Any]:
    """Body for ``POST /api/user_template``; raises ``ValueError`` with a Persian message."""
    group_ids = _group_ids(form)
    if not group_ids:
        raise ValueError(GROUPS_MSG)
    blank = TemplateValues(volume_gb="0", period_days="0")
    payload = {
        "name": _name(_text(form, "name")), "group_ids": sorted(group_ids),
        "data_limit": 0, "expire_duration": 0, "hwid_limit": None, "status": ACTIVE,
        **_changed_terms(form, blank),
    }
    if payload["status"] == ON_HOLD:
        payload.setdefault("on_hold_timeout", 0)
        if not payload["expire_duration"]:
            raise ValueError(ON_HOLD_PERIOD_MSG)
    return payload


def template_edit_payload(
    template: Mapping[str, Any], form: Mapping[str, Any], visible_group_ids: set[int]
) -> dict[str, Any]:
    """Body for ``PUT /api/user_template/{id}`` with only what changed; ``{}`` when nothing did.

    ``visible_group_ids`` are the groups the form offered. A group of the template outside them stays.
    """
    shown = template_values(template)
    payload = _changed_terms(form, shown)
    group_ids = _group_ids(form)
    offered, hidden = shown.group_ids & visible_group_ids, shown.group_ids - visible_group_ids
    if not group_ids and (offered or not hidden):
        raise ValueError(GROUPS_MSG)
    if group_ids != offered:
        payload["group_ids"] = sorted(group_ids | hidden)
    starts_waiting = payload.get("status", ON_HOLD if shown.on_first_connect else ACTIVE) == ON_HOLD
    period = payload.get("expire_duration", int(template.get("expire_duration") or 0))
    if starts_waiting and not period:
        raise ValueError(ON_HOLD_PERIOD_MSG)
    if payload.get("status") == ON_HOLD:
        # PasarGuard checks the period in the same body.
        payload["expire_duration"] = period
        payload.setdefault("on_hold_timeout", int(template.get("on_hold_timeout") or 0))
    return payload


async def template_group_choices(client: Any, staff: dict) -> list[dict[str, Any]]:
    """The groups this account may give a template."""
    groups = as_list(await client.get_groups_simple(), "groups")
    return filter_groups_for_staff([group for group in groups if group.get("id")], staff)


def checked_group_ids(payload: Mapping[str, Any], allowed: set[int], kept: frozenset[int] = frozenset()) -> None:
    """Refuse a group that was neither offered nor already on the template."""
    if set(payload.get("group_ids") or ()) - allowed - kept:
        raise ValueError(GROUP_SCOPE_MSG)
