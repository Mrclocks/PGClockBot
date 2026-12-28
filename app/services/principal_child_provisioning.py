"""A representative adds a sub-representative: who may, what is asked for, and repeating it safely.

The parent and the level always come from the signed-in representative, never from the request. The
records, the share and the PasarGuard admin are made by ``representative_creation``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import OrgPrincipal, OrgPrincipalProvision, ResellerProfile
from app.services.authz import authz_from_staff, has_active_org_principal
from app.services.child_application_holds import Agreed
from app.services.child_packages import IS_OFF, PackageTerms, shop_package, terms_of
from app.services.credential_policy import generate_compliant_password, validate_credentials
from app.services.db_safe import rollback_quiet
from app.services.org_principals import DEPTH_ONE, STATUS_ACTIVE, get_principal
from app.services.platform_identity import is_explicit_owner_staff
from app.services.representative_creation import (
    NAME_TAKEN,
    STATUS_PENDING,
    ChildProvisionError,
    NewChild,
    assert_may_add_child,
    create_child,
)
from app.services.representative_parent_state import subscription_stopped
from app.services.representative_rights import NOT_IN_PACKAGE, staff_may_create_children
from app.services.representative_share_changes import checked_share
from app.services.representative_shares import ShareError
from app.services.shop_usernames import wrap_representative_username

_KEY_PREFIX = "l2"
_KEY_MAX = 96  # leaves room for the ``l2:{parent_id}:`` prefix in the 128-character column

NOT_SIGNED_IN = "احراز هویت نشده"
NOT_ACTIVE = "حساب نمایندگی شما فعال نیست"
LEVEL_ONE_ONLY = "فقط نمایندهٔ سطح ۱ می‌تواند زیرمجموعه بسازد"
OWNER_CREATES_LEVEL_ONE = "زیرمجموعه را خود نماینده می‌سازد؛ ادمین اصلی فقط نمایندهٔ سطح ۱ می‌سازد"
PARENT_STOPPED = "اشتراک شما تمام یا متوقف شده است؛ اول آن را تمدید کنید"

__all__ = [
    "ChildProvisionError",
    "Level2ProvisionRequest",
    "Level2ProvisionResult",
    "assert_can_provision_level2_child",
    "provision_level2_child",
    "scoped_idempotency_key",
]


@dataclass(frozen=True, slots=True)
class Level2ProvisionRequest:
    """What the representative chose; an empty password means «make one»."""

    pg_username: str
    idempotency_key: str
    # Used only without a package.
    gb: int = 0
    users: int = 0
    pg_password: str = ""
    note: str | None = None
    # Empty: every group the representative has.
    group_ids: tuple[int, ...] = ()
    # The price a PAYG representative saw and confirmed for the volume.
    expected_amount: int | None = None
    # One of the representative's own packages; it decides the volume, users, groups, permissions and time.
    package_id: int | None = None
    # A request of a customer that is being carried out; it brings its package and what was agreed.
    agreed: Agreed | None = None


@dataclass(frozen=True, slots=True)
class Level2ProvisionResult:
    principal: OrgPrincipal
    parent_id: int
    pg_username: str
    # False when this key already made the sub-representative.
    created: bool
    # True while PasarGuard has not confirmed the admin; the scheduler finishes it.
    pending: bool
    # Shown once, right after creation; empty on a repeat.
    password: str = ""


def assert_can_provision_level2_child(staff: Mapping[str, Any] | None) -> None:
    """Only an active level-1 representative with the owner's permission; deny by default."""
    if not staff:
        raise ChildProvisionError(NOT_SIGNED_IN, code="unauthenticated")
    if is_explicit_owner_staff(staff):
        raise ChildProvisionError(OWNER_CREATES_LEVEL_ONE, code="owner_creates_l1_only")
    ctx = authz_from_staff(staff)
    if not has_active_org_principal(ctx):
        raise ChildProvisionError(NOT_ACTIVE, code="inactive_or_missing_principal")
    if ctx.depth != DEPTH_ONE or ctx.parent_id is None:
        raise ChildProvisionError(LEVEL_ONE_ONLY, code="not_level1")
    if not staff_may_create_children(staff):
        raise ChildProvisionError(NOT_IN_PACKAGE, code="not_allowed")


def _checked_key(raw: str | None) -> str:
    key = (raw or "").strip()
    if not key or len(key) > _KEY_MAX:
        raise ChildProvisionError("فرم ناقص است؛ صفحه را دوباره باز کنید", code="idempotency_invalid")
    return key


def scoped_idempotency_key(parent_id: int, client_key: str) -> str:
    """Bind the key to the representative, so another one cannot replay or read its result."""
    return f"{_KEY_PREFIX}:{int(parent_id)}:{client_key}"


async def _load_parent(session: AsyncSession, staff: Mapping[str, Any]) -> tuple[OrgPrincipal, ResellerProfile]:
    parent = await get_principal(session, int(staff["org_principal_id"]))
    if parent is None or str(parent.status) != STATUS_ACTIVE:
        raise ChildProvisionError(NOT_ACTIVE, code="parent_disabled")
    if int(parent.depth) != DEPTH_ONE:
        raise ChildProvisionError(LEVEL_ONE_ONLY, code="not_level1")
    profile = await session.get(ResellerProfile, int(parent.reseller_profile_id or 0))
    if profile is None or not profile.pg_admin_username:
        raise ChildProvisionError(NOT_IN_PACKAGE, code="not_allowed")
    if await subscription_stopped(session, profile):
        raise ChildProvisionError(PARENT_STOPPED, code="parent_stopped")
    return parent, profile


async def _earlier_result(session: AsyncSession, scoped_key: str, parent: OrgPrincipal) -> Level2ProvisionResult | None:
    row = await session.scalar(
        select(OrgPrincipalProvision).where(
            OrgPrincipalProvision.idempotency_key == scoped_key,
            OrgPrincipalProvision.created_by_principal_id == int(parent.id),
        )
    )
    child = await get_principal(session, int(row.principal_id)) if row is not None else None
    if row is None or child is None or child.parent_id != parent.id:
        return None
    return Level2ProvisionResult(
        principal=child, parent_id=int(parent.id), pg_username=str(row.pg_username), created=False,
        pending=row.status == STATUS_PENDING,
    )


async def _made_meanwhile(session: AsyncSession, scoped_key: str, staff: Mapping[str, Any]) -> Level2ProvisionResult | None:
    await rollback_quiet(session)
    parent = await get_principal(session, int(staff["org_principal_id"]))
    return await _earlier_result(session, scoped_key, parent) if parent is not None else None


async def _assert_name_is_free(session: AsyncSession, username: str) -> None:
    """No admin this platform knows, and not the bot's own panel account, may be taken over."""
    name = username.lower()
    known = await session.scalar(
        select(OrgPrincipal.id).where(func.lower(OrgPrincipal.pg_username) == name).limit(1)
    ) or await session.scalar(
        select(ResellerProfile.id)
        .where(or_(func.lower(ResellerProfile.pg_admin_username) == name, func.lower(ResellerProfile.web_username) == name))
        .limit(1)
    )
    if known is not None or name == (get_settings().pg_username or "").strip().lower():
        raise ChildProvisionError(NAME_TAKEN, code="pg_username_taken")


async def _package_terms(
    session: AsyncSession, profile: ResellerProfile, request: Level2ProvisionRequest, pg: Any
) -> PackageTerms | None:
    if request.agreed is not None:
        # An offer turned off after somebody bought it is still given.
        package = await shop_package(session, int(profile.user_id), request.agreed.package_id)
        return request.agreed.over(await terms_of(session, profile, package, pg))
    package_id = request.package_id
    if package_id is None:
        return None
    package = await shop_package(session, int(profile.user_id), package_id)
    if not package.is_active:
        raise ShareError(IS_OFF)
    return await terms_of(session, profile, package, pg)


async def _checked_child(
    session: AsyncSession, request: Level2ProvisionRequest, parent: OrgPrincipal, profile: ResellerProfile, key: str,
    pg: Any,
) -> NewChild:
    await assert_may_add_child(session, int(parent.id))
    password = request.pg_password or generate_compliant_password()
    username, error = validate_credentials(request.pg_username, password, lowercase_username=False)
    if error:
        raise ChildProvisionError(error, code="credentials_invalid")
    try:
        username = await wrap_representative_username(session, username)
        terms = await _package_terms(session, profile, request, pg)
        share = terms.share if terms is not None else checked_share(request.gb, request.users)
    except ShareError as exc:
        raise ChildProvisionError(str(exc), code="share_invalid") from exc
    except ValueError as exc:
        raise ChildProvisionError(str(exc), code="credentials_invalid") from exc
    await _assert_name_is_free(session, username)
    return NewChild(
        parent_principal_id=int(parent.id), parent_shop_id=int(profile.user_id),
        parent_admin=str(profile.pg_admin_username), username=username, password=password, share=share,
        scoped_key=key, note=request.note, group_ids=terms.group_ids if terms is not None else request.group_ids,
        expected_amount=request.expected_amount, terms=terms, agreed=request.agreed,
    )


async def provision_level2_child(
    session: AsyncSession, staff: Mapping[str, Any] | None, request: Level2ProvisionRequest
) -> Level2ProvisionResult:
    """Create a sub-representative under the signed-in representative; commits its own steps."""
    # Looked up at call time, so a rebuilt client is used.
    from app.services.pasarguard import get_pg

    assert_can_provision_level2_child(staff)
    parent, profile = await _load_parent(session, staff or {})
    key = scoped_idempotency_key(int(parent.id), _checked_key(request.idempotency_key))
    earlier = await _earlier_result(session, key, parent)
    if earlier is not None:
        return earlier
    try:
        pg = get_pg()
        new = await _checked_child(session, request, parent, profile, key, pg)
        principal_id, confirmed = await create_child(session, new, pg)
    except ChildProvisionError:
        # A double tap sends the same form twice at once; the slower one finds what the first just made.
        twin = await _made_meanwhile(session, key, staff or {})
        if twin is None:
            raise
        return twin
    child = await get_principal(session, principal_id)
    if child is None:
        raise ChildProvisionError(NAME_TAKEN, code="provision_failed")
    return Level2ProvisionResult(
        principal=child, parent_id=new.parent_principal_id, pg_username=new.username, created=True,
        pending=not confirmed, password=new.password,
    )
