"""The rate each part of a PAYG shop's traffic is billed at, so a new rate never reprices earlier usage.

Revision ID: 0207_usage_rate_marks
Revises: 0206_purchase_request_key
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0207_usage_rate_marks"
down_revision = "0206_purchase_request_key"
branch_labels = None
depends_on = None

TABLE = "usage_rate_marks"
INDEX = "ix_usage_rate_marks_shop_from"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "reseller_user_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("from_bytes", sa.BigInteger(), nullable=False),
            sa.Column("rate_per_gb", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    existing = {one["name"] for one in sa.inspect(op.get_bind()).get_indexes(TABLE)}
    if INDEX not in existing:
        op.create_index(INDEX, TABLE, ["reseller_user_id", "from_bytes"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
