"""Trust events of a customer in one shop: rejected and approved receipts, fakes, and staff changes.

Revision ID: 0184_customer_trust_events
Revises: 0183_receipt_reject_reasons

Creates ``customer_trust_events``. Nothing is filled in from past payments: old rejections have no reason
anyone chose, so every customer starts at the same score. Idempotent; the downgrade drops the table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0184_customer_trust_events"
down_revision: Union[str, None] = "0183_receipt_reject_reasons"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "customer_trust_events"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("reason_code", sa.String(48), nullable=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("note", sa.String(255), nullable=True),
        sa.Column("request_key", sa.String(64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversed_by", sa.String(128), nullable=True),
        sa.Column("reversal_note", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("delta BETWEEN -50 AND 50", name="ck_customer_trust_events_delta"),
    )
    op.create_index(
        "uq_customer_trust_events_payment_kind", TABLE, ["payment_id", "kind"], unique=True,
        postgresql_where=sa.text("payment_id IS NOT NULL AND reversed_at IS NULL"),
    )
    op.create_index(
        "uq_customer_trust_events_request", TABLE, ["request_key"], unique=True,
        postgresql_where=sa.text("request_key IS NOT NULL"),
    )
    op.create_index("ix_customer_trust_events_user", TABLE, ["user_id", "shop_id", "id"])
    op.create_index("ix_customer_trust_events_shop", TABLE, ["shop_id", "created_at"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
