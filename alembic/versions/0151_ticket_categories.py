"""Ticket categories: each desk's categories and the category a customer chose for a ticket.

Revision ID: 0151_ticket_categories
Revises: 0150_ticket_canned_replies

Adds ``ticket_categories`` and the nullable ``tickets.category_id`` (ON DELETE SET NULL, indexed), so
existing tickets keep no category. Idempotent; the downgrade drops the column, then the table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0151_ticket_categories"
down_revision: Union[str, None] = "0150_ticket_canned_replies"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "ticket_categories"
FK = "fk_tickets_category_id"
COLUMN_INDEX = "ix_tickets_category_id"


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_id", sa.Integer(), nullable=True),
            sa.Column("title", sa.String(30), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    if "ix_ticket_categories_shop" not in {i["name"] for i in sa.inspect(bind).get_indexes(TABLE)}:
        op.create_index("ix_ticket_categories_shop", TABLE, ["shop_id", "id"])
    if "category_id" not in {c["name"] for c in sa.inspect(bind).get_columns("tickets")}:
        op.add_column("tickets", sa.Column("category_id", sa.Integer(), nullable=True))
        op.create_foreign_key(FK, "tickets", TABLE, ["category_id"], ["id"], ondelete="SET NULL")
    if COLUMN_INDEX not in {i["name"] for i in sa.inspect(bind).get_indexes("tickets")}:
        op.create_index(COLUMN_INDEX, "tickets", ["category_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if "category_id" in {c["name"] for c in sa.inspect(bind).get_columns("tickets")}:
        op.drop_column("tickets", "category_id")
    if sa.inspect(bind).has_table(TABLE):
        op.drop_table(TABLE)
