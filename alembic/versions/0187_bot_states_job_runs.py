"""Conversation steps of bot users and the last run of slow jobs survive a restart.

Revision ID: 0187_bot_states_job_runs
Revises: 0186_reward_followups

Adds ``bot_states`` and ``job_last_runs``. Existing tables are not touched. Idempotent; the downgrade
drops only these two tables (people start their current step again, slow jobs wait one interval).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0187_bot_states_job_runs"
down_revision: Union[str, None] = "0186_reward_followups"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATES = "bot_states"
STATES_INDEX = "ix_bot_states_updated_at"
RUNS = "job_last_runs"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(STATES):
        op.create_table(
            STATES,
            sa.Column("key", sa.String(200), primary_key=True),
            sa.Column("payload", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    if STATES_INDEX not in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(STATES)}:
        op.create_index(STATES_INDEX, STATES, ["updated_at"])
    if not inspector.has_table(RUNS):
        op.create_table(
            RUNS,
            sa.Column("job_id", sa.String(64), primary_key=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in (RUNS, STATES):
        if inspector.has_table(table):
            op.drop_table(table)
