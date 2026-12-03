"""Percentage referral rewards: one row per delivered purchase of an invited customer.

Revision ID: 0149_referral_rewards
Revises: 0148_channel_post_forward

New table only. Idempotent; the downgrade drops it.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0149_referral_rewards"
down_revision: Union[str, None] = "0148_channel_post_forward"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "referral_rewards"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shop_id", sa.Integer(), nullable=True),
        sa.Column("referrer_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=False),
        sa.Column("buyer_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("base_amount", sa.Integer(), nullable=False),
        sa.Column("percent", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reversed_amount", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("unrecoverable_amount", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("order_id", name="uq_referral_reward_order"),
    )
    op.create_index("ix_referral_rewards_status_available", TABLE, ["status", "available_at"])
    op.create_index("ix_referral_rewards_shop_referrer_created", TABLE, ["shop_id", "referrer_id", "created_at"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
