"""Ticket canned replies: each support desk's ready-made answers.

Revision ID: 0150_ticket_canned_replies
Revises: 0149_ticket_internal_notes

Adds ``ticket_canned_replies`` (shop_id NULL = platform). Idempotent; the downgrade drops the table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0150_ticket_canned_replies"
down_revision: Union[str, None] = "0149_ticket_internal_notes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "ticket_canned_replies"
INDEX = "ix_ticket_canned_replies_shop"


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_id", sa.Integer(), nullable=True),
            sa.Column("title", sa.String(40), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    if INDEX not in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ["shop_id", "id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
