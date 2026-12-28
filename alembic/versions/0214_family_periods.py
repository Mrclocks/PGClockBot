"""Remember a new period's refill until the panel confirms it, and volume prepaid while paying per use.

Revision ID: 0214_family_periods
Revises: 0213_usage_cap
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0214_family_periods"
down_revision = "0213_usage_cap"
branch_labels = None
depends_on = None

TABLE, INDEX = "pg_admin_subscriptions", "ix_pg_admin_subscriptions_refill_pending"


def _columns() -> list[sa.Column]:
    return [
        sa.Column("refill_pending", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("refill_from_bytes", sa.BigInteger(), nullable=True),
        sa.Column("prepaid_gb", sa.Integer(), nullable=False, server_default=sa.text("0")),
    ]


def _existing() -> set[str]:
    return {one["name"] for one in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _has_index() -> bool:
    return INDEX in {one["name"] for one in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    existing = _existing()
    for column in _columns():
        if column.name not in existing:
            op.add_column(TABLE, column)
    if not _has_index():
        op.create_index(INDEX, TABLE, ["id"], postgresql_where=sa.text("refill_pending"))


def downgrade() -> None:
    if _has_index():
        op.drop_index(INDEX, table_name=TABLE)
    existing = _existing()
    for column in reversed(_columns()):
        if column.name in existing:
            op.drop_column(TABLE, column.name)
