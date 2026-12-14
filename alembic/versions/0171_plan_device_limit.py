"""Plans give each service a PasarGuard device (HWID) limit.

Revision ID: 0171_plan_device_limit
Revises: 0170_service_gifts

Adds ``plans.hwid_policy`` (``panel`` / ``limit`` / ``unlimited``, default ``panel`` so every
existing plan keeps sending nothing) and ``plans.hwid_limit`` (set only for ``limit``), with a
check constraint that keeps the two consistent. Idempotent; the downgrade drops the constraint
and both columns and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0171_plan_device_limit"
down_revision: Union[str, None] = "0170_service_gifts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "plans"
CHECK_NAME = "ck_plans_hwid"
# Kept literal: a migration must not change when the model does.
CHECK_SQL = (
    "(hwid_policy = 'limit' AND hwid_limit IS NOT NULL AND hwid_limit BETWEEN 1 AND 100)"
    " OR (hwid_policy IN ('panel', 'unlimited') AND hwid_limit IS NULL)"
)


def _columns() -> tuple[sa.Column, ...]:
    """Fresh column objects each call: a column can belong to one table only."""
    return (
        sa.Column("hwid_policy", sa.String(16), nullable=False, server_default=sa.text("'panel'")),
        sa.Column("hwid_limit", sa.Integer(), nullable=True),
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
