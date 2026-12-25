"""A representative's package may carry the volume its period did not use into the next one.

Revision ID: 0203_carry_unused_volume
Revises: 0202_committed_volume
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0203_carry_unused_volume"
down_revision = "0202_committed_volume"
branch_labels = None
depends_on = None


def _columns() -> tuple[tuple[str, sa.Column], ...]:
    return (
        ("reseller_plans", sa.Column("carry_unused_volume", sa.Boolean(), server_default=sa.text("false"), nullable=False)),
        ("pg_admin_subscriptions", sa.Column("carried_gb", sa.Integer(), server_default=sa.text("0"), nullable=False)),
    )


def _has(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(table) and column in {one["name"] for one in inspector.get_columns(table)}


def upgrade() -> None:
    for table, column in _columns():
        if not _has(table, column.name):
            op.add_column(table, column)


def downgrade() -> None:
    for table, column in reversed(_columns()):
        if _has(table, column.name):
            op.drop_column(table, column.name)
