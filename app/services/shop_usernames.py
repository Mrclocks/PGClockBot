"""Usernames for new shops.

A shop's web login and its PasarGuard admin share one username, and it cannot be
changed later, so every new name is built here: the name the main admin or the
applicant chose (or a generated one), wrapped in the main admin's prefix and suffix,
then checked to be valid for PasarGuard and free both locally and on the panel.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgStaffAccess, ResellerProfile
from app.services.users import get_setting
from app.services.web_auth import load_web_admin, validate_web_username

PREFIX_SETTING = "shop_username_prefix"
SUFFIX_SETTING = "shop_username_suffix"
AFFIX_MAX_LENGTH = 32
GENERATED_BASE = "shop"
GENERATE_ATTEMPTS = 12

USERNAME_TAKEN = "این نام کاربری قبلاً گرفته شده — نام دیگری انتخاب کنید"
USERNAME_TAKEN_ON_PANEL = "این نام کاربری در پاسارگارد برای ادمین دیگری ثبت است — نام دیگری انتخاب کنید"
USERNAME_RESERVED = "این نام کاربری برای ادمین اصلی رزرو است"
PANEL_UNREACHABLE = "پاسارگارد در دسترس نیست و آزاد بودن نام بررسی نشد — کمی بعد دوباره تلاش کنید"
AFFIX_INVALID = (
    "پیشوند یا پسوند نام نماینده در تنظیمات نامعتبر است — "
    "فقط حروف انگلیسی، عدد و - _ @ . و حداکثر ۳۲ کاراکتر"
)
NO_FREE_NAME = "ساخت نام کاربری یکتا ناموفق بود — دوباره تلاش کنید"

_SEPARATORS = "-_@."
_AFFIX_RE = re.compile(r"[a-z0-9@._-]*")


class AdminLookup(Protocol):
    async def get_admin_gate(self, username: str) -> tuple[str, dict | None]: ...


class UsernameTakenError(ValueError):
    """The name is valid but someone already uses it; the caller may pick another."""


class PanelUnreachableError(ValueError):
    """PasarGuard did not answer, so whether the name is free there is unknown."""


def _join(left: str, right: str) -> str:
    if not left or not right:
        return left + right
    if left[-1] in _SEPARATORS or right[0] in _SEPARATORS:
        return left + right
    return f"{left}_{right}"


@dataclass(frozen=True, slots=True)
class ShopUsernameAffixes:
    prefix: str = ""
    suffix: str = ""

    def apply(self, base: str) -> str:
        """Wrap ``base``; a part the user already typed is not added twice."""
        core = base.strip().lower()
        if self.prefix and core.startswith(self.prefix):
            core = core[len(self.prefix):].lstrip(_SEPARATORS) or core
        if self.suffix and core.endswith(self.suffix):
            core = core[: -len(self.suffix)].rstrip(_SEPARATORS) or core
        return _join(_join(self.prefix, core), self.suffix)


def _clean_affix(raw: str) -> str:
    value = (raw or "").strip().lower()
    if len(value) > AFFIX_MAX_LENGTH or not _AFFIX_RE.fullmatch(value):
        raise ValueError(AFFIX_INVALID)
    return value


async def load_shop_username_affixes(session: AsyncSession) -> ShopUsernameAffixes:
    """The main admin's prefix and suffix; shops have no say in another shop's name."""
    prefix = await get_setting(session, PREFIX_SETTING, "", reseller_id=0)
    suffix = await get_setting(session, SUFFIX_SETTING, "", reseller_id=0)
    return ShopUsernameAffixes(prefix=_clean_affix(prefix), suffix=_clean_affix(suffix))


async def _is_taken_locally(session: AsyncSession, username: str) -> bool:
    reseller_hit = await session.scalar(
        select(ResellerProfile.id)
        .where(
            or_(
                func.lower(ResellerProfile.web_username) == username,
                func.lower(ResellerProfile.pg_admin_username) == username,
            )
        )
        .limit(1)
    )
    if reseller_hit is not None:
        return True
    staff_hit = await session.scalar(
        select(PgStaffAccess.id)
        .where(
            or_(
                func.lower(PgStaffAccess.web_username) == username,
                func.lower(PgStaffAccess.pg_username) == username,
            )
        )
        .limit(1)
    )
    return staff_hit is not None


def _owner_username() -> str:
    return (load_web_admin().get("username") or "").strip().lower()


def preview_shop_username(raw: str, affixes: ShopUsernameAffixes) -> str:
    """The final name for ``raw``, or ``ValueError`` when PasarGuard would reject it."""
    cleaned, error = validate_web_username(affixes.apply(raw), lowercase=True)
    if error:
        raise ValueError(error)
    return cleaned


async def check_chosen_shop_username(
    session: AsyncSession,
    raw: str,
    *,
    affixes: ShopUsernameAffixes,
    panel: AdminLookup | None,
) -> str:
    """Return the final name for a chosen ``raw`` name, or raise ``ValueError``.

    ``panel`` is given when a PasarGuard admin will be created under this name; an
    unreachable panel refuses rather than risking a clash with an existing admin.
    ``UsernameTakenError`` marks a valid name that is already in use.
    """
    cleaned = preview_shop_username(raw, affixes)
    if cleaned == _owner_username():
        raise UsernameTakenError(USERNAME_RESERVED)
    if await _is_taken_locally(session, cleaned):
        raise UsernameTakenError(USERNAME_TAKEN)
    if panel is not None:
        gate, _admin = await panel.get_admin_gate(cleaned)
        if gate == "ok":
            raise UsernameTakenError(USERNAME_TAKEN_ON_PANEL)
        if gate != "missing":
            raise PanelUnreachableError(PANEL_UNREACHABLE)
    return cleaned


async def generate_shop_username(session: AsyncSession, *, affixes: ShopUsernameAffixes) -> str:
    """A free random name; with a prefix the random part needs no ``shop`` word."""
    owner = _owner_username()
    for _ in range(GENERATE_ATTEMPTS):
        token = secrets.token_hex(3)
        base = token if affixes.prefix else f"{GENERATED_BASE}_{token}"
        candidate = preview_shop_username(base, affixes)
        if candidate != owner and not await _is_taken_locally(session, candidate):
            return candidate
    raise ValueError(NO_FREE_NAME)


def naming_hint(affixes: ShopUsernameAffixes) -> str:
    """Rules shown wherever a shop name is typed, with the main admin's wrapping."""
    hint = "۳ تا ۱۲۸ کاراکتر؛ فقط حروف انگلیسی، عدد و - _ @ . (بدون دو نماد پشت‌سرهم)."
    if affixes.prefix or affixes.suffix:
        hint += f"\nنام نهایی به این شکل ساخته می‌شود: {affixes.apply('name')}"
    return hint + "\nاین نام بعداً قابل تغییر نیست."


async def wrap_representative_username(session: AsyncSession, username: str) -> str:
    """A representative's typed PasarGuard name with the main admin's prefix and suffix.

    Without a prefix or suffix the name is kept exactly as typed, as before.
    """
    affixes = await load_shop_username_affixes(session)
    if not (affixes.prefix or affixes.suffix):
        return username
    return preview_shop_username(username, affixes)
