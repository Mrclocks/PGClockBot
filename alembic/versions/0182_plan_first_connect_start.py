"""Plans can start their service at the first connection.

Revision ID: 0182_plan_first_connect_start
Revises: 0181_ticket_customer_seen

Adds ``plans.start_on_first_connect`` (default false, so every existing plan keeps starting at
purchase) and ``plans.first_connect_wait_days`` (the longest wait for that connection, NULL for
no cap), with a check constraint holding the wait between 1 and 365 days. Idempotent; the
downgrade drops the constraint and both columns and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0182_plan_first_connect_start"
down_revision: Union[str, None] = "0181_ticket_customer_seen"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "plans"
CHECK_NAME = "ck_plans_first_connect_wait"
# Kept literal: a migration must not change when the model does.
CHECK_SQL = "first_connect_wait_days IS NULL OR first_connect_wait_days BETWEEN 1 AND 365"


def _columns() -> tuple[sa.Column, ...]:
    """Fresh column objects each call: a column can belong to one table only."""
    return (
        sa.Column("start_on_first_connect", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("first_connect_wait_days", sa.Integer(), nullable=True),
    )


def _inspector() -> sa.Inspector:
    return sa.inspect(op.get_bind())


def _has_column(column: str) -> bool:
    inspector = _inspector()
    return inspector.has_table(TABLE) and column in {c["name"] for c in inspector.get_columns(TABLE)}


def _has_check() -> bool:
    inspector = _inspector()
    return inspector.has_table(TABLE) and CHECK_NAME in {
        c["name"] for c in inspector.get_check_constraints(TABLE)
    }


def upgrade() -> None:
    for column in _columns():
        if not _has_column(column.name):
            op.add_column(TABLE, column)
    if not _has_check():
        op.create_check_constraint(CHECK_NAME, TABLE, sa.text(CHECK_SQL))


def downgrade() -> None:
    if _has_check():
        op.drop_constraint(CHECK_NAME, TABLE, type_="check")
    for column in reversed(_columns()):
        if _has_column(column.name):
            op.drop_column(TABLE, column.name)
