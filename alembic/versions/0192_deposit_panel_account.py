"""The panel account a hand sale's deposit paid for.

Revision ID: 0192_deposit_panel_account
Revises: 0191_deposit_records

Adds four nullable columns to ``deposit_records``: the account's name and id, the expiry a renewal aims at and the
plan's name. Idempotent; the downgrade drops the columns and keeps the rows.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0192_deposit_panel_account"
down_revision: Union[str, None] = "0191_deposit_records"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "deposit_records"


def _columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("panel_username", sa.String(128), nullable=True),
        sa.Column("panel_user_id", sa.Integer(), nullable=True),
        sa.Column("renews_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("plan_name", sa.String(128), nullable=True),
    )


def _existing() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    existing = _existing()
    for column in _columns():
        if column.name not in existing:
            op.add_column(TABLE, column)


def downgrade() -> None:
    existing = _existing()
    for column in _columns():
        if column.name in existing:
            op.drop_column(TABLE, column.name)
