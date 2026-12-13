"""Cashback rules that give gift volume or days instead of money.

Revision ID: 0169_cashback_gifts
Revises: 0168_reward_grants

Adds ``cashback_rules.gift_amount`` (GB or days for the ``volume`` and ``duration`` modes) and
``reward_grants.source_rule_id`` (the rule a gift came from, for its monthly cap). Idempotent; the
downgrade drops both columns and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0169_cashback_gifts"
down_revision: Union[str, None] = "0168_reward_grants"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

def _columns() -> tuple[tuple[str, sa.Column], ...]:
    """Fresh column objects each call: a column can belong to one table only."""
    return (
        ("cashback_rules", sa.Column("gift_amount", sa.Integer(), nullable=False, server_default="0")),
        ("reward_grants", sa.Column("source_rule_id", sa.Integer(), nullable=True)),
    )


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(table) and column in {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    for table, column in _columns():
        if not _has_column(table, column.name):
            op.add_column(table, column)


def downgrade() -> None:
    for table, column in reversed(_columns()):
        if _has_column(table, column.name):
            op.drop_column(table, column.name)
