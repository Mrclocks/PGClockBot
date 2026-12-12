"""Notices the notification bot sent without buttons, to reopen in the main bot.

Revision ID: 0167_notify_bot_handoffs
Revises: 0166_first_connect_watch

Adds ``notify_bot_handoffs``: one row per routed notice that had action buttons. The notification
bot shows a link to the main bot carrying the row's random token; opening it there sends the notice
again with its buttons, to one of its recipients only, until the row expires. Idempotent; the
downgrade drops the table (the links simply stop working).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0167_notify_bot_handoffs"
down_revision: Union[str, None] = "0166_first_connect_watch"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "notify_bot_handoffs"
INDEX = "ix_notify_bot_handoffs_expires_at"


def _has_table() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _has_table():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("token", sa.String(32), nullable=False, unique=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("markup", sa.Text(), nullable=False),
        sa.Column("recipients", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(INDEX, TABLE, ["expires_at"])


def downgrade() -> None:
    if _has_table():
        op.drop_index(INDEX, table_name=TABLE)
        op.drop_table(TABLE)
