"""Packages a representative makes for its sub-representatives.

Revision ID: 0216_child_packages
Revises: 0215_plan_max_children

``child_packages`` starts empty and ``pg_admin_subscriptions.child_package_id`` is NULL for everybody, so nothing
changes for the sub-representatives there are. Idempotent; the downgrade drops the packages and keeps every
sub-representative with its volume and time.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0216_child_packages"
down_revision: Union[str, None] = "0215_plan_max_children"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PACKAGES, SUBS, LINK = "child_packages", "pg_admin_subscriptions", "child_package_id"
LINK_FK, LINK_INDEX = "fk_pg_admin_subscriptions_child_package", "ix_pg_admin_subscriptions_child_package_id"


def _inspector() -> sa.Inspector:
    return sa.inspect(op.get_bind())


def _has_link() -> bool:
    return LINK in {column["name"] for column in _inspector().get_columns(SUBS)}


def _create_packages() -> None:
    now = sa.text("now()")
    op.create_table(
        PACKAGES,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_shop_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=False),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("plan_categories.id", ondelete="SET NULL"), nullable=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("price", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("gb", sa.Integer(), nullable=False),
        sa.Column("users", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("duration_days", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("pg_group_ids", sa.String(255), nullable=True),
        sa.Column("permissions", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
    )


def upgrade() -> None:
    if not _inspector().has_table(PACKAGES):
        _create_packages()
    for column in ("owner_shop_id", "category_id"):
        op.create_index(f"ix_{PACKAGES}_{column}", PACKAGES, [column], if_not_exists=True)
    if not _has_link():
        op.add_column(SUBS, sa.Column(LINK, sa.Integer(), nullable=True))
        op.create_foreign_key(LINK_FK, SUBS, PACKAGES, [LINK], ["id"], ondelete="SET NULL")
    op.create_index(LINK_INDEX, SUBS, [LINK], if_not_exists=True)


def downgrade() -> None:
    if _has_link():
        op.drop_column(SUBS, LINK)
    if _inspector().has_table(PACKAGES):
        op.drop_table(PACKAGES)
