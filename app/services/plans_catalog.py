"""Sales-plan helpers shared by admin and reseller surfaces."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    FunnelEvent,
    Order,
    OrderStatus,
    PgAdminSubscription,
    Plan,
    PointsRule,
    ResellerApplication,
    ResellerPlan,
    ResellerProfile,
    UserService,
)
from app.services.custom_plans import exclude_custom_order_plans
from app.services.link_errors import pasarguard_error_text
from app.services.numbers import parse_float
from app.services.package_changes import waiting_for
from app.services.pasarguard import as_list, get_pg, is_pg_permission_denied
from app.services.pg_quota import PgQuotaError, assert_plan_devices_within_limits, assert_user_plan_within_limits
from app.services.plan_hwid import plan_device_limit
from app.services.plan_start import check_start_for_staff, plan_start
from app.services.pg_read import (
    PgReadDenied,
    staff_pg_credentials_ready,
    staff_pg_read_client,
    trust_pg_list_scope,
)
from app.services.redact import redact
from app.services.shop_scope import ShopScopeError, is_platform_admin, shop_owner_id

log = logging.getLogger(__name__)


# Same limit as a plan imported from a shop bundle.
MAX_PLAN_VOLUME_GB = 1_000_000


def parse_user_plan_duration_days(raw: Any) -> int:
    """Parse panel duration field: blank → 0 (unlimited); reject negatives."""
    from app.services.numbers import normalize_number_text, parse_int

    text = normalize_number_text("" if raw is None else str(raw))
    if not text:
        return 0
    days = parse_int(text)
    if days < 0:
        raise ValueError("مدت نمی‌تواند منفی باشد")
    return int(days)


def parse_plan_volume_gb(raw: Any) -> float | None:
    """Parse the panel volume field: blank → None (unlimited)."""
    text = "" if raw is None else str(raw)
    if not text.strip():
        return None
    try:
        volume = parse_float(text)
    except ValueError:
        raise ValueError("حجم پلن باید عدد باشد") from None
    if not 0 <= volume <= MAX_PLAN_VOLUME_GB:
        raise ValueError("حجم پلن نامعتبر است")
    return volume


class PlanDeleteBlocked(Exception):
    """Plan cannot be deleted because dependents still reference it (FK RESTRICT)."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def catalog_owner_id(staff: dict | None) -> int | None:
    """Reseller bot_user_id for their catalog; None = platform (admin) catalog only.

    Non-admin without a shop id returns None; callers must use
    ``apply_catalog_owner_filter`` / ``require_catalog_owner_id`` which fail
    closed for that case (never treat as platform).
    """
    if not staff:
        return None
    if is_platform_admin(staff):
        return None
    return shop_owner_id(staff)


def require_catalog_owner_id(staff: dict | None) -> int | None:
    """Owner id for catalog writes: admin → None (platform); reseller → positive id.

    Raises ShopScopeError for any non-admin without a shop scope so they cannot
    create/edit platform plans or settings.
    """
    if is_platform_admin(staff):
        return None
    rid = shop_owner_id(staff)
    if not rid:
        raise ShopScopeError(
            "حساب شما به فروشگاه متصل نیست — دسترسی به کاتالوگ ادمین اصلی مجاز نیست"
        )
    return rid


def apply_catalog_owner_filter(query, staff: dict | None):
    """Filter plans to the staff shop. Non-admin without scope → empty result."""
    if is_platform_admin(staff):
        return query.where(Plan.owner_reseller_id.is_(None))
    if not staff:
        # Unauthenticated/internal callers: platform catalog only
        return query.where(Plan.owner_reseller_id.is_(None))
    rid = shop_owner_id(staff)
    if not rid:
        # Fail closed: never show platform catalog to secondary staff
        return query.where(Plan.id < 0)
    return query.where(Plan.owner_reseller_id == rid)


def plan_belongs_to_staff(plan: Plan | None, staff: dict | None) -> bool:
    if not plan:
        return False
    if is_platform_admin(staff):
        return plan.owner_reseller_id is None
    if not staff:
        return plan.owner_reseller_id is None
    rid = shop_owner_id(staff)
    if not rid:
        return False
    return int(plan.owner_reseller_id or 0) == rid


def _admin_pg_unrestricted(staff: dict | None) -> bool:
    """True for a genuine platform Owner whose env PasarGuard account has no
    group/template restriction.

    ``role == "admin"`` alone is not enough: a Hybrid Owner setup may point
    the platform ``.env`` PG credentials at a *limited* PasarGuard admin
    (``pg_is_owner`` is explicitly ``False`` in that case, set by
    ``pg_access.enrich_platform_admin_staff``). Such an account must go
    through the exact same ``allowed_group_ids`` / ``allowed_template_ids``
    filtering as any other role — otherwise a platform admin's own
    PasarGuard-side group restriction (e.g. only groups 1 and 2) would be
    silently ignored in the web panel. Missing key (unenriched / legacy
    staff dict, or non-Hybrid single-owner deployments) defaults to True to
    preserve prior behavior.
    """
    if not staff or staff.get("role") != "admin":
        return False
    return bool(staff.get("pg_is_owner", True))


def _allowed_id_set(raw) -> set[int] | None:
    """Parse allow-list.

    ``None`` input → None (unresolved — callers must not treat as unrestricted
    for non-Owner mutations). Invalid payloads → empty set (deny everything).
    """
    if raw is None:
        return None
    try:
        return {int(x) for x in raw}
    except (TypeError, ValueError):
        return set()


def filter_templates_for_staff(
    items: list[dict],
    staff: dict | None,
    *,
    trust_client_scope: bool | None = None,
) -> list[dict]:
    """Filter templates for restricted staff.

    When ``allowed_template_ids`` is None:
    - trust_client_scope True (reseller own-token lists) → keep items
    - trust_client_scope False → fail closed ``[]`` (no unrestricted owner lists)
    """
    if not staff or _admin_pg_unrestricted(staff):
        return items
    if trust_client_scope is None:
        from app.services.pg_read import trust_pg_list_scope

        trust_client_scope = trust_pg_list_scope(staff)
    access = staff.get("pg_access") or {}
    allowed = _allowed_id_set(access.get("allowed_template_ids"))
    if allowed is None:
        return items if trust_client_scope else []
    if not allowed:
        return []
    return [t for t in items if int(t.get("id") or 0) in allowed]


def _templates_within_groups(items: list[dict], staff: dict | None) -> list[dict]:
    """Without templates that put users in a group outside the role: PasarGuard refuses to use them.

    A sale plan on such a template would fail after the customer paid. Rows of the simple list do not
    name their groups and stay.
    """
    if not staff or _admin_pg_unrestricted(staff):
        return items
    allowed = _allowed_id_set((staff.get("pg_access") or {}).get("allowed_group_ids"))
    if allowed is None:
        return items
    return [t for t in items if set(t.get("group_ids") or ()) <= allowed]


def filter_groups_for_staff(
    items: list[dict],
    staff: dict | None,
    *,
    trust_client_scope: bool | None = None,
) -> list[dict]:
    if not staff or _admin_pg_unrestricted(staff):
        return items
    if trust_client_scope is None:
        from app.services.pg_read import trust_pg_list_scope

        trust_client_scope = trust_pg_list_scope(staff)
    access = staff.get("pg_access") or {}
    allowed = _allowed_id_set(access.get("allowed_group_ids"))
    if allowed is None:
        return items if trust_client_scope else []
    if not allowed:
        return []
    return [g for g in items if int(g.get("id") or 0) in allowed]


def staff_must_select_groups(visible_groups: Sequence[Any] | None) -> bool:
    """True when custom create/edit must require at least one selected group.

    Call only after a successful groups fetch, with the staff-filtered list.
    A non-empty visible list keeps the legacy mandatory picker; an empty list
    means this admin cannot see groups (panel may still bind defaults), so
    selection is optional and ``group_ids`` should be omitted when unset.
    """
    return bool(visible_groups)


def resolve_user_write_group_ids(
    selected: Sequence[int] | None,
    *,
    visible_groups: Sequence[Any] | None,
) -> list[int] | None:
    """Validate selection against visibility; return payload ``group_ids`` or omit.

    Returns ``None`` when the key must be omitted (empty selection and
    selection is optional). Raises ``ValueError`` with a safe Persian message
    when selection is required but empty. Callers still run
    ``groups_allowed_for_staff`` / ``catalog_groups_allowed`` on a non-empty
    result.
    """
    ids = [int(x) for x in (selected or []) if int(x) > 0]
    if staff_must_select_groups(visible_groups) and not ids:
        raise ValueError("حداقل یک گروه انتخاب کنید")
    return ids or None


def _platform_role_was_read(staff: dict) -> bool:
    """True when the platform admin's PasarGuard role came from a live read.

    The role (and its ``access`` block) is attached only after a successful
    capability probe; a failed probe leaves no ``pg_role`` on the staff dict.
    """
    return isinstance(staff.get("pg_role"), dict)


def _missing_allow_list_permits(staff: dict) -> bool:
    """Decide a write when the role has no template/group allow-list.

    PasarGuard stores ``None`` for "no restriction", which is the default for
    every new role. For the platform admin that answer is only trusted once
    the role was actually read: the platform client signs in as that same
    PasarGuard account, so PasarGuard still enforces the role on the write.
    An unread role stays denied. Resellers and credentialed staff are scoped
    by their own client.
    """
    if is_platform_admin(staff):
        return _platform_role_was_read(staff)
    return bool(staff_pg_credentials_ready(staff))


def template_allowed_for_staff(staff: dict | None, template_id: int | None) -> bool:
    """Mutation/object check. Missing allow-list is NOT unrestricted for non-Owner (M1)."""
    if template_id is None:
        return False
    if not staff or _admin_pg_unrestricted(staff):
        return True
    access = staff.get("pg_access") or {}
    allowed = _allowed_id_set(access.get("allowed_template_ids"))
    if allowed is None:
        return _missing_allow_list_permits(staff)
    if not allowed:
        return False
    return int(template_id) in allowed


def groups_allowed_for_staff(staff: dict | None, group_ids: list[int]) -> bool:
    """Mutation/object check. Missing allow-list is NOT unrestricted for non-Owner (M1)."""
    if not group_ids:
        return False
    if not staff or _admin_pg_unrestricted(staff):
        return True
    access = staff.get("pg_access") or {}
    allowed = _allowed_id_set(access.get("allowed_group_ids"))
    if allowed is None:
        return _missing_allow_list_permits(staff)
    if not allowed:
        return False
    return all(int(g) in allowed for g in group_ids)


PLAN_GROUPS_DENIED_MESSAGE = "به یکی از گروه‌های انتخاب‌شده دسترسی ندارید"
PLAN_TEMPLATE_DENIED_MESSAGE = "به این قالب دسترسی ندارید"
ROLE_REQUIRES_TEMPLATE_MESSAGE = (
    "نقش پاسارگارد این حساب ساخت سرویس بدون قالب را اجازه نمی‌دهد؛ پلن را با قالب بسازید."
)
PG_ROLE_UNREAD_MESSAGE = (
    "نقش پاسارگارد این حساب خوانده نشد، پس دسترسی قالب و گروه معلوم نیست. "
    "اتصال پاسارگارد را در تنظیمات آزمایش کنید و دوباره تلاش کنید."
)


def _platform_role_unread(staff: dict | None) -> bool:
    """The platform admin's limited PasarGuard role could not be read, so its allow-lists are unknown."""
    return bool(staff) and is_platform_admin(staff) and not _admin_pg_unrestricted(staff) and not _platform_role_was_read(staff)


def plan_template_denial(staff: dict | None, template_id: int | None) -> str | None:
    """Why a plan cannot use this template, or ``None`` when it can."""
    if template_allowed_for_staff(staff, template_id):
        return None
    return PG_ROLE_UNREAD_MESSAGE if _platform_role_unread(staff) else PLAN_TEMPLATE_DENIED_MESSAGE


def role_requires_template(staff: dict | None) -> bool:
    """True when PasarGuard rejects a user created without a template for this role.

    PasarGuard's ``access.require_template`` refuses manual (group-based)
    user creation for every non-owner admin, so a group plan would fail at
    delivery, after the customer paid.
    """
    if not staff or _admin_pg_unrestricted(staff):
        return False
    return bool((staff.get("pg_access") or {}).get("require_template"))


def plan_groups_denial(staff: dict | None, group_ids: list[int]) -> str | None:
    """Why a plan cannot be delivered with these groups, or ``None`` when it can."""
    if role_requires_template(staff):
        return ROLE_REQUIRES_TEMPLATE_MESSAGE
    if not groups_allowed_for_staff(staff, group_ids):
        return PG_ROLE_UNREAD_MESSAGE if _platform_role_unread(staff) else PLAN_GROUPS_DENIED_MESSAGE
    return None


CUSTOM_PLAN_LABEL = "پلن دلخواه"


def group_plans_blocked_by_role(
    staff: dict | None,
    plans: Sequence[Plan],
    *,
    custom_plan_enabled: bool = False,
    custom_plan_group_ids: str = "",
) -> list[str]:
    """Names of active group plans PasarGuard refuses to deliver for a template-only role.

    Shown on the plans page so operators see which plans need a template
    before a customer pays for one.
    """
    if not role_requires_template(staff):
        return []
    names = [
        str(p.name or p.id)
        for p in plans
        if p.is_active and (p.pg_group_ids or "").strip() and not p.pg_template_id
    ]
    if custom_plan_enabled and (custom_plan_group_ids or "").strip():
        names.append(CUSTOM_PLAN_LABEL)
    return names


def staff_can_create_pg_template(staff: dict | None) -> bool:
    """True only when the principal may perform templates.create (exact ACL)."""
    if not staff:
        return False
    from app.services.pg_access import staff_pg_action

    # Hybrid: platform admin also needs templates.create on the env PG role.
    return staff_pg_action(staff, "templates", "create")


async def _fetch_plan_catalog(
    fetch: Callable[[], Awaitable[Any]], key: str
) -> tuple[list[dict] | None, str | None]:
    """Run one catalog read; return ``(rows or None on failure, why the panel did not answer)``.

    A refusal for this role (403/404/405) only hides that list. Any other
    failure (rejected credentials, outage) is reported as a connection problem
    instead of looking like an empty catalog.
    """
    try:
        data = await fetch()
    except Exception as exc:
        log.warning("load_pg_plan_options %s unavailable: %s", key, redact(exc))
        return None, None if is_pg_permission_denied(exc) else pasarguard_error_text(exc)
    return as_list(data, key), None


async def _load_plan_templates(pg: Any) -> tuple[list[dict], str | None]:
    """Full template rows when the role may read them, else the simple list.

    A role with only ``templates.read_simple`` gets 403 on the full list;
    the simple list must still be offered instead of an empty one.
    """
    full, full_down = await _fetch_plan_catalog(pg.get_user_templates, "templates")
    if full:
        return full, None
    simple, simple_down = await _fetch_plan_catalog(pg.get_user_templates_simple, "templates")
    if simple is not None:
        return simple, None
    return full or [], full_down or simple_down


async def load_pg_plan_options(
    staff: dict | None = None,
    *,
    session=None,
) -> tuple[list[dict], list[dict], str | None]:
    """Templates + groups for plan forms, filtered to staff PG access.

    Uses tenant-safe read client (C1). Restricted staff without own credentials
    get empty lists (no owner-token fetch).
    """
    templates: list[dict] = []
    groups: list[dict] = []
    pg_error = None
    try:
        if staff and staff.get("role") != "admin":
            try:
                pg = await staff_pg_read_client(session, staff)
            except PgReadDenied as e:
                return [], [], e.message
        else:
            pg = get_pg()
        try:
            await pg.ensure_token()
        except Exception as e:
            log.warning("load_pg_plan_options token failed: %s", redact(e))
            return [], [], pasarguard_error_text(e)
        templates, templates_down = await _load_plan_templates(pg)
        groups, groups_down = await _fetch_plan_catalog(pg.get_groups_simple, "groups")
        pg_error = templates_down or groups_down
    except Exception as e:
        # Never surface raw PG/HTTP exception text to the panel (info leak).
        log.warning("load_pg_plan_options failed: %s", redact(e))
        pg_error = pasarguard_error_text(e)
    templates = templates or []
    groups = groups or []
    trust = trust_pg_list_scope(staff) if staff else True
    templates = filter_templates_for_staff(templates, staff, trust_client_scope=trust)
    templates = _templates_within_groups(templates, staff)
    groups = filter_groups_for_staff(groups, staff, trust_client_scope=trust)
    return templates, groups, pg_error


async def list_catalog_plans(
    session: AsyncSession,
    staff: dict | None,
    *,
    include_trial: bool = True,
) -> list[Plan]:
    q = exclude_custom_order_plans(apply_catalog_owner_filter(select(Plan), staff)).order_by(
        Plan.sort_order, Plan.id
    )
    plans = list((await session.execute(q)).scalars().all())
    if not include_trial:
        plans = [p for p in plans if not p.is_trial]
    return plans


async def plan_limit_issue(staff: dict | None, plan: Plan | None, *, session=None) -> str | None:
    """Return a human message when a saved user-facing plan exceeds live PG limits."""
    if not plan or not staff:
        return None
    try:
        data_limit = (
            int(float(plan.data_limit_gb) * (1024**3))
            if plan.data_limit_gb is not None
            else None
        )
    except (TypeError, ValueError):
        return "حجم پلن نامعتبر است"
    try:
        await assert_user_plan_within_limits(
            staff,
            data_limit=data_limit,
            duration_days=int(plan.duration_days or 0),
            label="پلن",
            session=session,
        )
        if not plan.pg_template_id:
            # A template plan's check reads the template from the panel; the list skips it
            # (one call per row) and leaves it to save and delivery.
            await assert_plan_devices_within_limits(
                staff, plan_device_limit(plan), template_id=None, label="پلن", session=session
            )
        await check_start_for_staff(
            staff, plan_start(plan), template_id=plan.pg_template_id or None,
            duration_days=int(plan.duration_days or 0), label="پلن", session=session,
        )
    except PgQuotaError as exc:
        return exc.message
    except ValueError as exc:
        return str(exc)
    if plan.pg_template_id and not template_allowed_for_staff(staff, int(plan.pg_template_id)):
        return "قالب انتخاب‌شده دیگر در دسترس این حساب نیست"
    if plan.pg_group_ids:
        try:
            gids = [
                int(x.strip()) for x in str(plan.pg_group_ids).split(",") if x.strip()
            ]
        except (TypeError, ValueError):
            return "گروه‌های پلن نامعتبر است"
        if gids and not groups_allowed_for_staff(staff, gids):
            return "یکی از گروه‌های این پلن دیگر در دسترس این حساب نیست"
    return None


def custom_range_limit_issue(
    *,
    min_gb: float,
    max_gb: float,
    min_days: int,
    max_days: int,
    snapshot: dict[str, Any] | None,
) -> str | None:
    """Pure UI hint from a preloaded quota snapshot for custom-plan settings."""
    snap = snapshot or {}
    if not snap.get("restricted"):
        return None
    data_max = snap.get("per_user_data_max")
    if data_max is not None and data_max > 0:
        try:
            if int(float(max_gb) * (1024**3)) > int(data_max):
                from app.services.formatting import format_bytes

                return f"حداکثر حجم پلن دلخواه نمی‌تواند بیشتر از {format_bytes(data_max)} باشد"
        except (TypeError, ValueError):
            return "حداکثر حجم پلن دلخواه نامعتبر است"
    expire_max = snap.get("per_user_expire_max")
    if expire_max is not None and expire_max > 0:
        now = datetime.now(timezone.utc).timestamp()
        seconds = int(max_days or 0) * 86400
        if seconds <= 0:
            return "حداکثر مدت پلن دلخواه باید مشخص باشد"
        if now + seconds - now > int(expire_max):
            days = max(1, int(int(expire_max) / 86400))
            return f"حداکثر مدت پلن دلخواه نمی‌تواند بیشتر از {days} روز باشد"
    return None


async def get_owned_plan(
    session: AsyncSession,
    plan_id: int,
    staff: dict | None,
) -> Plan | None:
    plan = await session.get(Plan, plan_id)
    if not plan_belongs_to_staff(plan, staff):
        return None
    return plan


def parse_group_ids_from_form(form: Any, *, prefix: str = "group_") -> list[int]:
    ids: list[int] = []
    for k, v in form.items():
        if str(k).startswith(prefix) and str(v).isdigit():
            ids.append(int(v))
    return ids


async def delete_sales_plan(session: AsyncSession, plan: Plan) -> None:
    """Detach historical references so a sold plan can actually be removed.

    Blocks only when a paid order is still mid-delivery. Raises PlanDeleteBlocked
    (never IntegrityError / HTTP 500). Does not commit — caller owns the transaction.
    """
    from app.db.models import ServiceAutomation

    if getattr(plan, "is_trial", False):
        raise PlanDeleteBlocked("پلن آزمایشی از این مسیر حذف نمی‌شود")
    outstanding = (
        await session.execute(
            select(Order.id)
            .where(
                Order.plan_id == plan.id,
                Order.status.in_(
                    [OrderStatus.PAID.value, OrderStatus.DELIVERING.value]
                ),
            )
            .limit(1)
        )
    ).first()
    if outstanding:
        raise PlanDeleteBlocked(
            "این پلن سفارش پرداخت‌شده در انتظار تحویل دارد؛ "
            "ابتدا وضعیت سفارش را مشخص کنید"
        )
    for model in (Order, UserService, FunnelEvent):
        await session.execute(
            update(model).where(model.plan_id == plan.id).values(plan_id=None)
        )
    await session.execute(
        update(PointsRule)
        .where(PointsRule.plan_id == plan.id)
        .values(plan_id=None, enabled=False)
    )
    await session.execute(
        update(ServiceAutomation)
        .where(ServiceAutomation.renew_plan_id == plan.id)
        .values(renew_plan_id=None)
    )
    await session.delete(plan)
    try:
        await session.flush()
    except IntegrityError as exc:
        log.warning(
            "shop plan delete blocked by FK after detach plan_id=%s: %s",
            getattr(plan, "id", None),
            exc,
        )
        raise PlanDeleteBlocked(
            "این پلن قابل حذف نیست چون هنوز به دادهٔ وابسته وصل است. "
            "پلن‌هایی که سفارش در حال تحویل دارند را نمی‌توان حذف کرد."
        ) from None


async def delete_shop_plan(session: AsyncSession, plan: Plan) -> None:
    """Compatibility wrapper — shop deletes use detach semantics via delete_sales_plan."""
    await delete_sales_plan(session, plan)


async def _count_where(session: AsyncSession, model, column, plan_id: int) -> int:
    return int(
        await session.scalar(
            select(func.count()).select_from(model).where(column == int(plan_id))
        )
        or 0
    )


async def reseller_plan_reference_counts(
    session: AsyncSession, plan_id: int
) -> dict[str, int]:
    """How many dependent rows still point at this reseller package plan."""
    pid = int(plan_id)
    return {
        "profiles": await _count_where(
            session, ResellerProfile, ResellerProfile.plan_id, pid
        ),
        "subscriptions": await _count_where(
            session, PgAdminSubscription, PgAdminSubscription.plan_id, pid
        ),
        "applications": await _count_where(
            session, ResellerApplication, ResellerApplication.plan_id, pid
        ),
        "next_period": await waiting_for(session, pid),
    }


def format_reseller_plan_delete_blocked(
    refs: dict[str, int], *, plan_name: str | None = None
) -> str:
    parts: list[str] = []
    n_prof = int(refs.get("profiles") or 0)
    n_sub = int(refs.get("subscriptions") or 0)
    n_app = int(refs.get("applications") or 0)
    n_next = int(refs.get("next_period") or 0)
    if n_prof:
        parts.append(f"{n_prof} نماینده")
    if n_sub:
        parts.append(f"{n_sub} اشتراک پاسارگارد")
    if n_app:
        parts.append(f"{n_app} درخواست نمایندگی")
    if n_next:
        parts.append(f"{n_next} انتخاب برای دورهٔ بعد")
    label = f"پلن نمایندگی «{plan_name}»" if plan_name else "این پلن نمایندگی"
    if not parts:
        return (
            f"{label} قابل حذف نیست چون هنوز به دادهٔ وابسته وصل است. "
            "پلن‌هایی که نماینده دارند را نمی‌توان حذف کرد."
        )
    joined = "، ".join(parts)
    return (
        f"{label} قابل حذف نیست چون هنوز به دادهٔ وابسته وصل است ({joined}). "
        "ابتدا نمایندگان/اشتراک‌های مرتبط را به پلن دیگری منتقل کنید، "
        "بعد دوباره تلاش کنید."
    )


async def delete_reseller_plan(session: AsyncSession, plan: ResellerPlan) -> None:
    """Delete a reseller package plan after FK pre-check + billing-rate cleanup.

    Raises PlanDeleteBlocked. Does not commit — caller owns the transaction.
    """
    if bool(getattr(plan, "is_system", False)):
        raise PlanDeleteBlocked("پلن سیستمی («ظرفیت فعلی») قابل حذف نیست")
    refs = await reseller_plan_reference_counts(session, int(plan.id))
    if any(int(v or 0) > 0 for v in refs.values()):
        raise PlanDeleteBlocked(
            format_reseller_plan_delete_blocked(
                refs, plan_name=getattr(plan, "name", None)
            )
        )
    from app.services.billing import delete_plan_billing_rate

    await delete_plan_billing_rate(session, int(plan.id))
    await session.delete(plan)
    try:
        await session.flush()
    except IntegrityError as exc:
        log.warning(
            "reseller plan delete blocked by FK after pre-check plan_id=%s: %s",
            getattr(plan, "id", None),
            exc,
        )
        raise PlanDeleteBlocked(
            format_reseller_plan_delete_blocked(
                refs, plan_name=getattr(plan, "name", None)
            )
            if any(int(v or 0) > 0 for v in refs.values())
            else (
                "این پلن نمایندگی قابل حذف نیست چون هنوز به دادهٔ وابسته وصل است. "
                "پلن‌هایی که نماینده دارند را نمی‌توان حذف کرد."
            )
        ) from None
