"""Bulk changes of time, volume and groups for panel users, run step by step in the background.

Revision ID: 0183_pg_bulk_jobs
Revises: 0182_plan_first_connect_start

Adds ``pg_bulk_jobs`` (the change, its filters and its progress; a partial unique index allows one open job) and
``pg_bulk_steps`` (the users of one panel call and their values before it). Existing tables are not touched.
Idempotent; the downgrade drops only these two tables.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0183_pg_bulk_jobs"
down_revision: Union[str, None] = "0182_plan_first_connect_start"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JOBS = "pg_bulk_jobs"
STEPS = "pg_bulk_steps"
OPEN_INDEX = "uq_pg_bulk_jobs_open"
STEP_INDEX = "ix_pg_bulk_steps_job_state"


def _count(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), nullable=False, server_default="0")


def _create_jobs() -> None:
    op.create_table(
        JOBS,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _count("shop_key"),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("amount", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("group_ids", sa.Text(), nullable=False, server_default=""),
        sa.Column("filter_admin", sa.String(128), nullable=True),
        sa.Column("filter_status", sa.String(16), nullable=True),
        sa.Column("filter_group", sa.Integer(), nullable=True),
        sa.Column("summary", sa.String(512), nullable=False, server_default=""),
        _count("total"),
        _count("changed"),
        _count("skipped"),
        _count("uncertain"),
        sa.Column("waiting", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("stop_reason", sa.String(255), nullable=True),
        sa.Column("reason", sa.String(255), nullable=True),
        sa.Column("actor", sa.String(128), nullable=True),
        sa.Column("lease_token", sa.String(32), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )


def _create_steps() -> None:
    op.create_table(
        STEPS,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey(f"{JOBS}.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_ids", sa.Text(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("before", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    present = set(sa.inspect(op.get_bind()).get_table_names())
    if JOBS not in present:
        _create_jobs()
    if STEPS not in present:
        _create_steps()
    if OPEN_INDEX not in _indexes(JOBS):
        op.create_index(OPEN_INDEX, JOBS, ["shop_key"], unique=True,
                        postgresql_where=sa.text("status IN ('listing', 'running')"))
    if STEP_INDEX not in _indexes(STEPS):
        op.create_index(STEP_INDEX, STEPS, ["job_id", "state", "id"])


def downgrade() -> None:
    present = set(sa.inspect(op.get_bind()).get_table_names())
    for table in (STEPS, JOBS):
        if table in present:
            op.drop_table(table)
