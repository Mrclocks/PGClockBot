"""Record package changes of representatives, and the package chosen for the next period.

Revision ID: 0210_package_changes
Revises: 0209_package_upgrades
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0210_package_changes"
down_revision = "0209_package_upgrades"
branch_labels = None
depends_on = None

TABLE = "package_changes"
OPEN_INDEX = "uq_package_changes_open"
INDEXES = {
    "ix_package_changes_shop_id": ["shop_id"],
    "ix_package_changes_finished": ["status", "finished_at"],
}


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def upgrade() -> None:
    zero = sa.text("0")
    if not _has_table():
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("subscription_id", sa.Integer(),
                      sa.ForeignKey("pg_admin_subscriptions.id", ondelete="SET NULL"), nullable=True),
            sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("pg_username", sa.String(128), nullable=False),
            sa.Column("from_plan_id", sa.Integer(), sa.ForeignKey("reseller_plans.id", ondelete="SET NULL"), nullable=True),
            sa.Column("to_plan_id", sa.Integer(), sa.ForeignKey("reseller_plans.id", ondelete="SET NULL"), nullable=True),
            sa.Column("from_name", sa.String(128), nullable=False, server_default=""),
            sa.Column("to_name", sa.String(128), nullable=False, server_default=""),
            sa.Column("direction", sa.String(16), nullable=False),
            sa.Column("way", sa.String(16), nullable=False),
            sa.Column("amount", sa.Integer(), nullable=False, server_default=zero),
            sa.Column("agreed_base", sa.Integer(), nullable=False, server_default=zero),
            sa.Column("agreed_gb_price", sa.Integer(), nullable=False, server_default=zero),
            sa.Column("agreed_user_price", sa.Integer(), nullable=False, server_default=zero),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("period_started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("error", sa.String(300), nullable=True),
            sa.Column("tried_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        )
    existing = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}
    for name, columns in INDEXES.items():
        if name not in existing:
            op.create_index(name, TABLE, columns)
    if OPEN_INDEX not in existing:
        op.create_index(OPEN_INDEX, TABLE, ["subscription_id"], unique=True, postgresql_where=sa.text("status = 'scheduled'"))


def downgrade() -> None:
    if _has_table():
        op.drop_table(TABLE)
