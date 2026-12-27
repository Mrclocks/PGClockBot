"""Let a usage-billed representative cap its own usage, and note why a shop is suspended.

Revision ID: 0213_usage_cap
Revises: 0212_balance_runway
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0213_usage_cap"
down_revision = "0212_balance_runway"
branch_labels = None
depends_on = None

PROFILES = "reseller_profiles"


def _columns() -> list[sa.Column]:
    return [
        sa.Column("billing_suspend_reason", sa.String(16), nullable=True),
        sa.Column("usage_cap_gb", sa.Integer(), nullable=True),
        sa.Column("usage_cap_used_bytes", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("usage_cap_counter_bytes", sa.BigInteger(), nullable=True),
        sa.Column("usage_cap_warned", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    ]


def _present() -> set[str]:
    return {one["name"] for one in sa.inspect(op.get_bind()).get_columns(PROFILES)}


def upgrade() -> None:
    present = _present()
    for column in _columns():
        if column.name not in present:
            op.add_column(PROFILES, column)


def downgrade() -> None:
    present = _present()
    for column in reversed(_columns()):
        if column.name in present:
            op.drop_column(PROFILES, column.name)
