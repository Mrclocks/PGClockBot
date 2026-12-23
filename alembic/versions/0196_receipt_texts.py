"""The texts customers send as the receipt of a card transfer.

Revision ID: 0196_receipt_texts
Revises: 0195_deposit_panel_account

Adds ``payment_receipt_texts``. Idempotent; the downgrade drops only this table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0196_receipt_texts"
down_revision: Union[str, None] = "0195_deposit_panel_account"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "payment_receipt_texts"
INDEXES = (
    ("uq_payment_receipt_texts_payment_digest", ["payment_id", "digest"], True),
    ("ix_payment_receipt_texts_digest", ["digest"], False),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="CASCADE"), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("digest", sa.String(64), nullable=False),
            sa.Column("review_note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("forwarded_at", sa.DateTime(timezone=True), nullable=True),
        )
    existing = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}
    for name, columns, unique in INDEXES:
        if name not in existing:
            op.create_index(name, TABLE, columns, unique=unique)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
