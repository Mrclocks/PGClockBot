"""Ticket internal notes: staff notes on a ticket that the customer never sees.

Revision ID: 0149_ticket_internal_notes
Revises: 0148_channel_post_forward

Adds ``ticket_messages.is_internal`` (NOT NULL, server default false), so every existing message
stays a normal message. Idempotent; the downgrade deletes the internal notes first (they must never
turn into messages the customer can read) and then drops the column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0149_ticket_internal_notes"
down_revision: Union[str, None] = "0148_channel_post_forward"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "ticket_messages"
COLUMN = "is_internal"


def _has_column() -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(TABLE, sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    if _has_column():
        op.execute(sa.text("DELETE FROM ticket_messages WHERE is_internal"))
        op.drop_column(TABLE, COLUMN)
