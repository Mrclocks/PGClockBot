"""Count the trials a customer took in a shop and when the last one was taken.

Revision ID: 0222_trial_quota
Revises: 0221_long_category_text

A claim that exists counts as one trial, taken when the claim was made. Idempotent. The
downgrade keeps every row that stands for a used trial.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0222_trial_quota"
down_revision: Union[str, None] = "0221_long_category_text"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "trial_claims"


def _column_names() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    existing = _column_names()
    if "used_count" not in existing:
        op.add_column(TABLE, sa.Column("used_count", sa.Integer(), nullable=False, server_default="1"))
    if "last_claimed_at" not in existing:
        op.add_column(TABLE, sa.Column("last_claimed_at", sa.DateTime(timezone=True), nullable=True))
        # Only with the new column: later an empty value means that nothing is left to wait for.
        op.execute(sa.text("UPDATE trial_claims SET last_claimed_at = created_at"))
        op.alter_column(TABLE, "last_claimed_at", server_default=sa.func.now())


def downgrade() -> None:
    existing = _column_names()
    if "used_count" in existing:
        # The previous version reads any row as a used trial.
        op.execute(sa.text("DELETE FROM trial_claims WHERE used_count = 0"))
    for name in ("last_claimed_at", "used_count"):
        if name in existing:
            op.drop_column(TABLE, name)
