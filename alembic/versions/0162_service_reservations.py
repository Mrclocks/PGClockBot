"""Let a customer reserve one plan that is applied when the service's time or volume runs out.

Revision ID: 0162_service_reservations
Revises: 0161_service_nickname_alert_mute

Adds ``service_reservations``: the paid reservation, its frozen renewal terms and its state. A partial
unique index keeps at most one open reservation per service; another partial index serves the job
that activates them. Idempotent; the downgrade drops the table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0162_service_reservations"
down_revision: Union[str, None] = "0161_service_nickname_alert_mute"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "service_reservations"
OPEN_WHERE = sa.text("status IN ('reserved', 'activating')")
# (name, columns, unique, partial condition)
INDEXES = (
    ("uq_service_reservations_open", ["service_id"], True, OPEN_WHERE),
    ("ix_service_reservations_open_id", ["id"], False, OPEN_WHERE),
    ("ix_service_reservations_shop_id", ["shop_id", "id"], False, None),
    ("ix_service_reservations_user_id", ["user_id"], False, None),
)


def _create_table() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("service_id", sa.Integer(), sa.ForeignKey("user_services.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=False),
        sa.Column("shop_id", sa.Integer(), nullable=True),
        sa.Column("plan_id", sa.Integer(), sa.ForeignKey("plans.id", ondelete="SET NULL"), nullable=True),
        sa.Column("plan_name", sa.String(128), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("terms", sa.Text(), nullable=False),
        sa.Column("other_category", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.String(16), nullable=False, server_default="reserved"),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="SET NULL"), nullable=True),
        sa.Column("notice", sa.String(32), nullable=True),
        sa.Column("closed_reason", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount >= 0", name="ck_service_reservations_amount"),
    )


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        _create_table()
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}
    for name, columns, unique, where in INDEXES:
        if name not in existing:
            op.create_index(name, TABLE, columns, unique=unique, postgresql_where=where)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
