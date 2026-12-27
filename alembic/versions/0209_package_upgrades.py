"""What a representative's period cost, and whether moving up to a package pays the entry difference.

Revision ID: 0209_package_upgrades
Revises: 0208_shop_payg_prices
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0209_package_upgrades"
down_revision = "0208_shop_payg_prices"
branch_labels = None
depends_on = None

SUBSCRIPTIONS = "pg_admin_subscriptions"
PLANS = "reseller_plans"
PERIOD_COLUMNS = ("period_price", "period_paid")
ENTRY = "charge_entry_on_upgrade"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    existing = _columns(SUBSCRIPTIONS)
    for name in PERIOD_COLUMNS:
        if name not in existing:
            op.add_column(SUBSCRIPTIONS, sa.Column(name, sa.Integer(), nullable=True))
    if ENTRY not in _columns(PLANS):
        op.add_column(PLANS, sa.Column(ENTRY, sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    if ENTRY in _columns(PLANS):
        op.drop_column(PLANS, ENTRY)
    existing = _columns(SUBSCRIPTIONS)
    for name in PERIOD_COLUMNS:
        if name in existing:
            op.drop_column(SUBSCRIPTIONS, name)
