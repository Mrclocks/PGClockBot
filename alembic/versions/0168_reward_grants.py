"""Gifts of volume or days a customer puts on a service of their choice.

Revision ID: 0168_reward_grants
Revises: 0167_notify_bot_handoffs

Adds ``reward_grants``: one row per gift (unique ``issue_key``), first used by the invite gift. A
partial unique index keeps at most one gift changing a service at a time. Idempotent; the downgrade
drops the table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0168_reward_grants"
down_revision: Union[str, None] = "0167_notify_bot_handoffs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "reward_grants"
IN_FLIGHT_INDEX = "uq_reward_grants_service_in_flight"
INDEXES: tuple[tuple[str, list[str]], ...] = (
    ("ix_reward_grants_status_available", ["status", "available_at"]),
    ("ix_reward_grants_status_expires", ["status", "expires_at"]),
    ("ix_reward_grants_shop_user_status", ["shop_id", "user_id", "status"]),
    ("ix_reward_grants_source_order", ["source_order_id"]),
)


def _inspector() -> sa.engine.reflection.Inspector:
    return sa.inspect(op.get_bind())


def _create_table() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shop_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("source_order_id", sa.Integer(), nullable=True),
        sa.Column("source_user_id", sa.Integer(), nullable=True),
        sa.Column("issue_key", sa.String(96), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("target_service_id", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("apply_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("issue_key", name="uq_reward_grants_issue_key"),
    )


def upgrade() -> None:
    if TABLE not in _inspector().get_table_names():
        _create_table()
    existing = {index["name"] for index in _inspector().get_indexes(TABLE)}
    if IN_FLIGHT_INDEX not in existing:
        op.create_index(
            IN_FLIGHT_INDEX, TABLE, ["target_service_id"], unique=True,
            postgresql_where=sa.text("status IN ('applying', 'review')"),
        )
    for name, columns in INDEXES:
        if name not in existing:
            op.create_index(name, TABLE, columns)


def downgrade() -> None:
    if TABLE in _inspector().get_table_names():
        op.drop_table(TABLE)
