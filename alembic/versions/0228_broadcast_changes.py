"""Delivered group messages and changing them in their chats.

Revision ID: 0228_broadcast_changes
Revises: 0227_message_text_presets

``broadcast_messages`` keeps the chat and message id of each delivery for the 48 hours Telegram lets a bot delete
it; ``broadcast_changes`` is one edit or removal with its progress, at most one open per message. Messages sent
before this have no stored id and stay as they are. Idempotent: each table and index is only made when missing. The
downgrade drops both tables; sent messages stay in the chats.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0228_broadcast_changes"
down_revision: Union[str, None] = "0227_message_text_presets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MESSAGES, CHANGES = "broadcast_messages", "broadcast_changes"


def _reference(name: str, table: str, **options: bool) -> sa.Column:
    return sa.Column(name, sa.Integer(), sa.ForeignKey(f"{table}.id", ondelete="CASCADE"), **options)


def _time(name: str, **options: object) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **options)


def _count(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), server_default=sa.text("0"), nullable=False)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(MESSAGES):
        op.create_table(
            MESSAGES,
            _reference("broadcast_id", "broadcast_logs", primary_key=True),
            _reference("user_id", "bot_users", primary_key=True),
            sa.Column("chat_id", sa.BigInteger(), nullable=False),
            sa.Column("message_id", sa.BigInteger(), nullable=False),
            _time("sent_at", server_default=sa.func.now(), nullable=False),
        )
    if not inspector.has_table(CHANGES):
        op.create_table(
            CHANGES,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            _reference("broadcast_id", "broadcast_logs", nullable=False),
            sa.Column("kind", sa.String(8), nullable=False),
            sa.Column("text", sa.Text(), nullable=True),
            sa.Column("status", sa.String(8), server_default="open", nullable=False),
            *(_count(name) for name in ("total", "ok_count", "fail_count", "cursor_id")),
            sa.Column("lock_token", sa.String(32), nullable=True),
            _time("locked_until", nullable=True),
            sa.Column("created_by", sa.String(128), nullable=True),
            _time("created_at", server_default=sa.func.now(), nullable=False),
            _time("completed_at", nullable=True),
        )
    op.create_index("ix_broadcast_messages_user_id", MESSAGES, ["user_id"], if_not_exists=True)
    op.create_index("ix_broadcast_messages_sent_at", MESSAGES, ["sent_at"], if_not_exists=True)
    op.create_index("ix_broadcast_changes_broadcast_id", CHANGES, ["broadcast_id"], if_not_exists=True)
    op.create_index(
        "uq_broadcast_changes_open", CHANGES, ["broadcast_id"], unique=True,
        postgresql_where=sa.text("status = 'open'"), if_not_exists=True,
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in (CHANGES, MESSAGES):
        if inspector.has_table(table):
            op.drop_table(table)
