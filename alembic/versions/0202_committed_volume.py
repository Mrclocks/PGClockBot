"""The count of what a shop committed of its volume limit, and holds that wait for the next count.

Revision ID: 0202_committed_volume
Revises: 0201_home_shortcuts
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0202_committed_volume"
down_revision = "0201_home_shortcuts"
branch_labels = None
depends_on = None

COLUMNS = (
    ("reseller_profiles", "committed_volume_bytes", sa.BigInteger()),
    ("reseller_profiles", "committed_counted_at", sa.DateTime(timezone=True)),
    ("volume_holds", "granted_at", sa.DateTime(timezone=True)),
)


def _has(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(table) and column in {one["name"] for one in inspector.get_columns(table)}


def upgrade() -> None:
    for table, column, kind in COLUMNS:
        if not _has(table, column):
            op.add_column(table, sa.Column(column, kind, nullable=True))


def downgrade() -> None:
    for table, column, _kind in reversed(COLUMNS):
        if _has(table, column):
            op.drop_column(table, column)
