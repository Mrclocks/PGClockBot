"""Optional second login step: a six-digit code from an authenticator app (RFC 6238), or a recovery code.

Off for every account until its owner turns it on. A code is accepted once: the newest accepted time step is
moved forward in the same statement that accepts it, so two requests with one code cannot both pass.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime, timezone
from urllib.parse import quote

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WebAccountSecurity
from app.services.numbers import normalize_digits
from app.services.secret_box import decrypt_secret, encrypt_secret

STEP_SECONDS = 30
DIGITS = 6
# A phone clock may be one step off either way.
ALLOWED_DRIFT = 1
RECOVERY_CODES = 8
ISSUER = "PGClockBot"


def totp_code(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def _matching_step(secret: str, code: str, now: float) -> int | None:
    current = int(now // STEP_SECONDS)
    for step in range(current - ALLOWED_DRIFT, current + ALLOWED_DRIFT + 1):
        if secrets.compare_digest(totp_code(secret, step), code):
            return step
    return None


def _clean(code: str) -> str:
    return "".join(normalize_digits(code or "").split()).replace("-", "").lower()


def _hash(code: str) -> str:
    # The codes are 50 random bits, so a plain digest is enough.
    return hashlib.sha256(_clean(code).encode("utf-8")).hexdigest()


def setup_uri(secret: str, username: str) -> str:
    label = quote(f"{ISSUER}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={ISSUER}&digits={DIGITS}&period={STEP_SECONDS}"


async def _row(session: AsyncSession, account: str) -> WebAccountSecurity | None:
    return await session.scalar(
        select(WebAccountSecurity).where(WebAccountSecurity.account == account).execution_options(populate_existing=True)
    )


async def is_enabled(session: AsyncSession, account: str | None) -> bool:
    if account is None:
        return False
    row = await _row(session, account)
    return row is not None and row.totp_enabled_at is not None


async def recovery_codes_left(session: AsyncSession, account: str) -> int:
    row = await _row(session, account)
    return len(row.recovery_hashes.split()) if row else 0


async def begin_setup(session: AsyncSession, account: str) -> str:
    """Store a new secret that is not in force yet and return it; ValueError when the step is already on."""
    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    sealed = encrypt_secret(secret)
    if not sealed:
        raise ValueError("ذخیرهٔ امن کلید ممکن نشد؛ دوباره تلاش کنید.")
    upsert = insert(WebAccountSecurity).values(account=account, totp_secret=sealed)
    result = await session.execute(upsert.on_conflict_do_update(
        index_elements=[WebAccountSecurity.account],
        set_={"totp_secret": upsert.excluded.totp_secret, "totp_last_step": 0, "recovery_hashes": ""},
        where=WebAccountSecurity.totp_enabled_at.is_(None),
    ))
    await session.commit()
    if result.rowcount != 1:
        raise ValueError("ورود دومرحله‌ای همین حالا روشن است.")
    return secret


async def pending_secret(session: AsyncSession, account: str) -> str | None:
    """The secret waiting for its first code, or None."""
    row = await _row(session, account)
    return decrypt_secret(row.totp_secret) if row and row.totp_secret and row.totp_enabled_at is None else None


async def finish_setup(session: AsyncSession, account: str, code: str) -> list[str]:
    """Turn the step on after a correct first code; returns the recovery codes, shown only now."""
    secret = await pending_secret(session, account)
    if not secret:
        raise ValueError("اول «روشن کردن» را بزنید و کد تازه را اسکن کنید.")
    step = _matching_step(secret, _clean(code), time.time())
    if step is None:
        raise ValueError("کد درست نیست؛ ساعت گوشی را بررسی کنید و کد تازه را بنویسید.")
    codes = [base64.b32encode(secrets.token_bytes(7)).decode("ascii")[:10].lower() for _ in range(RECOVERY_CODES)]
    result = await session.execute(update(WebAccountSecurity).where(
        WebAccountSecurity.account == account, WebAccountSecurity.totp_enabled_at.is_(None),
    ).values(
        totp_enabled_at=datetime.now(timezone.utc), totp_last_step=step, recovery_hashes=" ".join(map(_hash, codes)),
    ).execution_options(synchronize_session=False))
    await session.commit()
    if result.rowcount != 1:
        raise ValueError("ورود دومرحله‌ای همین حالا روشن است.")
    return [f"{code[:5]}-{code[5:]}" for code in codes]


async def accept_code(session: AsyncSession, account: str, code: str) -> bool:
    """Use up a current app code or a recovery code; False when it is wrong or was used before. Commits."""
    row = await _row(session, account)
    secret = decrypt_secret(row.totp_secret) if row and row.totp_enabled_at is not None else None
    if row is None or not secret:
        return False
    step = _matching_step(secret, _clean(code), time.time())
    claim = update(WebAccountSecurity).where(WebAccountSecurity.account == account)
    if step is not None:
        claim = claim.where(WebAccountSecurity.totp_last_step < step).values(totp_last_step=step)
    else:
        hashes = row.recovery_hashes.split()
        used = _hash(code)
        if used not in hashes:
            return False
        claim = claim.where(WebAccountSecurity.recovery_hashes == row.recovery_hashes).values(
            recovery_hashes=" ".join(item for item in hashes if item != used)
        )
    result = await session.execute(claim.execution_options(synchronize_session=False))
    await session.commit()
    return result.rowcount == 1


async def turn_off(session: AsyncSession, account: str) -> bool:
    """Remove the second step; False when it was not on. Commits."""
    result = await session.execute(update(WebAccountSecurity).where(
        WebAccountSecurity.account == account, WebAccountSecurity.totp_enabled_at.is_not(None),
    ).values(totp_secret=None, totp_enabled_at=None, totp_last_step=0, recovery_hashes="")
     .execution_options(synchronize_session=False))
    await session.commit()
    return result.rowcount == 1
