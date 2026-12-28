"""The packages for sub-representatives in the Mini App: the list, what the form offers, saving, on/off and removal.

Every rule and the scope check live in ``child_packages``; here is only who calls and the answer for the screen.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPackage
from app.services import child_packages as packages
from app.services.child_sales import sales_state
from app.services.miniapp_children import group_items, or_note, permission_items, representative_staff
from app.services.miniapp_customers import NotInShop
from app.services.miniapp_staff import MiniStaff
from app.services.plan_categories import AUDIENCE_CHILDREN, list_categories
from app.services.representative_shares import ShareError


def _item(package: ChildPackage, category_names: dict[int, str], holders: dict[int, int]) -> dict[str, Any]:
    return {
        "id": package.id, "name": package.name, "description": package.description or "", "gigabytes": int(package.gb),
        "users": int(package.users), "days": int(package.duration_days), "price": int(package.price), "on": bool(package.is_active),
        "category_id": package.category_id or 0, "category": category_names.get(package.category_id or 0, ""),
        "holders": holders.get(int(package.id), 0), "sort": int(package.sort_order or 0),
    }


async def _own(session: AsyncSession, staff: dict[str, Any], package_id: int) -> ChildPackage:
    try:
        return await packages.own_package(session, staff, package_id)
    except ShareError as exc:
        raise NotInShop(str(exc)) from None


async def packages_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    listing = await packages.package_list(session, staff)
    names = {int(c.id): c.name for c in await list_categories(session, staff, audience=AUDIENCE_CHILDREN)}
    # In the order the bot shows them: the categories first, then what has none.
    order = {category_id: position for position, category_id in enumerate(names)}
    items = sorted(listing.packages, key=lambda package: order.get(package.category_id or 0, len(order)))
    sales = await sales_state(session, staff, reads_panel=False)
    return {
        "items": [_item(package, names, listing.holders) for package in items],
        "note": f"{sales.gap}." if sales.gap else "", "can_turn_on": sales.can_turn_on,
    }


async def package_form(session: AsyncSession, who: MiniStaff, package_id: int | None = None) -> dict[str, Any]:
    """What can be chosen for a new package, or for this one with what it has now."""
    staff, notes = await representative_staff(session, who), []
    package = await _own(session, staff, package_id) if package_id is not None else None
    listed = await list_categories(session, staff, audience=AUDIENCE_CHILDREN)
    chosen_id = package.category_id if package is not None else None
    item = _item(package, {}, {}) if package is not None else None
    categories = [{"id": int(c.id), "label": c.name} for c in listed if c.is_active or c.id == chosen_id]
    choices = await or_note(packages.choices_for(session, staff, package), notes)
    return {
        "item": item, "categories": categories, "note": notes[0] if notes else "",
        "groups": group_items(choices.groups) if choices else [],
        "permissions": permission_items(choices.permissions) if choices else [],
    }


async def save_package(
    session: AsyncSession, who: MiniStaff, values: packages.PackageValues, *, package_id: int | None = None
) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    if package_id is not None:
        await _own(session, staff, package_id)
    await packages.save_package(session, staff, values, package_id=package_id)
    return {"changed": True}


async def switch_package(session: AsyncSession, who: MiniStaff, package_id: int, *, on: bool) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    await _own(session, staff, package_id)
    await packages.switch_package(session, staff, package_id, on=on)
    return {"changed": True}


async def delete_package(session: AsyncSession, who: MiniStaff, package_id: int) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    await _own(session, staff, package_id)
    await packages.delete_package(session, staff, package_id)
    return {"changed": True}
