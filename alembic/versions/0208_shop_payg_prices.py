"""PAYG prices the owner sets for one representative; the newest row is in force, the others are history.

Revision ID: 0208_shop_payg_prices
Revises: 0207_usage_rate_marks
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0208_shop_payg_prices"
down_revision = "0207_usage_rate_marks"
branch_labels = None
depends_on = None

TABLE = "shop_payg_prices"
INDEX = "ix_shop_payg_prices_shop_id"


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("price_per_gb", sa.Integer(), nullable=True),
            sa.Column("user_price", sa.Integer(), nullable=True),
            sa.Column("unlimited_price", sa.Integer(), nullable=True),
            sa.Column("changed_by", sa.String(128), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    existing = {one["name"] for one in sa.inspect(op.get_bind()).get_indexes(TABLE)}
    if INDEX not in existing:
        op.create_index(INDEX, TABLE, ["shop_id", "id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
