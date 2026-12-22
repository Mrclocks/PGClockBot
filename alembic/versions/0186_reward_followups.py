"""Rewards still to be granted or taken back after a sale, a payment void or a service cancellation.

Revision ID: 0186_reward_followups
Revises: 0185_pg_bulk_jobs

Adds ``reward_followups``: one row per event whose reward steps have not all finished. Existing tables are not
touched. Idempotent; the downgrade drops only this table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0186_reward_followups"
down_revision: Union[str, None] = "0185_pg_bulk_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "reward_followups"
DUE_INDEX = "ix_reward_followups_next_at"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("target_id", sa.Integer(), nullable=False),
            sa.Column("refunded", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("kind", "target_id", name="uq_reward_followups_target"),
        )
    if DUE_INDEX not in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}:
        op.create_index(DUE_INDEX, TABLE, ["next_at"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
