"""Marks for a shop whose cut or return the panel has not confirmed yet.

Revision ID: 0192_shop_access_pending
Revises: 0191_representative_shares

``pg_admin_subscriptions.access_pending`` covers the end of a subscription and
``reseller_profiles.billing_access_pending`` a PAYG suspension. Both start off, so nothing that ended
before this release is touched. Idempotent; the downgrade drops only these columns and their indexes.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0192_shop_access_pending"
down_revision: Union[str, None] = "0191_representative_shares"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MARKS = (
    ("pg_admin_subscriptions", "access_pending", "ix_pg_admin_subscriptions_access_pending"),
    ("reseller_profiles", "billing_access_pending", "ix_reseller_profiles_access_pending"),
)


def _has_column(table: str, name: str) -> bool:
    return name in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _has_index(table: str, name: str) -> bool:
    return name in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    for table, column, index in MARKS:
        if not _has_column(table, column):
            op.add_column(table, sa.Column(column, sa.Boolean(), nullable=False, server_default=sa.text("false")))
        if not _has_index(table, index):
            op.create_index(index, table, ["id"], postgresql_where=sa.text(column))


def downgrade() -> None:
    for table, column, index in reversed(MARKS):
        if _has_index(table, index):
            op.drop_index(index, table_name=table)
        if _has_column(table, column):
            op.drop_column(table, column)
