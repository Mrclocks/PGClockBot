"""Creating and editing a PasarGuard user from the staff's forms, for the web pages and the bot alike.

``client`` is always the acting account's own PasarGuard client and ``form`` carries the field names of the web form.
Limits, volume holds and charges run in the same order for both: check, hold, charge, write, settle. A refusal is
raised with words that are safe to show staff.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerCharge
from app.services.credential_policy import validate_pg_username
from app.services.device_limit import DeviceLimitWrite, device_limit_edit, parse_device_limit_text
from app.services.pasarguard import (
    PasarGuardError,
    build_user_create_payload,
    build_user_modify_payload,
    user_group_ids,
)
from app.services.payg_gate import (
    charge_staff_create,
    charge_staff_edit,
    charged_note,
    finish_charge,
    finish_charges,
    settle_failed_charge,
    settle_failed_charges,
)
from app.services.pg_access import staff_user_actions
from app.services.pg_user_edit import (
    SECONDS_PER_DAY,
    QuotaEdit,
    billed_user,
    duration_days,
    edited_group_ids,
    edited_note,
    edits_something,
    read_quota_edit,
    typed_note,
    volume_bytes,
)
from app.services.pg_user_filters import filter_groups
from app.services.plans_catalog import (
    groups_allowed_for_staff,
    resolve_user_write_group_ids,
    template_allowed_for_staff,
)
from app.services.volume_allocation import grant_volume_hold
from app.services.provision_gate import (
    assert_provision_create,
    assert_provision_modify,
    finish_staff_edit,
    hold_staff_create,
    hold_staff_edit,
    settle_failed_hold,
)
from app.services.shop_scope import is_platform_admin

TEMPLATE_MODE, CUSTOM_MODE = "template", "custom"

CREATE_DENIED = "اجازه ساخت کاربر ندارید"
EDIT_DENIED = "اجازه ویرایش ندارید"
USERNAME_REQUIRED = "نام کاربری الزامی است"
NO_PANEL_ACCOUNT = "ادمین پاسارگارد برای این حساب تنظیم نشده است"
TEMPLATE_REQUIRED = "قالب را انتخاب کنید"
TEMPLATE_DENIED = "این قالب مجاز نیست"
GROUP_DENIED = "یکی از گروه‌های انتخاب‌شده مجاز نیست"
GROUPS_UNREAD = "خواندن گروه‌های پاسارگارد ناموفق بود؛ دوباره تلاش کنید"


@dataclass(frozen=True, slots=True)
class PgUserSaved:
    """``charged`` is the sentence about the shop's wallet, empty when nothing was charged."""

    username: str
    user_id: int | None = None
    is_changed: bool = True
    charged: str = ""
    charges: tuple[ResellerCharge, ...] = ()


@dataclass(frozen=True, slots=True)
class _NewUser:
    username: str
    note: str
    template_id: int | None = None
    data_limit: int | None = None
    expire_ts: int | None = None
    hwid_limit: int | None = None


@dataclass(frozen=True, slots=True)
class _UserChange:
    quota: QuotaEdit
    device: DeviceLimitWrite | None
    payload: dict[str, Any]


def must_use_template(staff: Mapping[str, Any]) -> bool:
    """Whether the person's PasarGuard role creates users from a template only."""
    return bool((staff.get("pg_access") or {}).get("require_template")) and not staff.get("pg_is_owner")


async def offered_groups(client: Any, staff: dict) -> list[dict]:
    """The groups this account may give a user; none for a role that may not list them, as in PasarGuard."""
    try:
        return await filter_groups(client, staff)
    except (PasarGuardError, httpx.HTTPError) as exc:
        raise ValueError(GROUPS_UNREAD) from exc


async def _writable_groups(client: Any, staff: dict, chosen: Iterable[int]) -> tuple[list[int] | None, set[int]]:
    """The chosen groups after every check, and the ids that were on offer."""
    visible = await offered_groups(client, staff)
    resolved = resolve_user_write_group_ids(list(chosen), visible_groups=visible)
    if resolved is not None and not groups_allowed_for_staff(staff, resolved):
        raise ValueError(GROUP_DENIED)
    return resolved, {int(group["id"]) for group in visible if group.get("id")}


def _uses_template(staff: Mapping[str, Any], form: Mapping[str, Any]) -> bool:
    mode = str(form.get("mode") or "").strip().lower()
    if mode not in {TEMPLATE_MODE, CUSTOM_MODE}:
        # Forms without the choice sent only the template.
        mode = TEMPLATE_MODE if str(form.get("template_id") or "").strip() else CUSTOM_MODE
    return mode == TEMPLATE_MODE or must_use_template(staff)


def _chosen_template(staff: dict, form: Mapping[str, Any]) -> int:
    text = str(form.get("template_id") or form.get("pg_template_id") or "").strip()
    if not (text.isascii() and text.isdigit()):
        raise ValueError(TEMPLATE_REQUIRED)
    if not template_allowed_for_staff(staff, int(text)):
        raise ValueError(TEMPLATE_DENIED)
    return int(text)


def _checked_username(form: Mapping[str, Any]) -> str:
    text = str(form.get("username") or "").strip()
    if not text:
        raise ValueError(USERNAME_REQUIRED)
    username, refusal = validate_pg_username(text)
    if refusal:
        raise ValueError(refusal)
    return username


def _read_new_user(staff: dict, form: Mapping[str, Any], *, default_note: str, now_ts: int) -> _NewUser:
    username, note = _checked_username(form), typed_note(form) or default_note
    if _uses_template(staff, form):
        return _NewUser(username, note, template_id=_chosen_template(staff, form))
    days = duration_days(str(form.get("duration_days") or ""))
    return _NewUser(
        username, note, data_limit=volume_bytes(str(form.get("data_limit_gb") or "")) or None,
        expire_ts=now_ts + days * SECONDS_PER_DAY if days else None,
        hwid_limit=parse_device_limit_text(str(form.get("hwid_limit") or "")).panel_value,
    )


async def _send_new_user(client: Any, new: _NewUser, group_ids: list[int] | None) -> Any:
    if new.template_id:
        return await client.create_user_from_template(
            {"username": new.username, "user_template_id": new.template_id, "note": new.note}
        )
    return await client.create_user(build_user_create_payload(
        username=new.username, group_ids=group_ids, data_limit=new.data_limit, expire_ts=new.expire_ts,
        hwid_limit=new.hwid_limit, note=new.note,
    ))


def _created_id(answer: Any) -> int | None:
    found = answer.get("id") if isinstance(answer, Mapping) else None
    return int(found) if found else None


def _created_name(answer: Any, asked: str) -> str:
    """The name on the panel: a template may put its own prefix and suffix around the one that was asked for."""
    found = answer.get("username") if isinstance(answer, Mapping) else None
    return str(found or "").strip() or asked


async def create_pg_user(
    session: AsyncSession, client: Any, staff: dict, form: Mapping[str, Any], *,
    group_ids: Iterable[int] = (), default_note: str,
) -> PgUserSaved:
    """Create the user the form describes, on the account's own quota and at its shop's price."""
    if not staff_user_actions(staff)["create"]:
        raise ValueError(CREATE_DENIED)
    # Without a panel account of its own, the person's role limits could not be applied.
    if not is_platform_admin(staff) and not str(staff.get("pg_admin_username") or "").strip():
        raise ValueError(NO_PANEL_ACCOUNT)
    now_ts = int(time.time())
    new = _read_new_user(staff, form, default_note=default_note, now_ts=now_ts)
    await assert_provision_create(
        session, staff=staff, data_limit=new.data_limit, expire_ts=new.expire_ts, hwid_limit=new.hwid_limit,
        from_template=new.template_id is not None, template_id=new.template_id,
    )
    groups = None if new.template_id else (await _writable_groups(client, staff, group_ids))[0]
    hold = charge = None
    try:
        hold = await hold_staff_create(
            session, staff, pg=client, template_id=new.template_id, data_limit=new.data_limit
        )
        charge = await charge_staff_create(
            session, staff, pg=client, hold=hold, template_id=new.template_id, data_limit=new.data_limit,
            expire_ts=new.expire_ts, username=new.username, now_ts=now_ts,
        )
        answer = await _send_new_user(client, new, groups)
        await grant_volume_hold(session, hold)
        await session.commit()
        await finish_charge(session, charge)
    except Exception as exc:
        await settle_failed_hold(session, hold, exc, panel_touched=True)
        await settle_failed_charge(session, charge, exc, panel_touched=True)
        raise
    return PgUserSaved(_created_name(answer, new.username), _created_id(answer), charged=charged_note(charge))


async def _read_change(
    session: AsyncSession, client: Any, staff: dict, current: Mapping[str, Any], form: Mapping[str, Any],
    *, group_ids: Iterable[int], now_ts: int,
) -> _UserChange:
    """Only real changes: saving an untouched form never rewrites the volume, expiry, devices or groups."""
    quota = read_quota_edit(form, current, now_ts=now_ts)
    device = device_limit_edit(str(form["hwid_limit"] or ""), current.get("hwid_limit")) if "hwid_limit" in form else None
    note = edited_note(form, current)
    await assert_provision_modify(
        session, staff, data_limit=quota.data_limit, expire_ts=quota.expire_ts,
        hwid_limit=device.hwid_limit if device else None, data_limit_changed=quota.data_limit_changed,
        expire_changed=quota.expire_changed, hwid_changed=device is not None,
    )
    resolved, visible = await _writable_groups(client, staff, group_ids)
    payload = build_user_modify_payload(
        username=None,  # PasarGuard keeps the name a user was created with
        group_ids=edited_group_ids(resolved, current=user_group_ids(dict(current)), visible=visible),
        data_limit=quota.data_limit, expire_ts=quota.expire_ts, hwid_limit=device.hwid_limit if device else None,
        clear_hwid_limit=bool(device and device.clear_hwid_limit), status=str(current.get("status") or "") or None,
    )
    return _UserChange(quota, device, {**payload, **note})


async def edit_pg_user(
    session: AsyncSession, client: Any, staff: dict, current: Mapping[str, Any], form: Mapping[str, Any],
    *, group_ids: Iterable[int] = (),
) -> PgUserSaved:
    """Save what the form changes on ``current``, a user the caller has checked to be within the person's reach."""
    if not staff_user_actions(staff)["update"]:
        raise ValueError(EDIT_DENIED)
    now_ts, user_id = int(time.time()), int(current["id"])
    username = str(current.get("username") or user_id)
    change = await _read_change(session, client, staff, current, form, group_ids=group_ids, now_ts=now_ts)
    if not edits_something(change.payload):
        return PgUserSaved(username, user_id, is_changed=False)
    return await _write_change(session, client, staff, current, change, now_ts=now_ts)


async def save_quota(
    session: AsyncSession, client: Any, staff: dict, current: Mapping[str, Any], quota: QuotaEdit, *, now_ts: int
) -> PgUserSaved:
    """Give ``current`` a new volume and end date and leave the rest, under the same limits and charges as an edit."""
    if not staff_user_actions(staff)["update"]:
        raise ValueError(EDIT_DENIED)
    await assert_provision_modify(
        session, staff, data_limit=quota.data_limit, expire_ts=quota.expire_ts,
        data_limit_changed=quota.data_limit_changed, expire_changed=quota.expire_changed,
    )
    payload = build_user_modify_payload(
        data_limit=quota.data_limit, expire_ts=quota.expire_ts, status=str(current.get("status") or "") or None
    )
    return await _write_change(session, client, staff, current, _UserChange(quota, None, payload), now_ts=now_ts)


async def _write_change(
    session: AsyncSession, client: Any, staff: dict, current: Mapping[str, Any], change: _UserChange, *, now_ts: int
) -> PgUserSaved:
    """Hold, charge, write, settle."""
    user_id = int(current["id"])
    username = str(current.get("username") or user_id)
    quota, hold, charges = change.quota, None, []
    try:
        if quota.data_limit is not None:
            hold = await hold_staff_edit(
                session, staff, current, pg=client, new_limit=quota.data_limit
            )
        charges = await charge_staff_edit(
            session, staff, hold=hold, current=billed_user(current, now_ts=now_ts), data_limit=quota.data_limit,
            expire_ts=quota.expire_ts, now_ts=now_ts,
        )
        await client.modify_user_by_id(user_id, change.payload)
        await finish_staff_edit(session, hold, pg_user_id=user_id, data_limit=int(quota.data_limit or 0))
        await finish_charges(session, charges)
    except Exception as exc:
        await settle_failed_hold(session, hold, exc, panel_touched=True)
        await settle_failed_charges(session, charges, exc, panel_touched=True)
        raise
    return PgUserSaved(username, user_id, charged=charged_note(charges), charges=tuple(charges))
