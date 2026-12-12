"""Keep the rich form of a payment review card.

Revision ID: 0159_payment_review_rich
Revises: 0158_payment_crypto_wallet

``payment_review_messages.rich`` holds the card's rich message as JSON, so the decision edits every
admin's copy as a rich message. Nullable: existing rows are HTML cards and keep working as before.
Idempotent; the downgrade drops the column and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0159_payment_review_rich"
down_revision: Union[str, None] = "0158_payment_crypto_wallet"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "payment_review_messages"
COLUMN = "rich"


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        return False
    return any(column["name"] == COLUMN for column in inspector.get_columns(TABLE))


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE) and not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column(TABLE, COLUMN)
