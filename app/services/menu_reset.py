"""«↺ پیش‌فرض این منو» in the menu editor: put one menu's look back to what the bot ships with.

One commit puts back the texts and colors of the menu's buttons, its title and caption, and its
own rows (which also hold its order when the order is not kept elsewhere). The main menu's order
and which buttons it shows live in ``menu_order``, shared by the customer and the admin menu, so
it stays as it is. Everything is written in the actor's own settings only, and only the parts
the actor may edit are touched.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.button_styles import CATALOG_BY_ID, allowed_style_setting_keys, normalize_style
from app.services.button_styles import setting_key as style_setting_key
from app.services.menu_rows import setting_key as rows_setting_key
from app.services.screen_editor import EditorActor, can_edit_label
from app.services.screen_titles import caption_setting_key, has_caption, has_title, title_setting_key
from app.services.users import DEFAULT_SETTINGS, set_settings_bulk

TEXT_NOT_YOURS = "این منو برای شما قابل ویرایش نیست."


@dataclass(frozen=True, slots=True)
class MenuLook:
    """What one menu shows: the settings behind its buttons and whether it has its own rows."""

    screen_id: str
    audience: str
    label_keys: Sequence[str]
    style_ids: Sequence[str]
    has_rows: bool


def menu_reset_values(actor: EditorActor, look: MenuLook) -> dict[str, str]:
    """Every setting the reset writes, with its shipped value."""
    if look.audience not in actor.audiences:
        raise ValueError(TEXT_NOT_YOURS)
    values = {key: DEFAULT_SETTINGS[key] for key in look.label_keys if can_edit_label(actor, key)}
    allowed_styles = allowed_style_setting_keys(for_reseller=actor.for_reseller)
    for style_id in look.style_ids:
        key = style_setting_key(style_id)
        if style_id in CATALOG_BY_ID and key in allowed_styles:
            values[key] = normalize_style(CATALOG_BY_ID[style_id]["default"])
    if has_title(look.screen_id):
        key = title_setting_key(look.screen_id)
        values[key] = DEFAULT_SETTINGS.get(key, "")
    if has_caption(look.screen_id):
        key = caption_setting_key(look.screen_id)
        values[key] = DEFAULT_SETTINGS.get(key, "")
    if look.has_rows:
        values[rows_setting_key(look.screen_id)] = ""
    return values


async def reset_menu_look(session: AsyncSession, actor: EditorActor, look: MenuLook) -> int:
    """Write the shipped look of the menu in one commit; returns how many settings were written."""
    values = menu_reset_values(actor, look)
    await set_settings_bulk(session, values, reseller_id=actor.settings_scope)
    return len(values)
