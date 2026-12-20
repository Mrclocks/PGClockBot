"""Spins won on the lucky wheel get their own counter.

Revision ID: 0179_wheel_bonus_spins
Revises: 0178_owner_telegram_links

Adds ``lucky_wheel_user_state.bonus_spins_balance`` (NOT NULL, default 0). A won spin used to be
added to the daily free spins, so a full daily cap or the wait between spins blocked it and a new
day could absorb it. Existing rows start at 0: earlier wins cannot be told apart from daily free
spins and stay where they are. Idempotent; the downgrade drops the column and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0179_wheel_bonus_spins"
down_revision: Union[str, None] = "0178_owner_telegram_links"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "lucky_wheel_user_state"
COLUMN = "bonus_spins_balance"


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(TABLE) and COLUMN in {c["name"] for c in inspector.get_columns(TABLE)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.Integer(), nullable=False, server_default=sa.text("0")))


def downgrade() -> None:
    if _has_column():
        op.drop_column(TABLE, COLUMN)
