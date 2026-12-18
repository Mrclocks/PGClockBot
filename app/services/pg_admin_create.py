"""Checked fields of a PasarGuard admin created from the «ادمین‌ها» page.

The page creates the admin through the bot's own panel account. Its role, traffic
cap and per-admin limits must stay within that account (see ``pg_role_ceiling``),
so a bot connected with a limited panel account cannot mint a stronger admin.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.services.numbers import parse_float, parse_optional_int
from app.services.pg_admin_roles import apply_admin_role, resolve_new_admin_role
from app.services.pg_role_ceiling import RoleCeilingError, assert_data_limit_within, capped_data_limit

SUDO_REFUSED = "ساخت ادمین با دسترسی sudo از پنل مجاز نیست — یک نقش غیرمالک انتخاب کنید"
BAD_DATA_LIMIT = "سقف حجم ادمین نامعتبر است"
BAD_OVERRIDE = "سقف تعداد کاربر یا دستگاه ادمین نامعتبر است"
BYTES_PER_GB = 1024**3
# PasarGuard keeps these limits in a 32-bit signed integer column.
MAX_OVERRIDE = 2**31 - 1


@dataclass(frozen=True, slots=True)
class NewAdminForm:
    """The raw create-admin form fields that decide what the new admin may do."""

    role_raw: str
    sudo_requested: bool
    data_limit_gb: str
    max_users: str
    max_hwid_per_user: str


def _data_limit_bytes(raw: str) -> int | None:
    if not raw.strip():
        return None
    try:
        gb = parse_float(raw)
    except ValueError:
        raise ValueError(BAD_DATA_LIMIT) from None
    if gb != gb or gb < 0 or gb * BYTES_PER_GB > 2**63 - 1:
        raise ValueError(BAD_DATA_LIMIT)
    return int(gb * BYTES_PER_GB) if gb > 0 else None


def _override(raw: str) -> int | None:
    try:
        value = parse_optional_int(raw)
    except ValueError:
        raise ValueError(BAD_OVERRIDE) from None
    if value is not None and not 0 <= value <= MAX_OVERRIDE:
        raise ValueError(BAD_OVERRIDE)
    return value


def _overrides(form: NewAdminForm) -> dict[str, int]:
    pairs = (("max_users", form.max_users), ("max_hwid_per_user", form.max_hwid_per_user))
    return {key: value for key, raw in pairs if (value := _override(raw)) is not None}


async def apply_checked_admin_fields(client: Any, payload: dict[str, Any], form: NewAdminForm) -> None:
    """Fill role, traffic cap and limits into ``payload``; ``ValueError`` with a safe message on refusal.

    A traffic cap left empty under a limited creator becomes the creator's own cap,
    because PasarGuard treats a missing cap as unlimited.
    """
    requested = int(form.role_raw) if form.role_raw.isdigit() else None
    if requested is None and form.sudo_requested:
        raise ValueError(SUDO_REFUSED)
    data_limit = _data_limit_bytes(form.data_limit_gb)
    overrides = _overrides(form)
    role_id, ceiling = await resolve_new_admin_role(client, requested, overrides=overrides)
    if ceiling is not None:
        if data_limit is not None:
            try:
                assert_data_limit_within(ceiling, data_limit)
            except RoleCeilingError as exc:
                raise ValueError(str(exc)) from exc
        data_limit = capped_data_limit(ceiling, data_limit)
    apply_admin_role(payload, role_id)
    if data_limit is not None:
        payload["data_limit"] = data_limit
    if overrides:
        payload["permission_overrides"] = overrides
