"""Per-category custom plan and wholesale terms.

Revision ID: 0157_plan_category_sales
Revises: 0156_referral_rewards

New table only, one row per plan category; NULL values fall back to the shop's settings.
Idempotent; the downgrade drops it.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0157_plan_category_sales"
down_revision: Union[str, None] = "0156_referral_rewards"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "plan_category_sales"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column(
            "category_id",
            sa.Integer(),
            sa.ForeignKey("plan_categories.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("custom_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("custom_position", sa.String(8), nullable=False, server_default=sa.text("'bottom'")),
        sa.Column("custom_price_per_gb", sa.Integer(), nullable=True),
        sa.Column("custom_price_per_day", sa.Integer(), nullable=True),
        sa.Column("custom_min_gb", sa.Integer(), nullable=True),
        sa.Column("custom_max_gb", sa.Integer(), nullable=True),
        sa.Column("custom_min_days", sa.Integer(), nullable=True),
        sa.Column("custom_max_days", sa.Integer(), nullable=True),
        sa.Column("custom_template_id", sa.Integer(), nullable=True),
        sa.Column("custom_group_ids", sa.String(255), nullable=True),
        sa.Column("wholesale_min_qty", sa.Integer(), nullable=True),
        sa.Column("wholesale_max_qty", sa.Integer(), nullable=True),
        sa.Column("wholesale_tiers", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
