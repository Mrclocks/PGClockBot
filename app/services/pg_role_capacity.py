"""PasarGuard roles offered for a reseller package, labelled with the limits each role brings.

A PasarGuard role can cap how many users an admin creates and how much volume one user
may get, but it has no cap on the admin's total volume. A reseller package writes its own
«حجم پایه» and «کاربر پایه» onto the reseller's admin, and those win over the role. The
labels and hints here tell the owner which limit applies before they pick a role.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from app.services.formatting import format_bytes
from app.services.numbers import to_fa_digits

logger = logging.getLogger(__name__)

ROLE_CAPACITY_HINT = (
    "سقف تعداد کاربر نماینده از «کاربر پایه»ی پلن می‌آید؛ اگر خالی بماند، سقف کاربر همین نقش اعمال می‌شود. "
    "حجم کل نماینده فقط از «حجم پایه»ی پلن می‌آید؛ نقش پاسارگارد سقف حجم کل ندارد و اگر حجم پایه خالی بماند، "
    "حجم کل نماینده نامحدود است. «حجم هر کاربر» نقش همیشه اعمال می‌شود."
)
ROLE_CAPACITY_HINT_PAYG = (
    "در پلن مصرفی نماینده نمی‌تواند کاربر یا حجم اضافه بخرد؛ "
    "اگر نقش سقف کاربر دارد و نماینده باید بیشتر بسازد، «کاربر پایه» را در پلن وارد کنید."
)
NO_USER_CAP = "بدون سقف کاربر"


class RoleSource(Protocol):
    async def get_admin_roles_with_limits(self) -> list[dict]: ...

    async def get_admin_roles(self) -> list[dict]: ...


@dataclass(frozen=True, slots=True)
class RoleChoice:
    """One role in a package's role picker; ``limits_known`` is False when the panel sent no limits."""

    id: int
    name: str
    max_users: int | None
    per_user_bytes_max: int | None
    limits_known: bool

    @property
    def label(self) -> str:
        """«name — limits» for a select option or a bot button."""
        summary = self.limits_summary
        return f"{self.name} — {summary}" if summary else self.name

    @property
    def limits_summary(self) -> str:
        if not self.limits_known:
            return ""
        users = f"حداکثر {to_fa_digits(self.max_users)} کاربر" if self.max_users else NO_USER_CAP
        if not self.per_user_bytes_max:
            return users
        return f"{users} · هر کاربر تا {to_fa_digits(format_bytes(self.per_user_bytes_max))}"


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def role_choice(role: Mapping[str, Any]) -> RoleChoice | None:
    """A picker entry for ``role``, or ``None`` when it carries no usable id."""
    role_id = _positive_int(role.get("id"))
    if role_id is None:
        return None
    limits = role.get("limits")
    limits_known = isinstance(limits, Mapping)
    limits = limits if isinstance(limits, Mapping) else {}
    return RoleChoice(
        id=role_id,
        name=str(role.get("name") or "").strip() or f"نقش {to_fa_digits(role_id)}",
        max_users=_positive_int(limits.get("max_users")),
        per_user_bytes_max=_positive_int(limits.get("data_limit_max")),
        limits_known=limits_known,
    )


def role_choices(roles: list[Any]) -> list[RoleChoice]:
    return [choice for role in roles if isinstance(role, Mapping) and (choice := role_choice(role)) is not None]


async def load_role_choices(client: RoleSource) -> list[RoleChoice]:
    """Roles with their limits; falls back to names only when the full list cannot be read."""
    try:
        roles = await client.get_admin_roles_with_limits()
    except Exception:
        # The bot's panel account may only read the lightweight list; names still let the owner pick.
        logger.warning("PasarGuard role limits unavailable; offering role names only", exc_info=True)
        roles = []
    if not roles:
        try:
            roles = await client.get_admin_roles()
        except Exception:
            logger.warning("PasarGuard role list unavailable", exc_info=True)
            roles = []
    return role_choices(roles if isinstance(roles, list) else [])
