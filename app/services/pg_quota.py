"""Enforce PasarGuard admin role quotas for restricted staff.

Mirrors PasarGuard ``RoleLimits`` + limited-admin write gate so resellers
and credentialed staff cannot exceed the same role limits when acting
through PGClock.

Quota load/enforce uses the actor's own PasarGuard client (env client for
Hybrid Owner / explicit Owner Principal). Never Owner ``get_pg()`` to read
another admin's limits.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Mapping

from app.py_compat import StrEnum
from app.services.device_limit import DeviceLimit, HwidPolicy, device_limit_from_panel
from app.services.formatting import format_bytes
from app.services.numbers import to_fa_digits

logger = logging.getLogger(__name__)


class QuotaRefusal(StrEnum):
    """Why the panel account refuses; the message says the same to a person."""

    DISABLED = "disabled"
    LIMITED = "limited"
    USERS_FULL = "users_full"
    NOT_LINKED = "not_linked"
    USER_BOUNDS = "user_bounds"
    OTHER = "other"


class PgQuotaError(Exception):
    """Raised when a staff action would violate PasarGuard admin quotas."""

    def __init__(self, message: str, *, refusal: QuotaRefusal = QuotaRefusal.OTHER):
        self.message = message
        self.refusal = refusal
        super().__init__(message)


PANEL_UNREADABLE = "پاسارگارد پاسخ نداد و سهمیهٔ این حساب خوانده نشد؛ چند لحظه بعد دوباره تلاش کنید"


class PgQuotaUnreadable(PgQuotaError):
    """The panel did not answer, so nothing is known about the quota; not a refusal."""

    def __init__(self, message: str = PANEL_UNREADABLE):
        super().__init__(message)


class PgUserBoundError(PgQuotaError):
    """A volume or period outside what the role allows one user; says nothing about the account itself."""

    def __init__(self, message: str):
        super().__init__(message, refusal=QuotaRefusal.USER_BOUNDS)


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _format_duration_fa(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    try:
        s = int(max(0, float(seconds)))
    except (TypeError, ValueError):
        return "—"
    days, rem = divmod(s, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days} روز")
    if hours:
        parts.append(f"{hours} ساعت")
    if mins and not days:
        parts.append(f"{mins} دقیقه")
    if not parts:
        return "کمتر از یک دقیقه"
    return " و ".join(parts[:2])


def merge_role_limits(admin: dict | None, role: dict | None) -> dict[str, Any]:
    """Merge role.limits with admin.permission_overrides (overrides win when set).

    Same resolution order as PasarGuard ``get_effective_limits``.
    """
    limits: dict[str, Any] = {}
    role_limits = None
    if isinstance(role, dict):
        role_limits = role.get("limits")
    if role_limits is None and isinstance(admin, dict):
        embedded = admin.get("role")
        if isinstance(embedded, dict):
            role_limits = embedded.get("limits")
    if isinstance(role_limits, dict):
        limits.update(role_limits)

    overrides = (admin or {}).get("permission_overrides") if isinstance(admin, dict) else None
    if isinstance(overrides, dict):
        for k, v in overrides.items():
            if v is not None:
                limits[k] = v
    return limits


_DATA_LIMIT_KEYS = ("data_limit", "max_traffic", "traffic_limit")
_USER_LIMIT_KEYS = ("max_users", "users_max")


def _first_positive(source: dict[str, Any] | None, keys: tuple[str, ...]) -> int:
    for key in keys:
        value = _as_int((source or {}).get(key))
        if value and value > 0:
            return value
    return 0


def extract_admin_capacity(admin: dict | None, role: dict | None = None) -> tuple[int, int]:
    """Traffic limit in bytes and user limit of a PasarGuard admin; ``0`` means unlimited.

    One reader for every screen and for the reseller grant. Order matches what the bot writes
    back: the admin's own ``data_limit`` first, then role limits and overrides; for users the
    overrides and role limits first, then the admin's own ``max_users``.
    """
    if not isinstance(admin, dict):
        return 0, 0
    limits = merge_role_limits(admin, role)
    data_limit = _first_positive(admin, _DATA_LIMIT_KEYS) or _first_positive(limits, _DATA_LIMIT_KEYS)
    max_users = _first_positive(limits, _USER_LIMIT_KEYS) or _first_positive(admin, _USER_LIMIT_KEYS)
    return data_limit, max_users


def _first_set(limits: Mapping[str, Any], keys: tuple[str, ...]) -> int | None:
    """First limit that is set; PasarGuard treats ``0`` as a set limit, only ``None`` as unset."""
    for key in keys:
        value = _as_int(limits.get(key))
        if value is not None:
            return value
    return None


def hwid_bounds(limits: dict[str, Any]) -> tuple[int | None, int | None]:
    """Return (min_hwid, max_hwid) from role limits (aliases supported)."""
    hmin = _first_set(limits, ("min_hwid_per_user", "hwid_limit_min", "min_devices"))
    hmax = _first_set(limits, ("max_hwid_per_user", "hwid_limit_max", "max_devices", "device_limit"))
    return hmin, hmax


def _admin_is_limited(admin: dict) -> bool:
    status = str(admin.get("status") or "").strip().lower()
    if status == "limited" or admin.get("is_limited") is True:
        return True
    # PasarGuard marks the admin limited on its next usage pass; block in the meantime
    # so a shop cannot sell past an exhausted traffic pool.
    data_limit = _as_int(admin.get("data_limit"))
    used = _as_int(admin.get("used_traffic")) or _as_int(admin.get("traffic_used")) or 0
    return data_limit is not None and data_limit > 0 and used >= data_limit


def _admin_is_disabled(admin: dict) -> bool:
    if admin.get("enabled") is False or admin.get("is_disabled") is True:
        return True
    if admin.get("is_active") is False:
        return True
    status = str(admin.get("status") or "").strip().lower()
    return status in {"disabled", "inactive", "deleted", "banned"}


def assert_admin_can_write(admin: dict | None, role: dict | None = None) -> None:
    """Block mutations when the PG admin is disabled or limited (PG write gate)."""
    if not isinstance(admin, dict) or not admin:
        raise PgQuotaError("ادمین پاسارگارد برای این حساب یافت نشد")
    if _admin_is_disabled(admin):
        raise PgQuotaError(
            "حساب ادمین پاسارگارد شما غیرفعال است و امکان تغییر ندارید", refusal=QuotaRefusal.DISABLED,
        )
    if _admin_is_limited(admin):
        disabled_when = False
        for src in (role, admin.get("role") if isinstance(admin.get("role"), dict) else None):
            if isinstance(src, dict) and src.get("disabled_when_limited"):
                disabled_when = True
                break
        if disabled_when:
            raise PgQuotaError(
                "حساب شما محدود شده و دسترسی کامل قطع است — با ادمین اصلی تماس بگیرید", refusal=QuotaRefusal.LIMITED,
            )
        raise PgQuotaError(
            "حساب شما محدود شده است (سهمیه پر شده) و امکان ساخت یا تغییر کاربر ندارید", refusal=QuotaRefusal.LIMITED,
        )


def _check_data_limit_bounds(
    limits: dict[str, Any],
    data_limit: int | None,
    *,
    require_finite: bool,
) -> None:
    data_max = _as_int(limits.get("data_limit_max"))
    data_min = _as_int(limits.get("data_limit_min"))
    unlimited = data_limit is None or data_limit <= 0

    if data_max is not None and require_finite and unlimited:
        raise PgUserBoundError(
            f"حجم کاربر نمی‌تواند نامحدود باشد؛ حداکثر {format_bytes(data_max)}"
        )
    if not unlimited:
        assert data_limit is not None
        if data_min is not None and data_limit < data_min:
            raise PgUserBoundError(
                f"حجم کاربر باید حداقل {format_bytes(data_min)} باشد"
            )
        if data_max is not None and data_limit > data_max:
            raise PgUserBoundError(
                f"حجم کاربر نمی‌تواند بیشتر از {format_bytes(data_max)} باشد"
            )


def _check_expire_bounds(
    limits: dict[str, Any],
    expire_ts: int | None,
    *,
    require_finite: bool,
) -> None:
    seconds = None
    if expire_ts is not None and expire_ts > 0:
        seconds = float(expire_ts) - datetime.now(timezone.utc).timestamp()
    _check_duration_bounds(limits, seconds, require_finite=require_finite)


def _check_duration_bounds(limits: dict[str, Any], seconds: float | None, *, require_finite: bool) -> None:
    """Hold a user's period to the role's bounds; ``None`` is an unlimited period."""
    expire_max = _as_int(limits.get("expire_max"))
    expire_min = _as_int(limits.get("expire_min"))
    if seconds is None:
        if expire_max is not None and require_finite:
            raise PgUserBoundError(
                f"مدت کاربر نمی‌تواند نامحدود باشد؛ حداکثر {_format_duration_fa(expire_max)} از الان"
            )
        return
    if expire_min is not None and seconds < expire_min:
        raise PgUserBoundError(f"مدت کاربر باید حداقل {_format_duration_fa(expire_min)} از الان باشد")
    if expire_max is not None and seconds > expire_max:
        raise PgUserBoundError(f"مدت کاربر نمی‌تواند بیشتر از {_format_duration_fa(expire_max)} از الان باشد")


def _check_hwid_bounds(
    limits: dict[str, Any],
    hwid_limit: int | None,
    *,
    require_finite: bool,
) -> None:
    """Enforce PasarGuard RoleLimits min/max HWID (device) per user.

    As in PasarGuard, ``0`` is an unlimited device count: it fails a set maximum and is
    still compared with a set minimum.
    """
    hmin, hmax = hwid_bounds(limits)
    unlimited = hwid_limit is None or hwid_limit <= 0

    if hmax is not None and require_finite and unlimited:
        raise PgQuotaError(
            f"سقف دستگاه (HWID) نمی‌تواند نامحدود باشد؛ حداکثر {to_fa_digits(hmax)}"
        )
    if hwid_limit is not None:
        if hmin is not None and hwid_limit < hmin:
            raise PgQuotaError(f"سقف دستگاه (HWID) باید حداقل {hmin} باشد")
        if hmax is not None and hwid_limit > hmax:
            raise PgQuotaError(f"سقف دستگاه (HWID) نمی‌تواند بیشتر از {hmax} باشد")


def _check_max_users(admin: dict, limits: dict[str, Any], *, need: int = 1) -> None:
    """PasarGuard's ``max_users`` from role limits and overrides; ``0`` allows no new user."""
    max_users = _as_int(limits.get("max_users"))
    if max_users is None:
        return
    current = (
        _as_int(admin.get("total_users"))
        or _as_int(admin.get("users_count"))
        or 0
    )
    need_n = max(1, int(need or 1))
    if current + need_n - 1 >= max_users:
        remain = max(0, max_users - current)
        raise PgQuotaError(
            f"سقف تعداد کاربران شما پر شده است (حداکثر {to_fa_digits(max_users)}"
            + (f" — ظرفیت باقی‌مانده {remain}" if remain else "")
            + ")",
            refusal=QuotaRefusal.USERS_FULL,
        )


MANUAL_WRITE_DENIED_MSG = (
    "نقش شما در پاسارگارد فقط ساخت و تغییر کاربر با قالب را اجازه می‌دهد"
)


def _role_is_owner(admin: Mapping[str, Any], role: Mapping[str, Any] | None) -> bool:
    """PasarGuard skips every role limit for its owner role."""
    for source in (role, admin.get("role")):
        if isinstance(source, Mapping) and source.get("is_owner"):
            return True
    return False


def _role_requires_template(admin: Mapping[str, Any], role: Mapping[str, Any] | None) -> bool:
    """``access.require_template``: PasarGuard refuses manual user create and modify."""
    for source in (role, admin.get("role")):
        access = source.get("access") if isinstance(source, Mapping) else None
        if isinstance(access, Mapping):
            return bool(access.get("require_template"))
    return False


def _hwid_settings_value(admin: Mapping[str, Any], role: Mapping[str, Any] | None) -> tuple[bool, int | None]:
    """The device limit PasarGuard applies when a request names none.

    Returns ``(known, value)``. Known from the role alone when its HWID mode is
    ``disabled`` (no limit) or ``override`` with a fallback; otherwise PasarGuard falls
    back to its global settings, which this panel does not read, so it stays unknown.
    """
    for source in (role, admin.get("role")):
        hwid = source.get("hwid") if isinstance(source, Mapping) else None
        if not isinstance(hwid, Mapping):
            continue
        mode = str(hwid.get("mode") or "use_global")
        if mode == "disabled":
            return True, None
        if mode == "override" and hwid.get("fallback_limit") is not None:
            return True, _as_int(hwid.get("fallback_limit"))
        return False, None
    return False, None


TEMPLATE_DEVICES_UNREADABLE_MSG = "سقف دستگاه قالب از پاسارگارد خوانده نشد؛ دوباره تلاش کنید"
TEMPLATE_DEVICE_OVERRIDE_DENIED_MSG = (
    "نقش شما فقط ساخت از قالب را مجاز می‌داند؛ سقف دستگاه پلن قالبی باید «پیش‌فرض پنل» باشد"
)


async def _template_hwid_limit(pg: Any, template_id: int) -> int | None:
    """The template's ``hwid_limit`` as PasarGuard will copy it onto the new user."""
    try:
        template = await pg.get_user_template(int(template_id))
    except Exception as exc:
        logger.warning("Reading PasarGuard template %s for its device limit failed", template_id, exc_info=True)
        raise PgQuotaUnreadable(TEMPLATE_DEVICES_UNREADABLE_MSG) from exc
    if not isinstance(template, Mapping):
        raise PgQuotaError(TEMPLATE_DEVICES_UNREADABLE_MSG)
    return device_limit_from_panel(template.get("hwid_limit")).panel_value


async def _check_template_devices(
    staff: dict,
    admin: Mapping[str, Any],
    role: Mapping[str, Any] | None,
    limits: dict[str, Any],
    *,
    template_id: int,
    hwid_override: int | None,
    session: Any | None,
    client: Any | None,
) -> None:
    """Hold a template user to the role's device bounds.

    PasarGuard skips the role HWID bounds when it creates a user from a template, so a
    template with more (or unlimited) devices would pass a role maximum. ``hwid_override``
    is the plan's own limit, written after the create and checked by PasarGuard as a
    manual edit, which a template-only role refuses.
    """
    if hwid_override is not None:
        if _role_requires_template(admin, role):
            raise PgQuotaError(TEMPLATE_DEVICE_OVERRIDE_DENIED_MSG)
        _check_hwid_bounds(limits, hwid_override, require_finite=True)
        return
    if hwid_bounds(limits) == (None, None):
        return
    pg = await _quota_pg_client(staff, session=session, client=client)
    _check_sent_hwid(admin, role, limits, await _template_hwid_limit(pg, template_id))


def on_hold_timeout_bounds(limits: Mapping[str, Any]) -> tuple[int | None, int | None]:
    """(min, max) seconds the role allows for ``on_hold_timeout``; ``None`` is no bound."""
    return _as_int(limits.get("on_hold_timeout_min")), _as_int(limits.get("on_hold_timeout_max"))


def _check_on_hold_timeout_not_required(limits: dict[str, Any]) -> None:
    """A write that sends no ``on_hold_timeout``.

    PasarGuard then refuses a manual create, or a move to on-hold, whenever the role
    sets ``on_hold_timeout_max``, because the timeout would be unlimited.
    """
    timeout_max = on_hold_timeout_bounds(limits)[1]
    if timeout_max is not None:
        raise PgQuotaError(
            "نقش شما در پاسارگارد مهلت شروع (on-hold) نامحدود را نمی‌پذیرد؛ "
            f"حداکثر {_format_duration_fa(timeout_max)}. این کار از این پنل ممکن نیست."
        )


def _check_on_hold_timeout(limits: dict[str, Any], timeout_seconds: int | None) -> None:
    """Check the ``on_hold_timeout`` a write sends (seconds from now; ``None`` sends none)."""
    if timeout_seconds is None:
        _check_on_hold_timeout_not_required(limits)
        return
    timeout_min, timeout_max = on_hold_timeout_bounds(limits)
    if timeout_min is not None and timeout_seconds < timeout_min:
        raise PgQuotaError(f"حداکثر انتظار برای اولین اتصال باید دست‌کم {_format_duration_fa(timeout_min)} باشد")
    if timeout_max is not None and timeout_seconds > timeout_max:
        raise PgQuotaError(f"حداکثر انتظار برای اولین اتصال نمی‌تواند بیش از {_format_duration_fa(timeout_max)} باشد")


def _check_sent_hwid(
    admin: Mapping[str, Any], role: Mapping[str, Any] | None, limits: dict[str, Any], hwid_limit: int | None
) -> None:
    """Check the device limit PasarGuard will apply to this write.

    ``None`` is not sent, so PasarGuard applies its HWID fallback; when that fallback
    depends on global settings this panel cannot read, PasarGuard alone decides. ``0`` is
    sent as is and means unlimited devices, which a role maximum refuses.
    """
    if hwid_limit is not None:
        _check_hwid_bounds(limits, hwid_limit, require_finite=True)
        return
    known, fallback = _hwid_settings_value(admin, role)
    if known:
        _check_hwid_bounds(limits, fallback, require_finite=True)


def _staff_uses_env_pg_client(staff: dict) -> bool:
    """True when this staff's PG identity is the process env client.

    Explicit Owner Principal and Hybrid Owner (``role=admin`` +
    ``pg_is_owner is False``) both authenticate as the ``.env`` PasarGuard
    account — ``get_pg()`` is *their* client, not a parent token.
    """
    from app.services.shop_scope import is_platform_admin

    if is_platform_admin(staff):
        return True
    return staff.get("role") == "admin" and staff.get("pg_is_owner") is False


async def _quota_pg_client(
    staff: dict,
    *,
    session: Any | None = None,
    client: Any | None = None,
):
    """Return the actor's own PG client. Never Owner token for another admin."""
    if client is not None:
        return client
    if _staff_uses_env_pg_client(staff):
        from app.services.pasarguard import get_pg

        return get_pg()
    from app.services.pg_read import PgReadDenied, staff_pg_read_client

    try:
        return await staff_pg_read_client(session, staff)
    except PgReadDenied as e:
        raise PgQuotaError(e.message) from e


async def _client_for_named_pg_admin(
    *,
    session: Any | None,
    username: str,
    reseller_user_id: int | None = None,
    client: Any | None = None,
):
    """Own-credential client for a linked shop/staff PG admin. Never Owner token."""
    if client is not None:
        return client
    from app.services.pasarguard import (
        PasarGuardError,
        get_pg_for_reseller,
        get_pg_for_staff,
        is_panel_outage,
    )

    try:
        if reseller_user_id:
            if session is None:
                raise PgQuotaError("نشست پایگاه‌داده برای خواندن سقف فروشگاه لازم است")
            return await get_pg_for_reseller(session, int(reseller_user_id))
        if session is None:
            raise PgQuotaError(
                "خواندن سقف پاسارگارد بدون اعتبارنامه این حساب ممکن نیست"
            )
        from sqlalchemy import func, select

        from app.db.models import ResellerProfile

        uname = str(username).strip().lower()
        profile = (
            await session.execute(
                select(ResellerProfile).where(
                    func.lower(ResellerProfile.pg_admin_username) == uname
                )
            )
        ).scalar_one_or_none()
        if profile and getattr(profile, "user_id", None):
            return await get_pg_for_reseller(session, int(profile.user_id))
        return await get_pg_for_staff(session, pg_username=username)
    except PgQuotaError:
        raise
    except PasarGuardError as e:
        if is_panel_outage(e):
            raise PgQuotaUnreadable() from e
        raise PgQuotaError(e.user_message(fallback=str(e))) from e
    except Exception as e:
        if is_panel_outage(e):
            raise PgQuotaUnreadable() from e
        raise PgQuotaError(str(e) or "خواندن سقف پاسارگارد ناموفق بود") from e


def _admin_username(admin: Mapping[str, Any] | None) -> str:
    if not isinstance(admin, dict):
        return ""
    return str(admin.get("username") or "").strip()


async def _load_admin_and_role(
    staff: dict,
    *,
    session: Any | None = None,
    client: Any | None = None,
) -> tuple[dict, dict | None]:
    expected = str(staff.get("pg_admin_username") or "").strip()
    if not expected:
        raise PgQuotaError("ادمین پاسارگارد برای این حساب تنظیم نشده است")

    # Local import, as in the client helpers above: pasarguard imports modules that import this one.
    from app.services.pasarguard import is_panel_outage

    pg = await _quota_pg_client(staff, session=session, client=client)
    admin = None
    is_silent = False
    try:
        current = await pg.get_current_admin()
    except Exception as exc:
        is_silent = is_panel_outage(exc)
        logger.debug("own admin account unreadable admin=%s", expected, exc_info=True)
        current = None
    if isinstance(current, dict) and current:
        got = _admin_username(current)
        if got and got.lower() != expected.lower():
            raise PgQuotaError(
                f"سقف پاسارگارد باید با حساب «{expected}» خوانده شود، نه «{got}»"
            )
        if got and got.lower() == expected.lower():
            admin = current
    if not isinstance(admin, dict) or not admin:
        try:
            fetched_admin = await pg.get_admin(expected)
        except Exception as exc:
            is_silent = is_silent or is_panel_outage(exc)
            logger.debug("admin lookup failed admin=%s", expected, exc_info=True)
            fetched_admin = None
        if isinstance(fetched_admin, dict) and fetched_admin:
            got = _admin_username(fetched_admin)
            if got and got.lower() != expected.lower():
                raise PgQuotaError(
                    f"سقف پاسارگارد باید با حساب «{expected}» خوانده شود، نه «{got}»"
                )
            if got and got.lower() == expected.lower():
                admin = fetched_admin
    if not isinstance(admin, dict) or not admin:
        if is_silent:
            raise PgQuotaUnreadable()
        raise PgQuotaError(f"ادمین «{expected}» در پاسارگارد یافت نشد")

    role: dict | None = admin.get("role") if isinstance(admin.get("role"), dict) else None
    role_id = staff.get("pg_role_id")
    if role is None and admin.get("role_id") is not None:
        role_id = role_id or admin.get("role_id")
    if (role is None or not role.get("limits")) and role_id:
        try:
            fetched = await pg.get_admin_role(int(role_id))
            if isinstance(fetched, dict):
                role = fetched
        except Exception:
            logger.debug("_load_admin_and_role: ignored failure", exc_info=True)
    return admin, role


async def load_staff_limit_snapshot(
    staff: dict,
    *,
    session: Any | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Return the actor's effective live PasarGuard limits for UI/policy use."""
    empty = {
        "restricted": False,
        "admin": None,
        "role": None,
        "limits": {},
        "max_users": None,
        "current_users": None,
        "remaining_users": None,
        "account_data_limit": None,
        "account_used_traffic": None,
        "account_remaining_traffic": None,
        "per_user_data_min": None,
        "per_user_data_max": None,
        "per_user_expire_min": None,
        "per_user_expire_max": None,
        "hwid_min": None,
        "hwid_max": None,
        "on_hold_timeout_min": None,
        "on_hold_timeout_max": None,
    }
    if not staff_needs_quota_check(staff):
        return empty

    # UI path: never 500 the page when PG is unreachable / unset.
    # Mutating asserts still fail closed via _load_admin_and_role.
    try:
        admin, role = await _load_admin_and_role(staff, session=session, client=client)
    except PgQuotaError as exc:
        out = dict(empty)
        out["error"] = exc.message
        return out
    limits = merge_role_limits(admin, role)
    max_users = _as_int(limits.get("max_users")) or _as_int(admin.get("max_users"))
    current_users = (
        _as_int(admin.get("total_users"))
        or _as_int(admin.get("users_count"))
        or 0
    )
    account_data_limit = _as_int(admin.get("data_limit")) or _as_int(
        limits.get("data_limit")
    )
    used_traffic = _as_int(admin.get("used_traffic")) or _as_int(
        admin.get("traffic_used")
    ) or 0
    remaining_users = (
        max(0, int(max_users) - int(current_users))
        if max_users is not None and max_users > 0
        else None
    )
    remaining_traffic = (
        max(0, int(account_data_limit) - int(used_traffic))
        if account_data_limit is not None and account_data_limit > 0
        else None
    )
    hmin, hmax = hwid_bounds(limits)
    timeout_min, timeout_max = on_hold_timeout_bounds(limits)
    return {
        "restricted": True,
        "admin": admin,
        "role": role,
        "limits": limits,
        "max_users": max_users,
        "current_users": current_users,
        "remaining_users": remaining_users,
        "account_data_limit": account_data_limit,
        "account_used_traffic": used_traffic,
        "account_remaining_traffic": remaining_traffic,
        "per_user_data_min": _as_int(limits.get("data_limit_min")),
        "per_user_data_max": _as_int(limits.get("data_limit_max")),
        "per_user_expire_min": _as_int(limits.get("expire_min")),
        "per_user_expire_max": _as_int(limits.get("expire_max")),
        "hwid_min": hmin,
        "hwid_max": hmax,
        "on_hold_timeout_min": timeout_min,
        "on_hold_timeout_max": timeout_max,
    }


def limit_snapshot_cards(snapshot: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """UI cards for a live PG limit snapshot. Empty when unrestricted. A quota with a known use has a ``meter``."""
    from app.services.formatting import format_bytes
    # pg_overview imports this module.
    from app.services.pg_overview import traffic_meter, users_meter

    snap = snapshot or {}
    if not snap.get("restricted"):
        return []
    cards: list[dict[str, Any]] = []

    max_users = snap.get("max_users")
    current = snap.get("current_users")
    if max_users:
        used = f"{int(current)} از " if current is not None else ""
        remain = snap.get("remaining_users")
        caption = f"باقی‌مانده {int(remain)}" if remain is not None else ""
        cards.append(
            {
                "key": "users",
                "label": "سقف کاربران",
                "value": f"{used}{int(max_users)}",
                "caption": caption,
                "meter": users_meter(int(current), int(max_users)) if current is not None else None,
            }
        )

    acct = snap.get("account_data_limit")
    if acct:
        used_t = snap.get("account_used_traffic") or 0
        remain_t = snap.get("account_remaining_traffic")
        caption = f"باقی‌مانده {format_bytes(remain_t)}" if remain_t is not None else ""
        cards.append(
            {
                "key": "traffic",
                "label": "سقف حجم حساب",
                "value": f"{format_bytes(used_t)} از {format_bytes(acct)}",
                "caption": caption,
                "meter": traffic_meter(used_t, acct),
            }
        )

    per_data = snap.get("per_user_data_max")
    if per_data:
        cards.append(
            {
                "key": "per_user_data",
                "label": "حداکثر حجم هر کاربر",
                "value": format_bytes(per_data),
                "caption": "",
            }
        )
    per_exp = snap.get("per_user_expire_max")
    if per_exp:
        days = max(1, int(per_exp) // 86400)
        cards.append(
            {
                "key": "per_user_expire",
                "label": "حداکثر مدت هر کاربر",
                "value": f"{days} روز",
                "caption": "",
            }
        )
    return cards


async def assert_user_plan_within_limits(
    staff: dict,
    *,
    data_limit: int | None,
    duration_days: int | None,
    label: str = "پلن",
    session: Any | None = None,
    client: Any | None = None,
) -> None:
    """Reject plan definitions that exceed the live PG per-user limits."""
    if not staff_needs_quota_check(staff):
        return
    admin, role = await _load_admin_and_role(staff, session=session, client=client)
    assert_admin_can_write(admin, role)
    limits = merge_role_limits(admin, role)
    expire_ts = None
    days = int(duration_days or 0)
    if days > 0:
        expire_ts = int(datetime.now(timezone.utc).timestamp()) + days * 86400
    try:
        _check_data_limit_bounds(limits, data_limit, require_finite=True)
        _check_expire_bounds(limits, expire_ts, require_finite=True)
    except PgQuotaError as exc:
        raise PgQuotaError(f"{label}: {exc.message}") from exc


async def assert_plan_devices_within_limits(
    staff: dict,
    device_limit: DeviceLimit,
    *,
    template_id: int | None,
    label: str = "پلن",
    session: Any | None = None,
    client: Any | None = None,
) -> None:
    """Reject a plan device limit that delivery could not write for this staff's role.

    Checked as delivery writes it: on a template plan the plan's own limit, or the
    template's when the plan leaves it to the panel.
    """
    if not staff_needs_quota_check(staff):
        return
    if device_limit.policy is HwidPolicy.PANEL and not template_id:
        # Nothing is written and no template is copied: the panel applies the role's own default.
        return
    admin, role = await _load_admin_and_role(staff, session=session, client=client)
    if _role_is_owner(admin, role):
        return
    limits = merge_role_limits(admin, role)
    try:
        await _check_plan_devices(
            staff, admin, role, limits, device_limit, template_id=template_id, session=session, client=client
        )
    except PgQuotaError as exc:
        raise PgQuotaError(f"{label}: {exc.message}") from exc


async def _check_plan_devices(
    staff: dict,
    admin: Mapping[str, Any],
    role: Mapping[str, Any] | None,
    limits: dict[str, Any],
    device_limit: DeviceLimit,
    *,
    template_id: int | None,
    session: Any | None,
    client: Any | None,
) -> None:
    hwid_value = device_limit.panel_value
    if template_id is not None:
        await _check_template_devices(
            staff, admin, role, limits, template_id=template_id, hwid_override=hwid_value,
            session=session, client=client,
        )
        return
    if device_limit.policy is not HwidPolicy.PANEL and _role_requires_template(admin, role):
        raise PgQuotaError(MANUAL_WRITE_DENIED_MSG)
    _check_sent_hwid(admin, role, limits, hwid_value)


async def assert_custom_plan_range_within_limits(
    staff: dict,
    *,
    min_gb: float,
    max_gb: float,
    min_days: int,
    max_days: int,
    label: str = "پلن دلخواه",
    session: Any | None = None,
    client: Any | None = None,
) -> None:
    """Validate custom-plan range settings against the live PG per-user limits."""
    if max_gb < min_gb:
        raise PgQuotaError(f"{label}: حداکثر حجم نمی‌تواند کمتر از حداقل حجم باشد")
    if max_days < min_days:
        raise PgQuotaError(f"{label}: حداکثر مدت نمی‌تواند کمتر از حداقل مدت باشد")

    def _bytes(gb: float) -> int:
        return int(float(gb) * (1024**3))

    await assert_user_plan_within_limits(
        staff,
        data_limit=_bytes(min_gb),
        duration_days=int(min_days),
        label=f"{label} (حداقل)",
        session=session,
        client=client,
    )
    await assert_user_plan_within_limits(
        staff,
        data_limit=_bytes(max_gb),
        duration_days=int(max_days),
        label=f"{label} (حداکثر)",
        session=session,
        client=client,
    )


def staff_needs_quota_check(staff: dict) -> bool:
    """Full platform Owner (true PasarGuard sudo) acts as sudo — no PG capacity gate.

    A *Hybrid* Owner — ``role="admin"`` whose ``.env`` PasarGuard account is
    itself a limited admin (``pg_is_owner`` explicitly ``False``, set by
    ``pg_access.enrich_platform_admin_staff``) — must be checked exactly like
    any other restricted admin. Skipping the check for every ``role="admin"``
    used to mean a Hybrid Owner would only discover their own max_users /
    data-cap by PasarGuard's raw rejection instead of the same friendly
    Persian message resellers/pg_staff already get.

    Any non-admin staff must be checked — even when ``pg_admin_username`` is
    missing (that case fails closed in ``_load_admin_and_role``). Missing/
    unset ``pg_is_owner`` (legacy/unenriched staff dict, or a genuine
    non-Hybrid single-owner deployment) still defaults to sudo, preserving
    prior behavior for the common case.
    """
    if staff.get("role") != "admin":
        return True
    return staff.get("pg_is_owner") is False


async def assert_can_create_user(
    staff: dict,
    *,
    data_limit: int | None = None,
    expire_ts: int | None = None,
    hwid_limit: int | None = None,
    from_template: bool = False,
    template_id: int | None = None,
    on_hold_timeout: int | None = None,
    quantity: int = 1,
    session: Any | None = None,
    client: Any | None = None,
) -> None:
    """Enforce quotas before creating a user that will be owned by this staff.

    With ``from_template`` and a ``template_id``, ``hwid_limit`` is the device limit written
    after the create (``None`` keeps the template's), and the result is held to the role's
    device bounds. ``on_hold_timeout`` is the longest wait (seconds) an on-hold create sends;
    an on-hold create passes its period as ``expire_ts`` (now + period), as PasarGuard checks it.
    """
    if not staff_needs_quota_check(staff):
        return

    admin, role = await _load_admin_and_role(staff, session=session, client=client)
    assert_admin_can_write(admin, role)
    if _role_is_owner(admin, role):
        return
    limits = merge_role_limits(admin, role)
    _check_max_users(admin, limits, need=max(1, int(quantity or 1)))

    if from_template:
        # PasarGuard: template create only checks max_users (+ write gate); volume and
        # expiry come from the template. Its device limit is checked here because
        # PasarGuard does not.
        if template_id is not None:
            await _check_template_devices(
                staff, admin, role, limits, template_id=template_id, hwid_override=hwid_limit,
                session=session, client=client,
            )
        return
    if _role_requires_template(admin, role):
        raise PgQuotaError(MANUAL_WRITE_DENIED_MSG)

    _check_data_limit_bounds(limits, data_limit, require_finite=True)
    _check_expire_bounds(limits, expire_ts, require_finite=True)
    _check_sent_hwid(admin, role, limits, hwid_limit)
    _check_on_hold_timeout(limits, on_hold_timeout)


async def assert_plan_start_within_limits(
    staff: dict,
    *,
    wait_seconds: int | None,
    label: str = "پلن",
    session: Any | None = None,
    client: Any | None = None,
) -> None:
    """Reject a first-connection start whose longest wait delivery could not send for this role."""
    if not staff_needs_quota_check(staff):
        return
    admin, role = await _load_admin_and_role(staff, session=session, client=client)
    if _role_is_owner(admin, role):
        return
    try:
        _check_on_hold_timeout(merge_role_limits(admin, role), wait_seconds)
    except PgQuotaError as exc:
        raise PgQuotaError(f"{label}: {exc.message}") from exc


def _may_use_reset_strategy(admin: Mapping[str, Any], role: Mapping[str, Any] | None) -> bool:
    """``features.can_use_reset_strategy``; a role that cannot be read may not."""
    source = role or admin.get("role")
    features = source.get("features") if isinstance(source, Mapping) else None
    return isinstance(features, Mapping) and bool(features.get("can_use_reset_strategy"))


async def assert_template_within_limits(
    staff: dict, terms: Mapping[str, Any], *, session: Any | None = None, client: Any | None = None
) -> None:
    """Hold what a user template is about to store to the role's per-user limits.

    PasarGuard skips these bounds both when it stores a template and when it creates a user from one, so a template
    beyond them would hand out users the role may not create. Only the ``terms`` present are checked.
    """
    if not staff_needs_quota_check(staff):
        return
    admin, role = await _load_admin_and_role(staff, session=session, client=client)
    assert_admin_can_write(admin, role)
    if _role_is_owner(admin, role):
        return
    limits = merge_role_limits(admin, role)
    if "data_limit" in terms:
        _check_data_limit_bounds(limits, terms["data_limit"], require_finite=True)
    if "expire_duration" in terms:
        _check_duration_bounds(limits, terms["expire_duration"] or None, require_finite=True)
    if "hwid_limit" in terms:
        _check_sent_hwid(admin, role, limits, terms["hwid_limit"])
    if "on_hold_timeout" in terms:
        _check_on_hold_timeout(limits, terms["on_hold_timeout"] or None)
    if terms.get("data_limit_reset_strategy", "no_reset") != "no_reset" and not _may_use_reset_strategy(admin, role):
        raise PgQuotaError("نقش پاسارگارد شما ریست دوره‌ای مصرف را نمی‌پذیرد")


async def assert_can_modify_user(
    staff: dict,
    *,
    data_limit: int | None = None,
    expire_ts: int | None = None,
    hwid_limit: int | None = None,
    data_limit_changed: bool = True,
    expire_changed: bool = True,
    hwid_changed: bool = True,
    to_on_hold: bool = False,
    session: Any | None = None,
    client: Any | None = None,
) -> None:
    """Enforce per-user volume/time/HWID bounds before modify (no max_users check)."""
    if not staff_needs_quota_check(staff):
        return

    admin, role = await _load_admin_and_role(staff, session=session, client=client)
    assert_admin_can_write(admin, role)
    if _role_is_owner(admin, role):
        return
    if _role_requires_template(admin, role):
        raise PgQuotaError(MANUAL_WRITE_DENIED_MSG)
    limits = merge_role_limits(admin, role)

    _check_data_limit_bounds(
        limits,
        data_limit,
        require_finite=data_limit_changed,
    )
    _check_expire_bounds(
        limits,
        expire_ts,
        require_finite=expire_changed,
    )
    if hwid_changed:
        _check_sent_hwid(admin, role, limits, hwid_limit)
    if to_on_hold:
        _check_on_hold_timeout_not_required(limits)


async def assert_can_mutate_owned_users(
    staff: dict,
    *,
    session: Any | None = None,
    client: Any | None = None,
) -> None:
    """Block enable/disable/reset/revoke/delete when admin is limited/disabled."""
    if not staff_needs_quota_check(staff):
        return
    admin, role = await _load_admin_and_role(staff, session=session, client=client)
    assert_admin_can_write(admin, role)


async def assert_reseller_can_deliver(
    *,
    pg_admin_username: str | None,
    pg_role_id: int | None = None,
    data_limit: int | None = None,
    expire_ts: int | None = None,
    hwid_limit: int | None = None,
    from_template: bool = False,
    template_id: int | None = None,
    on_hold_timeout: int | None = None,
    quantity: int = 1,
    session: Any | None = None,
    reseller_user_id: int | None = None,
    client: Any | None = None,
) -> None:
    """Quota check for shop delivery assigned to a reseller PG admin.

    Fail closed when the shop has no PG admin link — otherwise create-as-owner
    would bypass every role quota. Uses the shop's own PG client, never Owner.
    """
    uname = str(pg_admin_username or "").strip()
    if not uname:
        raise PgQuotaError(
            "ادمین پاسارگارد برای این فروشگاه تنظیم نشده است — تحویل ممکن نیست", refusal=QuotaRefusal.NOT_LINKED,
        )
    staff = {
        "role": "reseller",
        "pg_admin_username": uname,
        "pg_role_id": pg_role_id,
    }
    if reseller_user_id:
        staff["bot_user_id"] = int(reseller_user_id)
    own_client = client
    if own_client is None and (session is not None or reseller_user_id):
        own_client = await _client_for_named_pg_admin(
            session=session,
            username=uname,
            reseller_user_id=reseller_user_id,
        )
    await assert_can_create_user(
        staff,
        data_limit=data_limit,
        expire_ts=expire_ts,
        hwid_limit=hwid_limit,
        from_template=from_template,
        template_id=template_id,
        on_hold_timeout=on_hold_timeout,
        quantity=quantity,
        session=session,
        client=own_client,
    )


async def assert_reseller_can_renew(
    *,
    pg_admin_username: str | None,
    pg_role_id: int | None = None,
    data_limit: int | None = None,
    expire_ts: int | None = None,
    hwid_limit: int | None = None,
    from_template: bool = False,
    to_on_hold: bool = False,
    session: Any | None = None,
    reseller_user_id: int | None = None,
    client: Any | None = None,
) -> None:
    """Quota check for shop renewal modifying a reseller-owned user."""
    uname = str(pg_admin_username or "").strip()
    if not uname:
        raise PgQuotaError(
            "ادمین پاسارگارد برای این فروشگاه تنظیم نشده است — تمدید ممکن نیست", refusal=QuotaRefusal.NOT_LINKED,
        )
    staff = {
        "role": "reseller",
        "pg_admin_username": uname,
        "pg_role_id": pg_role_id,
    }
    if reseller_user_id:
        staff["bot_user_id"] = int(reseller_user_id)
    own_client = client
    if own_client is None and (session is not None or reseller_user_id):
        own_client = await _client_for_named_pg_admin(
            session=session,
            username=uname,
            reseller_user_id=reseller_user_id,
        )
    if from_template:
        await assert_can_mutate_owned_users(staff, session=session, client=own_client)
        return
    await assert_can_modify_user(
        staff,
        data_limit=data_limit,
        expire_ts=expire_ts,
        hwid_limit=hwid_limit,
        data_limit_changed=data_limit is not None,
        expire_changed=expire_ts is not None,
        hwid_changed=hwid_limit is not None,
        to_on_hold=to_on_hold,
        session=session,
        client=own_client,
    )
