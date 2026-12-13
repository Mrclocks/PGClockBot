"""Gifts that are a whole new service of a chosen plan.

Revision ID: 0170_service_gifts
Revises: 0169_cashback_gifts

Adds to ``reward_grants`` the plan a service gift delivers (``plan_id``, with its name kept as
``plan_name`` so a later rename never changes the gift) and the zero-amount order that delivers
it (``order_id``, at most one grant per order). Idempotent; the downgrade drops the index and the
three columns and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0170_service_gifts"
down_revision: Union[str, None] = "0169_cashback_gifts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "reward_grants"
ORDER_INDEX = "uq_reward_grants_order"


def _columns() -> tuple[sa.Column, ...]:
    """Fresh column objects each call: a column can belong to one table only."""
    return (
        sa.Column("plan_id", sa.Integer(), nullable=True),
        sa.Column("plan_name", sa.String(128), nullable=True),
        sa.Column("order_id", sa.Integer(), nullable=True),
    )


def _inspector() -> sa.Inspector:
    return sa.inspect(op.get_bind())


def _has_column(column: str) -> bool:
    inspector = _inspector()
    return inspector.has_table(TABLE) and column in {c["name"] for c in inspector.get_columns(TABLE)}


def _has_index() -> bool:
    inspector = _inspector()
    return inspector.has_table(TABLE) and ORDER_INDEX in {i["name"] for i in inspector.get_indexes(TABLE)}


def upgrade() -> None:
    for column in _columns():
        if not _has_column(column.name):
            op.add_column(TABLE, column)
    if not _has_index():
        op.create_index(ORDER_INDEX, TABLE, ["order_id"], unique=True, postgresql_where=sa.text("order_id IS NOT NULL"))


def downgrade() -> None:
    if _has_index():
        op.drop_index(ORDER_INDEX, table_name=TABLE)
    for column in reversed(_columns()):
        if _has_column(column.name):
            op.drop_column(TABLE, column.name)
