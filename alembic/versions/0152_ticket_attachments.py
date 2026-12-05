"""Ticket attachments: a customer's photo or file on a ticket message, kept as a Telegram file id.

Revision ID: 0152_ticket_attachments
Revises: 0151_ticket_categories

Adds four nullable columns to ``ticket_messages``; existing messages have no attachment. Idempotent; the
downgrade drops the columns (the messages and their text stay).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0152_ticket_attachments"
down_revision: Union[str, None] = "0151_ticket_categories"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "ticket_messages"
COLUMNS = (
    ("attachment_file_id", sa.String(255)),
    ("attachment_kind", sa.String(16)),
    ("attachment_name", sa.String(128)),
    ("attachment_size", sa.Integer()),
)


def _existing() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    existing = _existing()
    for name, kind in COLUMNS:
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    existing = _existing()
    for name, _kind in COLUMNS:
        if name in existing:
            op.drop_column(TABLE, name)
