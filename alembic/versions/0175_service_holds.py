"""Service holds: staff turn one service of a customer off, with a reason, and keep its time.

Revision ID: 0175_service_holds
Revises: 0174_platform_members_after_revoke

Adds ``service_holds``: one row per hold, with the time left and the panel expiry saved before
the panel call, and the target expiry saved before release writes it. A partial unique index
allows one open hold per service. Idempotent; the downgrade drops the table (a service that is
still held stays disabled on the panel and is turned back on by staff).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0175_service_holds"
down_revision: Union[str, None] = "0174_platform_members_after_revoke"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "service_holds"
OPEN = sa.text("status IN ('applying', 'disabling', 'held', 'releasing', 'enabling')")


def _create_table() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("service_id", sa.Integer(), sa.ForeignKey("user_services.id", ondelete="CASCADE"), nullable=False),
        sa.Column("shop_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("pg_user_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="applying"),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("actor", sa.String(128), nullable=True),
        sa.Column("placed_by_shop_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("remaining_seconds", sa.Integer(), nullable=True),
        sa.Column("frozen_expire", sa.BigInteger(), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restore_status", sa.String(16), nullable=True),
        sa.Column("target_expire", sa.BigInteger(), nullable=True),
        sa.Column("released_by", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
    )


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        _create_table()
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}
    if "ix_service_holds_status_id" not in existing:
        op.create_index("ix_service_holds_status_id", TABLE, ["status", "id"])
    if "ix_service_holds_pg_user" not in existing:
        op.create_index("ix_service_holds_pg_user", TABLE, ["pg_user_id"])
    if "ix_service_holds_shop_status" not in existing:
        op.create_index("ix_service_holds_shop_status", TABLE, ["shop_id", "status"])
    if "uq_service_holds_open" not in existing:
        op.create_index("uq_service_holds_open", TABLE, ["service_id"], unique=True, postgresql_where=OPEN)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
