"""Shops whose volume count keeps failing are tried less and less often, so they do not hold up the others.

Revision ID: 0204_volume_count_retries
Revises: 0203_carry_unused_volume
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0204_volume_count_retries"
down_revision = "0203_carry_unused_volume"
branch_labels = None
depends_on = None

TABLE = "reseller_profiles"


def _columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("volume_count_failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("volume_count_failed_at", sa.DateTime(timezone=True), nullable=True),
    )


def _existing() -> set[str] | None:
    inspector = sa.inspect(op.get_bind())
    return {one["name"] for one in inspector.get_columns(TABLE)} if inspector.has_table(TABLE) else None


def upgrade() -> None:
    existing = _existing()
    for column in _columns() if existing is not None else ():
        if column.name not in existing:
            op.add_column(TABLE, column)


def downgrade() -> None:
    existing = _existing() or set()
    for column in reversed(_columns()):
        if column.name in existing:
            op.drop_column(TABLE, column.name)
