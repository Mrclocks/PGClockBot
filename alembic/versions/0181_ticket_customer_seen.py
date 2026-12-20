"""Remember which ticket answers the customer has read, so the support badge clears once they open the thread.

Revision ID: 0181_ticket_customer_seen
Revises: 0180_channel_post_tools

Adds the nullable ``tickets.customer_seen_message_id``: the newest visible message the customer has opened
the thread on. Existing rows stay NULL, so a ticket answered before this release still counts as unread
until its customer opens it, exactly as before. Idempotent; the downgrade drops only this column.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0181_ticket_customer_seen"
down_revision: Union[str, None] = "0180_channel_post_tools"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "tickets"
COLUMN = "customer_seen_message_id"


def _has_column(bind: sa.Connection) -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE) and not _has_column(bind):
        op.add_column(TABLE, sa.Column(COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE) and _has_column(bind):
        op.drop_column(TABLE, COLUMN)
