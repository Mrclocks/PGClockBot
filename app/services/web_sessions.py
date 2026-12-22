"""Sessions of the web panel: recorded at login, listed for their owner, ended one by one or together.

The signed cookie stays the proof of a login. This table can only take that away: a session ended here, or
opened before its account's ``valid_after``, no longer counts. Cookies from before the table existed carry
no id; they work until they expire or the account signs out everywhere.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, literal, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipalWebIdentity, PgStaffAccess, ResellerProfile, WebAccountSecurity, WebSession
from app.services.web_auth import load_web_admin, verify_password_hash, verify_web_admin

SESSION_LIFETIME = timedelta(days=7)
# The last visit is written at most this often per session.
SEEN_INTERVAL = timedelta(minutes=10)
LISTED_SESSIONS = 30


@dataclass(frozen=True, slots=True)
class SessionRow:
    sid: str
    device: str
    ip: str
    created_at: datetime
    last_seen_at: datetime
    is_current: bool


def account_of(payload: Mapping[str, Any]) -> str | None:
    """The login a session belongs to; None for a payload without a known login."""
    role = payload.get("role")
    if role == "admin":
        return "admin"
    id_key = {"reseller": "bot_user_id", "pg_staff": "pg_staff_id", "principal": "web_identity_id"}.get(str(role))
    identity = payload.get(id_key) if id_key else None
    return f"{role}:{int(identity)}" if identity else None


def device_label(user_agent: str) -> str:
    """A short name for a browser, such as «Chrome · Android»."""
    browsers = (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari"))
    systems = (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"), ("Mac OS", "Mac"),
               ("Linux", "Linux"))
    found = [next((name for mark, name in group if mark in user_agent), "") for group in (browsers, systems)]
    return " · ".join(filter(None, found)) or "مرورگر ناشناس"


async def open_session(
    session: AsyncSession, payload: Mapping[str, Any], *, ip: str, user_agent: str
) -> dict[str, Any]:
    """Record a login and return the cookie payload that names it. Commits."""
    account = account_of(payload)
    if account is None:
        return dict(payload)
    sid = secrets.token_hex(16)
    oldest = datetime.now(timezone.utc) - SESSION_LIFETIME
    await session.execute(delete(WebSession).where(WebSession.account == account, WebSession.created_at < oldest))
    session.add(WebSession(sid=sid, account=account, ip=ip[:64], user_agent=user_agent[:200]))
    await session.commit()
    return {**payload, "sid": sid, "iat": time.time()}


async def session_counts(session: AsyncSession, payload: Mapping[str, Any]) -> bool:
    """Whether a correctly signed session was not ended meanwhile; notes the visit."""
    account = account_of(payload)
    if account is None:
        return True  # the role checks after this one refuse it
    sid = str(payload.get("sid") or "")
    security = select(WebAccountSecurity.valid_after).where(WebAccountSecurity.account == account).scalar_subquery()
    recorded = select(WebSession).where(WebSession.sid == sid, WebSession.account == account).subquery()
    row = (await session.execute(
        select(security.label("valid_after"), recorded.c.sid, recorded.c.revoked_at, recorded.c.last_seen_at)
        .select_from(select(literal(1).label("one")).subquery().outerjoin(recorded, true()))
    )).one()
    if row.valid_after is not None and float(payload.get("iat") or 0) < row.valid_after.timestamp():
        return False
    if row.sid is None:
        # A cookie from before sessions were recorded, or a database restored from a backup older than this login.
        return True
    if row.revoked_at is not None:
        return False
    now = datetime.now(timezone.utc)
    if now - row.last_seen_at > SEEN_INTERVAL:
        await session.execute(update(WebSession).where(WebSession.sid == sid).values(last_seen_at=now))
        await session.commit()
    return True


async def list_sessions(session: AsyncSession, payload: Mapping[str, Any]) -> list[SessionRow]:
    account = account_of(payload)
    rows = await session.scalars(
        select(WebSession).where(
            WebSession.account == account, WebSession.revoked_at.is_(None),
            WebSession.created_at >= datetime.now(timezone.utc) - SESSION_LIFETIME,
        ).order_by(WebSession.last_seen_at.desc()).limit(LISTED_SESSIONS)
    )
    return [
        SessionRow(row.sid, device_label(row.user_agent), row.ip, row.created_at, row.last_seen_at,
                   is_current=row.sid == payload.get("sid"))
        for row in rows
    ]


async def end_session(session: AsyncSession, payload: Mapping[str, Any], sid: str) -> bool:
    """End one session of the same account; False when it is not one of its open sessions. Commits."""
    result = await session.execute(
        update(WebSession).where(
            WebSession.sid == sid, WebSession.account == account_of(payload), WebSession.revoked_at.is_(None),
        ).values(revoked_at=datetime.now(timezone.utc)).execution_options(synchronize_session=False)
    )
    await session.commit()
    return result.rowcount == 1


async def end_other_sessions(session: AsyncSession, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Sign the account out everywhere else; returns the payload this browser must carry from now on. Commits."""
    account = account_of(payload)
    if account is None:
        raise ValueError("این حساب نشست ثبت‌شده ندارد")
    now = datetime.now(timezone.utc)
    upsert = insert(WebAccountSecurity).values(account=account, valid_after=now)
    await session.execute(upsert.on_conflict_do_update(
        index_elements=[WebAccountSecurity.account], set_={"valid_after": upsert.excluded.valid_after},
    ))
    await session.execute(update(WebSession).where(
        WebSession.account == account, WebSession.revoked_at.is_(None), WebSession.sid != str(payload.get("sid") or ""),
    ).values(revoked_at=now).execution_options(synchronize_session=False))
    await session.commit()
    return {**payload, "iat": time.time()}


async def current_password_matches(session: AsyncSession, payload: Mapping[str, Any], password: str) -> bool:
    """Whether ``password`` is the panel password of the signed-in account."""
    role = payload.get("role")
    if role == "admin":
        username = load_web_admin().get("username") or ""
        return await asyncio.to_thread(verify_web_admin, username, password)
    columns = {
        "reseller": (ResellerProfile.web_password_hash, ResellerProfile.user_id, "bot_user_id"),
        "pg_staff": (PgStaffAccess.web_password_hash, PgStaffAccess.id, "pg_staff_id"),
        "principal": (OrgPrincipalWebIdentity.web_password_hash, OrgPrincipalWebIdentity.id, "web_identity_id"),
    }.get(str(role))
    if columns is None or not payload.get(columns[2]):
        return False
    password_hash, identity, key = columns
    stored = await session.scalar(select(password_hash).where(identity == int(payload[key])))
    return await asyncio.to_thread(verify_password_hash, password, stored)


async def account_by_username(session: AsyncSession, username: str) -> str | None:
    """The login with this web username; None when there is none."""
    name = username.strip().lower()
    if name == (load_web_admin().get("username") or "").lower():
        return "admin"
    for role, identity, column in (
        ("reseller", ResellerProfile.user_id, ResellerProfile.web_username),
        ("pg_staff", PgStaffAccess.id, PgStaffAccess.web_username),
        ("principal", OrgPrincipalWebIdentity.id, OrgPrincipalWebIdentity.web_username),
    ):
        found = await session.scalar(select(identity).where(func.lower(column) == name).limit(1))
        if found:
            return f"{role}:{int(found)}"
    return None
