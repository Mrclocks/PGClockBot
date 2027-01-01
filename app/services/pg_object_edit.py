"""Creating and editing nodes, hosts, templates and groups of the panel, for the web pages and the bot alike.

``client`` is always the acting account's own PasarGuard client. Every function checks the role's action and the
object's scope again before it writes; a refusal is a ``ValueError`` or ``PgQuotaError`` that is safe to show staff.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import pg_host_form
from app.services.pg_access import staff_pg_action
from app.services.pg_form_numbers import form_text
from app.services.pg_inbound_list import inbound_tags
from app.services.pg_node_form import (
    CERTIFICATE,
    FINGERPRINT,
    OPTIONAL_CERTIFICATE_MAJOR,
    node_create_payload,
    node_edit_payload,
)
from app.services.pg_object_scope import assert_owned_host, assert_owned_node, inbound_tag_allowed
from app.services.pg_quota import assert_can_mutate_owned_users, assert_template_within_limits
from app.services.pg_template_form import (
    GROUP_OUT_OF_SCOPE,
    checked_group_ids,
    template_create_payload,
    template_edit_payload,
    template_group_choices,
    template_values,
)
from app.services.pg_version import panel_is_at_least
from app.services.plans_catalog import groups_allowed_for_staff, template_allowed_for_staff

NOT_ALLOWED = "نقش پاسارگارد شما اجازهٔ این کار را ندارد"
NODE_OUT_OF_SCOPE = "نود خارج از دسترسی شماست"
HOST_OUT_OF_SCOPE = "هاست خارج از دسترسی شماست"
TEMPLATE_OUT_OF_SCOPE = "قالب خارج از دسترسی شماست"
BAD_INBOUND = "اینباند انتخاب‌شده نامعتبر است"
GROUP_NAME_MSG = "نام گروه را وارد کنید"
GROUP_INBOUND_MSG = "حداقل یک اینباند انتخاب کنید"


def require_pg_action(staff: dict, resource: str, action: str) -> None:
    if not staff_pg_action(staff, resource, action):
        raise ValueError(NOT_ALLOWED)


async def load_node(client: Any, staff: dict, node_id: int) -> dict[str, Any]:
    """The node as the edit form starts from it."""
    require_pg_action(staff, "nodes", "update")
    node = await assert_owned_node(client, staff, node_id)
    if node is None:
        raise ValueError(NODE_OUT_OF_SCOPE)
    return node


async def node_certificate_optional(client: Any) -> bool:
    return await panel_is_at_least(client, OPTIONAL_CERTIFICATE_MAJOR)


async def create_node(client: Any, staff: dict, form: Mapping[str, Any]) -> None:
    require_pg_action(staff, "nodes", "create")
    # A certificate without a fingerprint is right on every version, so the panel is not asked for its own.
    needs_version = not form_text(form, CERTIFICATE) or bool(form_text(form, FINGERPRINT))
    optional = needs_version and await node_certificate_optional(client)
    await client.create_node(node_create_payload(form, certificate_optional=optional))


async def edit_node(client: Any, staff: dict, node_id: int, form: Mapping[str, Any]) -> bool:
    """Save the changes; ``False`` when there were none."""
    payload = node_edit_payload(await load_node(client, staff, node_id), form)
    if payload:
        await client.modify_node(node_id, payload)
    return bool(payload)


async def load_host(client: Any, staff: dict, host_id: int) -> dict[str, Any]:
    require_pg_action(staff, "hosts", "update")
    host = await assert_owned_host(client, staff, host_id)
    if host is None:
        raise ValueError(HOST_OUT_OF_SCOPE)
    return host


async def _check_inbound(client: Any, tag: str) -> None:
    """The form submits a tag as text; only one of this account's inbounds is taken."""
    if not inbound_tag_allowed(tag, set(await inbound_tags(client))):
        raise ValueError(BAD_INBOUND)


async def create_host(session: AsyncSession, client: Any, staff: dict, form: Mapping[str, Any]) -> None:
    require_pg_action(staff, "hosts", "create")
    await assert_can_mutate_owned_users(staff, session=session)
    payload = pg_host_form.host_create_payload(form)
    await _check_inbound(client, payload["inbound_tag"])
    await client.create_host(payload)


async def edit_host(session: AsyncSession, client: Any, staff: dict, host_id: int, form: Mapping[str, Any]) -> None:
    host = await load_host(client, staff, host_id)
    await assert_can_mutate_owned_users(staff, session=session)
    pg_host_form.assert_may_drop_invalid(form, host)
    changes = pg_host_form.host_changes(form, host)
    await _check_inbound(client, changes["inbound_tag"])
    await client.modify_host(host_id, pg_host_form.host_edit_payload(host, changes))


async def load_template(client: Any, staff: dict, template_id: int) -> dict[str, Any]:
    require_pg_action(staff, "templates", "update")
    if not template_allowed_for_staff(staff, template_id):
        raise ValueError(TEMPLATE_OUT_OF_SCOPE)
    return await client.get_user_template(template_id)


async def create_template(session: AsyncSession, client: Any, staff: dict, form: Mapping[str, Any]) -> None:
    require_pg_action(staff, "templates", "create")
    await assert_can_mutate_owned_users(staff, session=session)
    payload = template_create_payload(form)
    checked_group_ids(payload, {int(group["id"]) for group in await template_group_choices(client, staff)})
    await assert_template_within_limits(staff, payload, session=session, client=client)
    await client.create_user_template(payload)


async def edit_template(
    session: AsyncSession, client: Any, staff: dict, template_id: int, form: Mapping[str, Any]
) -> bool:
    """Save the changes; ``False`` when there were none."""
    template = await load_template(client, staff, template_id)
    await assert_can_mutate_owned_users(staff, session=session)
    offered = {int(group["id"]) for group in await template_group_choices(client, staff)}
    payload = template_edit_payload(template, form, offered)
    if not payload:
        return False
    checked_group_ids(payload, offered, template_values(template).group_ids)
    await assert_template_within_limits(staff, payload, session=session, client=client)
    await client.modify_user_template(template_id, payload)
    return True


def _require_group(staff: dict, group_id: int) -> None:
    require_pg_action(staff, "groups", "update")
    if not groups_allowed_for_staff(staff, [group_id]):
        raise ValueError(GROUP_OUT_OF_SCOPE)


async def load_group(client: Any, staff: dict, group_id: int) -> dict[str, Any]:
    _require_group(staff, group_id)
    return await client.get_group(group_id)


async def save_group(
    session: AsyncSession, client: Any, staff: dict, group_id: int | None, *,
    name: str, tags: Sequence[str], is_disabled: bool = False,
) -> None:
    """Create a group, or replace the name, inbounds and state of an existing one."""
    if group_id is None:
        require_pg_action(staff, "groups", "create")
    else:
        _require_group(staff, group_id)
    await assert_can_mutate_owned_users(staff, session=session)
    if not name.strip():
        raise ValueError(GROUP_NAME_MSG)
    if not tags and group_id is None:
        raise ValueError(GROUP_INBOUND_MSG)
    known = set(await inbound_tags(client))
    # A posted tag that is not one of this account's inbounds is never sent on.
    kept = [tag for tag in tags if tag in known]
    if tags and not kept:
        raise ValueError(BAD_INBOUND)
    payload: dict[str, Any] = {"name": name.strip(), "inbound_tags": kept}
    if group_id is None:
        await client.create_group(payload)
    else:
        await client.modify_group(group_id, {**payload, "is_disabled": is_disabled})
