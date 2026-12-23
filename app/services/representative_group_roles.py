"""PasarGuard roles that limit a representative to some groups: the package's, or a part of its parent's.

PasarGuard itself enforces the groups through the role of the admin (``access.allowed_group_ids``):
creating a user, moving one to another group and using a template outside them are all refused, and
users already in another group stay in it. So a limit is always a role, made once per combination
and found again by its content.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Mapping
from typing import Any

import httpx

from app.db.models import ResellerPlan
from app.services.pasarguard import PasarGuardError, parse_group_ids
from app.services.pg_role_admin import RoleRefused
from app.services.pg_role_ceiling import assert_role_within_creator
from app.services.representative_role import allowed_groups, role_with_groups
from app.services.representative_shares import ShareError

logger = logging.getLogger(__name__)

PANEL_ERRORS = (PasarGuardError, httpx.HTTPError, OSError)

PICK_ONE = "حداقل یک گروه انتخاب کنید"
NOT_OFFERED = "یکی از گروه‌های انتخاب‌شده دیگر در دسترس بالادست نیست؛ صفحه را تازه کنید"
ROLE_NOT_MADE = "نقش محدود به این گروه‌ها در پاسارگارد ساخته نشد؛ چیزی تغییر نکرد. کمی بعد دوباره تلاش کنید"
NO_ROLES = "این پاسارگارد نقش ندارد و نمی‌تواند گروه‌های نماینده را محدود کند؛ «محدود به همین گروه‌ها» را در پلن خاموش کنید"
NONE_LEFT = "هیچ‌کدام از گروه‌های این پلن در پاسارگارد یا در نقش انتخابی پلن نیست؛ گروه‌های پلن را ویرایش کنید"


class GroupError(ShareError):
    """A refused choice of groups; the message is safe to show."""


def plan_group_limit(plan: ResellerPlan | None) -> list[int]:
    """The groups new representatives of this package are limited to; empty for no limit."""
    if plan is None or getattr(plan, "limit_to_groups", False) is not True:
        return []
    return parse_group_ids(plan.pg_group_ids)


async def group_names(client: Any) -> dict[int, str]:
    rows = await client.get_groups_simple()
    return {int(row["id"]): str(row.get("name") or row["id"]) for row in rows if row.get("id") is not None}


async def plan_role_id(client: Any, plan: ResellerPlan | None, role_id: int | None) -> int | None:
    """The role for a new representative of ``plan``: ``role_id``, limited to the package's groups when it asks for it."""
    wanted = plan_group_limit(plan)
    if not wanted:
        return role_id
    if role_id is None:
        raise GroupError(NO_ROLES)
    try:
        role, names = await asyncio.gather(client.get_admin_role(int(role_id)), group_names(client))
        if role.get("is_owner") is True:
            return role_id  # Refused by the check of the role itself.
        reach = allowed_groups(role)
        groups = [gid for gid in wanted if gid in names and (reach is None or gid in reach)]
        if not groups:
            raise GroupError(NONE_LEFT)
        return await role_with_groups(client, role, groups, names)
    except RoleRefused as exc:
        raise GroupError(str(exc)) from exc
    except PANEL_ERRORS as exc:
        logger.warning("role limited to the groups of package %s not available", plan.id if plan else None, exc_info=True)
        raise GroupError(ROLE_NOT_MADE) from exc


def offered_groups(parent_role: Mapping[str, Any], names: Mapping[int, str]) -> dict[int, str]:
    reach = allowed_groups(parent_role)
    return {gid: name for gid, name in names.items() if reach is None or gid in reach}


async def child_role_id(
    client: Any, *, parent_role: Mapping[str, Any], base_role: Mapping[str, Any], group_ids: Collection[int]
) -> int:
    """The id of a role like ``base_role`` that reaches ``group_ids``, all of them among the parent's own groups."""
    names = await group_names(client)
    offered, chosen = offered_groups(parent_role, names), set(group_ids)
    if not chosen:
        raise GroupError(PICK_ONE)
    if not chosen <= offered.keys():
        raise GroupError(NOT_OFFERED)
    # Everything the parent has stays "as the parent", so groups added to the panel later are not cut off.
    reach = allowed_groups(parent_role) if chosen == offered.keys() else sorted(chosen)
    role_id = await role_with_groups(client, base_role, reach, names)
    await assert_role_within_creator(client, role_id)
    return role_id
