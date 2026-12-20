"""Panel admins this platform created, so a non-owner panel account lists only its own.

Revision ID: 0176_pg_admin_creations
Revises: 0175_service_holds

Adds ``pg_admin_creations``: one row per PasarGuard admin created from the «ادمین‌ها» page,
unique by lower-cased username. PasarGuard records no creator, so a bot connected with a
non-owner panel account shows only admins this platform created or manages. Idempotent; the
downgrade drops the table (such a bot then lists only the admins linked to shops, staff and
representatives).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0176_pg_admin_creations"
down_revision: Union[str, None] = "0175_service_holds"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "pg_admin_creations"
UNIQUE_INDEX = "uq_pg_admin_creations_username"


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("pg_username", sa.String(128), nullable=False),
            sa.Column("created_by", sa.String(128), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}
    if UNIQUE_INDEX not in existing:
        op.create_index(UNIQUE_INDEX, TABLE, [sa.text("lower(pg_username)")], unique=True)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
