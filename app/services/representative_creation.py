"""Create a sub-representative and its PasarGuard admin so that a lost answer leaves nothing half-made.

The records, the share taken out of the parent and a ``pending`` provision are committed first. Then
the parent's own panel limits are lowered, and only then the admin is created, with its limits
already set, through the bot's own panel account; the parent needs no admin rights in PasarGuard. A
definite refusal removes the records and returns the share, and with it the money a PAYG parent paid
for it. An unknown outcome leaves the provision (and the charge) pending: ``finish_pending_children`` looks for the admin by the mark in its note and finishes it.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, OrgPrincipal, OrgPrincipalProvision, PgAdminSubscription, ResellerProfile
from app.services.admin_subscription_cleanup import delete_unheld_subscription
from app.services.billing import GB
from app.services.child_application_holds import Agreed, lock_carried_out
from app.services.child_packages import PackageTerms, start_period
from app.services.credential_policy import generate_compliant_password
from app.services.db_safe import rollback_quiet
from app.services.hand_added import NONE_ADDED, HandAdded, PgCapacityUnreadable, read_hand_added
from app.services.org_principals import DEPTH_TWO, create_principal
from app.services.pasarguard import PasarGuardError
from app.services.pg_role_admin import RoleRefused
from app.services.pg_role_ceiling import RoleCeilingError, assert_role_within_creator
from app.services.pg_role_safety import role_risks
from app.services.prepaid_shares import Purchase, alert_parent_credit, buy_share, settle_creation
from app.services.representative_group_roles import GroupError, child_role_id
from app.services.representative_limits import limits_payload, push_family_limits
from app.services.representative_permissions import write_child_permissions
from app.services.representative_rights import NOT_IN_PACKAGE, creation_state
from app.services.representative_role import safe_copy_of
from app.services.representative_share_changes import (
    AdminUse,
    assert_fits_room,
    parent_room,
    read_admin_use,
    write_share,
)
from app.services.representative_shares import Share, ShareError, mark_limits_changed
from app.services.secret_box import decrypt_secret, encrypt_secret
from app.services.volume_allocation import is_hard_panel_rejection, lock_reseller_profile

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
PANEL_PASSWORD_LENGTH = 20
STATUS_COMPLETED = "completed"
# A pending creation younger than this still belongs to the request that started it.
RETRY_AFTER = timedelta(minutes=2)
RETRY_BATCH = 20

PANEL_DOWN = "پاسارگارد پاسخ نداد؛ چیزی ساخته نشد. کمی بعد دوباره تلاش کنید"
PANEL_REFUSED = "پاسارگارد ساخت این نماینده را نپذیرفت و چیزی ساخته نشد"
NAME_TAKEN = "این نام کاربری از قبل وجود دارد؛ نام دیگری انتخاب کنید"
ROLE_UNREADABLE = "نقش شما در پاسارگارد خوانده نشد؛ چیزی ساخته نشد. کمی بعد دوباره تلاش کنید"
ROLE_NOT_SAFE = "نقش امن برای زیرمجموعه در پاسارگارد ساخته نشد؛ چیزی ساخته نشد. کمی بعد دوباره تلاش کنید"


class ChildProvisionError(ValueError):
    """Denied or failed creation of a sub-representative; the message is safe to show."""

    def __init__(self, message: str, *, code: str = "denied") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class NewChild:
    """A checked request: who gets the sub-representative and what it may use."""

    parent_principal_id: int
    parent_shop_id: int
    parent_admin: str
    username: str
    password: str
    share: Share
    scoped_key: str
    note: str | None = None
    # PasarGuard groups out of the parent's own; empty: every group the parent has.
    group_ids: tuple[int, ...] = ()
    # What a PAYG parent confirmed to pay for the volume.
    expected_amount: int | None = None
    # The parent's package it was made from; its time, groups and permissions are given with the volume.
    terms: PackageTerms | None = None
    # The paid or approved request it comes from; its buyer becomes the owner of the shop.
    agreed: Agreed | None = None


@dataclass(frozen=True, slots=True)
class PanelView:
    """What the panel said before anything was written."""

    parent_use: AdminUse
    role_id: int


def admin_mark(scoped_key: str) -> str:
    """The text in the panel admin's note that says which creation it belongs to."""
    return f"pgclock-rep:{hashlib.sha256(scoped_key.encode()).hexdigest()[:20]}"


def _limit_pair(share: Share) -> dict[str, Any]:
    return limits_payload(share.gb * int(GB), share.users, {})


async def _safe_role_id(pg: Any, parent_admin: str, group_ids: tuple[int, ...]) -> int:
    """The parent's own role, or a copy of it: safe while the parent's is not, and limited to ``group_ids``."""
    try:
        admin = await pg.get_admin(parent_admin)
        role = admin.get("role") if isinstance(admin, dict) else None
        role_id = int((role or {}).get("id") or (admin or {}).get("role_id") or 0)
        full = await pg.get_admin_role(role_id) if role_id > 0 else None
    except Exception as exc:
        logger.warning("role of representative %s unreadable", parent_admin, exc_info=True)
        raise ChildProvisionError(ROLE_UNREADABLE, code="role_unreadable") from exc
    if not isinstance(full, dict) or not full:
        raise ChildProvisionError(ROLE_UNREADABLE, code="role_unreadable")
    try:
        if group_ids:
            return await child_role_id(pg, parent_role=full, base_role={**full, "id": role_id}, group_ids=group_ids)
        if role_risks(full):
            role_id = await safe_copy_of(pg, full)
        await assert_role_within_creator(pg, role_id)
    except GroupError as exc:
        raise ChildProvisionError(str(exc), code="groups_refused") from exc
    except RoleCeilingError as exc:
        raise ChildProvisionError(str(exc), code="role_above_creator") from exc
    except (RoleRefused, PasarGuardError, httpx.HTTPError, OSError) as exc:
        logger.warning("safe role for a sub-representative of %s could not be made", parent_admin, exc_info=True)
        raise ChildProvisionError(ROLE_NOT_SAFE, code="role_not_safe") from exc
    return role_id


async def look_at_panel(session: AsyncSession, pg: Any, new: NewChild) -> PanelView:
    try:
        use = await read_admin_use(session, pg, new.parent_admin)
    except ShareError as exc:
        raise ChildProvisionError(PANEL_DOWN, code="panel_unavailable") from exc
    role_id = await _safe_role_id(pg, new.parent_admin, new.group_ids)
    gate, _admin = await pg.get_admin_gate(new.username)
    if gate == "ok":
        raise ChildProvisionError(NAME_TAKEN, code="pg_username_taken")
    if gate != "missing":
        raise ChildProvisionError(PANEL_DOWN, code="panel_unavailable")
    return PanelView(use, role_id)


async def assert_may_add_child(session: AsyncSession, parent_principal_id: int) -> None:
    refusal = (await creation_state(session, parent_principal_id)).refusal
    if refusal is not None:
        raise ChildProvisionError(refusal, code="not_allowed")


async def _assert_fits(session: AsyncSession, new: NewChild, use: AdminUse) -> None:
    parent = await lock_reseller_profile(session, new.parent_shop_id)
    if parent is None:
        raise ChildProvisionError(NOT_IN_PACKAGE, code="not_allowed")
    if new.agreed is not None:
        await lock_carried_out(session, new.agreed.application_id)
    # Counted under the parent's lock, so two creations at once cannot both take the last place.
    await assert_may_add_child(session, new.parent_principal_id)
    try:
        application_id = new.agreed.application_id if new.agreed is not None else None
        assert_fits_room(new.share, await parent_room(session, parent, use, except_application=application_id))
    except ShareError as exc:
        raise ChildProvisionError(str(exc), code="no_room") from exc


async def _add_records(session: AsyncSession, new: NewChild, role_id: int) -> tuple[int, int]:
    # Deferred: both modules import this one's error type through the provisioning entry point.
    from app.services.principal_web_identity import PrincipalWebIdentityError, attach_level2_web_identity
    from app.services.representative_unification import attach_shop_package_to_principal

    # Only the bot logs in to the panel with it; the owner may open that login later.
    secret = encrypt_secret(generate_compliant_password(PANEL_PASSWORD_LENGTH))
    if not secret:
        raise ChildProvisionError("ذخیرهٔ امن رمز ناموفق بود", code="encrypt_failed")
    child = await create_principal(
        session, parent_id=new.parent_principal_id, depth=DEPTH_TWO, pg_username=new.username, pg_password_enc=secret,
    )
    provision = OrgPrincipalProvision(
        idempotency_key=new.scoped_key, principal_id=int(child.id), pg_username=new.username, pg_role_id=role_id,
        created_by_principal_id=new.parent_principal_id, status=STATUS_PENDING,
    )
    session.add(provision)
    await session.flush()
    try:
        await attach_level2_web_identity(
            session, principal_id=int(child.id), web_username=new.username, password=new.password
        )
    except PrincipalWebIdentityError as exc:
        raise ChildProvisionError(exc.message, code=exc.code) from exc
    profile = await attach_shop_package_to_principal(
        session, child, pg_username=new.username, owner_id=new.agreed.buyer_id if new.agreed is not None else None
    )
    profile.pg_login_allowed = False
    sub = await write_share(session, profile, new.parent_admin, new.share)
    if new.terms is not None:
        start_period(sub, new.terms, datetime.now(timezone.utc))
        await write_child_permissions(session, int(profile.user_id), new.terms.permissions)
    return int(child.id), int(provision.id)


async def _pay(session: AsyncSession, new: NewChild) -> None:
    """A PAYG parent (locked by ``_assert_fits``) pays for the volume in the same transaction."""
    parent = await lock_reseller_profile(session, new.parent_shop_id)
    if parent is None:
        raise ChildProvisionError(NOT_IN_PACKAGE, code="not_allowed")
    try:
        await buy_share(
            session, parent, new.username, gb=new.share.gb, paid_gb=0,
            purchase=Purchase(expected_amount=new.expected_amount), request_key=admin_mark(new.scoped_key),
        )
    except ShareError as exc:
        raise ChildProvisionError(str(exc), code="not_paid") from exc


async def reserve_child(session: AsyncSession, new: NewChild, view: PanelView) -> tuple[int, int]:
    """Commit the records and the split under the parent's lock; returns principal and provision ids."""
    try:
        await _assert_fits(session, new, view.parent_use)
        ids = await _add_records(session, new, view.role_id)
        await _pay(session, new)
        await session.commit()
    except IntegrityError as exc:
        await rollback_quiet(session)
        raise ChildProvisionError(NAME_TAKEN, code="pg_username_taken") from exc
    except Exception:
        await rollback_quiet(session)
        raise
    return ids


async def _added_now(session: AsyncSession, pg: Any, parent_admin: str) -> HandAdded:
    try:
        return await read_hand_added(session, pg, parent_admin)
    except PgCapacityUnreadable:
        logger.warning("what was added by hand to %s is unknown: the panel did not answer", parent_admin)
        return NONE_ADDED


async def _undo(
    session: AsyncSession, provision_id: int, parent_admin: str, pg: Any, *, added: HandAdded | None = None
) -> None:
    """Remove a creation the panel has no admin for, and give the share back to the parent.

    ``added`` is what the parent had by hand before the creation; read here when the caller cannot know.
    """
    from app.services.resellers import revoke_reseller  # deferred: resellers imports the provisioning layer

    row = await session.get(OrgPrincipalProvision, provision_id, populate_existing=True)
    if row is None or row.status != STATUS_PENDING:
        return
    if added is None:
        added = await _added_now(session, pg, parent_admin)
    username, charge_key = str(row.pg_username), admin_mark(str(row.idempotency_key))
    shop_id = await session.scalar(select(ResellerProfile.user_id).where(ResellerProfile.pg_admin_username == username))
    if shop_id is not None:
        person = await session.get(BotUser, int(shop_id))
        customer_of = person.reseller_id if person is not None else None
        await revoke_reseller(session, int(shop_id), delete_pg_admin=False, commit=False, reason=PANEL_REFUSED)
        if person is not None:
            # Nothing was sold: whoever asked for it stays the customer of the shop they were with.
            person.reseller_id = customer_of
    await session.flush()
    await delete_unheld_subscription(session, username)
    await mark_limits_changed(session, parent_admin)
    await settle_creation(session, parent_admin, charge_key, created=False)
    await session.commit()
    await push_family_limits(session, parent_admin, pg, added={parent_admin: added})


async def _complete(session: AsyncSession, provision_id: int, parent_admin: str) -> None:
    key = await session.scalar(
        update(OrgPrincipalProvision)
        .where(OrgPrincipalProvision.id == provision_id, OrgPrincipalProvision.status == STATUS_PENDING)
        .values(status=STATUS_COMPLETED).returning(OrgPrincipalProvision.idempotency_key)
    )
    if key is not None:
        await settle_creation(session, parent_admin, admin_mark(str(key)), created=True)
    await session.commit()


async def _admin_payload(session: AsyncSession, provision_id: int, note: str | None) -> dict[str, Any] | None:
    """The admin as the committed records describe it; None when the creation is gone or its secret unreadable."""
    row = (await session.execute(
        select(OrgPrincipalProvision, OrgPrincipal.pg_password_enc, PgAdminSubscription)
        .join(OrgPrincipal, OrgPrincipal.id == OrgPrincipalProvision.principal_id)
        .join(PgAdminSubscription, PgAdminSubscription.pg_username == OrgPrincipalProvision.pg_username)
        .where(OrgPrincipalProvision.id == provision_id, OrgPrincipalProvision.status == STATUS_PENDING)
    )).first()
    password = decrypt_secret(row[1]) if row is not None else None
    if row is None or not password:
        return None
    provision, _secret, sub = row
    mark = admin_mark(str(provision.idempotency_key))
    return {
        "username": str(provision.pg_username),
        "password": password,
        "role_id": int(provision.pg_role_id or 0),
        "note": f"{note.strip()[:200]} {mark}" if note and note.strip() else mark,
        **_limit_pair(Share(gb=int(sub.base_gb or 0), users=int(sub.base_users or 0))),
    }


async def _is_ours(pg: Any, payload: dict[str, Any]) -> bool | None:
    """Whether the panel now has the admin of this creation; None when it cannot be told."""
    gate, admin = await pg.get_admin_gate(payload["username"])
    if gate == "missing":
        return False
    if gate != "ok" or admin is None:
        return None
    return str(payload["note"]).rsplit(" ", 1)[-1] in str(admin.get("note") or "")


async def _send(pg: Any, payload: dict[str, Any]) -> bool | None:
    """Create the admin; True: it exists, False: definitely refused, None: unknown."""
    try:
        await pg.create_admin(payload)
        return True
    except Exception as exc:
        refused = is_hard_panel_rejection(exc)
        logger.warning("creating panel admin %s failed (refused=%s)", payload["username"], refused, exc_info=True)
    try:
        ours = await _is_ours(pg, payload)
    except Exception:
        logger.warning("panel admin %s could not be looked up", payload["username"], exc_info=True)
        return None
    if ours is not False:
        return ours
    # Refused: the name belongs to somebody else's admin, or there is none. Not refused: it may still appear.
    return False if refused else None


async def send_child(
    session: AsyncSession, provision_id: int, parent_admin: str, pg: Any, *, note: str | None = None
) -> bool | None:
    """Create the reserved admin on the panel; True: done, False: undone, None: still pending."""
    payload = await _admin_payload(session, provision_id, note)
    await session.commit()  # Ends the read transaction before the panel is called.
    if payload is None:
        return None
    outcome = await _send(pg, payload)
    if outcome is True:
        await _complete(session, provision_id, parent_admin)
        await push_family_limits(session, parent_admin, pg)
    elif outcome is False:
        await _undo(session, provision_id, parent_admin, pg)
    return outcome


async def _parent_is_lowered(
    session: AsyncSession, parent_admin: str, child_admin: str, pg: Any, added: HandAdded = NONE_ADDED
) -> bool:
    """Lower the parent's panel limits before the child's admin exists, so the family never holds more."""
    # The child's own limits are sent with its admin; its flag would make the push look for that admin now.
    await session.execute(
        update(PgAdminSubscription).where(PgAdminSubscription.pg_username == child_admin)
        .values(limits_applied_version=PgAdminSubscription.limits_version)
    )
    await session.commit()
    return await push_family_limits(session, parent_admin, pg, added={parent_admin: added})


async def create_child(session: AsyncSession, new: NewChild, pg: Any) -> tuple[int, bool]:
    """Create the sub-representative; returns its principal id and whether the panel confirmed it."""
    await session.commit()  # The caller's reads are done; no transaction stays open while the panel answers.
    view = await look_at_panel(session, pg, new)
    principal_id, provision_id = await reserve_child(session, new, view)
    added = view.parent_use.added
    if not await _parent_is_lowered(session, new.parent_admin, new.username, pg, added):
        await _undo(session, provision_id, new.parent_admin, pg, added=added)
        raise ChildProvisionError(PANEL_DOWN, code="panel_unavailable")
    outcome = await send_child(session, provision_id, new.parent_admin, pg, note=new.note)
    if outcome is False:
        raise ChildProvisionError(PANEL_REFUSED, code="panel_refused")
    await alert_parent_credit(session, new.parent_shop_id)
    return principal_id, outcome is True


async def _finish_one(session: AsyncSession, provision_id: int, parent_admin: str, child_admin: str, pg: Any) -> bool:
    payload = await _admin_payload(session, provision_id, None)
    await session.commit()
    if payload is None:
        return False
    ours = await _is_ours(pg, payload)
    if ours is None:
        return False
    if ours:
        await _complete(session, provision_id, parent_admin)
        return True
    if not await _parent_is_lowered(session, parent_admin, child_admin, pg):
        return False
    return await send_child(session, provision_id, parent_admin, pg) is not None


async def finish_pending_children(session_factory: Callable[[], Any], pg: Any) -> int:
    """Scheduler pass: settle creations whose outcome was lost; returns how many were settled."""
    parent, owner = ResellerProfile, OrgPrincipal
    async with session_factory() as session:
        rows = (await session.execute(
            select(OrgPrincipalProvision.id, parent.pg_admin_username, OrgPrincipalProvision.pg_username)
            .join(owner, owner.id == OrgPrincipalProvision.created_by_principal_id)
            .join(parent, parent.id == owner.reseller_profile_id)
            .where(
                OrgPrincipalProvision.status == STATUS_PENDING,
                OrgPrincipalProvision.created_at < datetime.now(timezone.utc) - RETRY_AFTER,
            )
            .order_by(OrgPrincipalProvision.id).limit(RETRY_BATCH)
        )).all()
    settled = 0
    for provision_id, parent_admin, child_admin in rows:
        async with session_factory() as session:
            try:
                settled += await _finish_one(session, int(provision_id), str(parent_admin), str(child_admin), pg)
            except Exception:
                logger.exception("finishing sub-representative provision=%s failed", provision_id)
    return settled
