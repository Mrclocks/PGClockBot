"""Stored button colours that still equal an earlier default take the current default.

Revision ID: 0172_button_color_defaults
Revises: 0171_plan_device_limit

When the admin panel and the shop panel were regrouped, many button colours got a new default.
Until now an untouched old colour was swapped for the new one each time settings were read, but a
colour has only four values: an owner or shop who picked the old default on purpose (blue for
«افزودن نماینده», green for «کاربران», …) saw it turn back to the new default and could never keep
it. This moves the untouched old colours to the new defaults once, in the database, for the
platform and for every shop, so the settings read no longer rewrites colours.

Idempotent: each key moves from its old default to a different new default, and a second run finds
nothing still on the old value. The downgrade keeps every row as it is: after the upgrade an old
value and a value picked again later cannot be told apart.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0172_button_color_defaults"
down_revision: Union[str, None] = "0171_plan_device_limit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

WHITE = ""
BLUE = "primary"
GREEN = "success"

# Kept literal: a migration must not change when the catalog does. (old default, current default)
_GREEN_TO_WHITE = (
    "adm_hub_marketing", "adm_dash", "adm_reports", "adm_orders", "adm_payments", "adm_tickets",
    "adm_outage_reports", "adm_plans", "adm_users", "adm_resellers", "adm_loyalty", "adm_pg", "pg_stats",
    "adm_loy_overview",
    "res_dash", "res_users", "res_billing", "res_reports", "res_stats", "res_orders", "res_payments",
    "res_tickets", "res_loyalty", "res_grp_customers",
)
_BLUE_TO_WHITE = (
    "adm_command_center", "adm_plans_aud_users", "adm_plans_aud_resellers", "adm_plans_view",
    "adm_plans_addons", "adm_res_add", "pg_create", "pg_group", "pg_template",
    "res_plans", "res_plan_addons", "res_buy_gb", "res_buy_users", "res_addon_packs", "res_cashback",
    "res_child_pricing", "res_command_center", "res_gift_codes", "res_campaigns", "res_discounts",
    "res_funnel", "res_grp_account",
)
_WHITE_TO_BLUE = ("adm_users_search", "adm_st_find", "adm_res_search")

COLOR_MOVES: dict[str, tuple[str, str]] = {
    **{f"btn_style_{button_id}": (GREEN, WHITE) for button_id in _GREEN_TO_WHITE},
    **{f"btn_style_{button_id}": (BLUE, WHITE) for button_id in _BLUE_TO_WHITE},
    **{f"btn_style_{button_id}": (WHITE, BLUE) for button_id in _WHITE_TO_BLUE},
}
TABLES = ("settings", "reseller_settings")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for name in TABLES:
        if not inspector.has_table(name):
            continue
        table = sa.table(name, sa.column("key"), sa.column("value"))
        for key, (old, new) in COLOR_MOVES.items():
            bind.execute(
                sa.update(table).where(table.c.key == key, table.c.value == old).values(value=new)
            )


def downgrade() -> None:
    """Rows stay as they are; see the module docstring."""
