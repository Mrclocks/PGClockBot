"""Remember the PAYG prices each representative was last told, so a changed price is announced once.

Revision ID: 0211_shop_rate_notices
Revises: 0210_package_changes
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0211_shop_rate_notices"
down_revision = "0210_package_changes"
branch_labels = None
depends_on = None

TABLE = "shop_rate_notices"


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def upgrade() -> None:
    if _has_table():
        return
    op.create_table(
        TABLE,
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), primary_key=True,
                  autoincrement=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("told", sa.Text(), nullable=False),
        sa.Column("pending", sa.Text(), nullable=True),
        sa.Column("pending_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    if _has_table():
        op.drop_table(TABLE)
