"""Ticket answers keep their formatting and where they reached the customer.

Revision ID: 0164_ticket_answer_delivery
Revises: 0163_service_reservations

Adds two nullable columns to ``ticket_messages``: ``body_html``, a staff answer's Telegram-formatted text
(bold, links, premium emoji), and ``customer_message_id``, the answer's message in the customer's chat, so
staff can take a fresh answer back. Existing messages keep their plain ``body``. Idempotent; the downgrade
drops the columns (the messages and their text stay).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0164_ticket_answer_delivery"
down_revision: Union[str, None] = "0163_service_reservations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "ticket_messages"
COLUMNS = (
    ("body_html", sa.Text()),
    ("customer_message_id", sa.BigInteger()),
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
