"""Service emergencies: a little free traffic and time for a customer whose service ran out.

Revision ID: 0149_service_emergencies
Revises: 0148_channel_post_forward

Adds ``service_emergencies``: one row per request with the absolute expiry and data limit saved
before the panel call, so a retry writes the same numbers. A partial unique index allows one open
request per service. Idempotent; the downgrade drops the table (past requests are history only;
the traffic and time already given stay on the panel).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0149_service_emergencies"
down_revision: Union[str, None] = "0148_channel_post_forward"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "service_emergencies"
OPEN = sa.text("status IN ('pending', 'applying', 'review')")
INDEXES = (
    ("ix_service_emergencies_shop_status", ["shop_id", "status", "id"], {}),
    ("ix_service_emergencies_service_created", ["service_id", "created_at"], {}),
    ("ix_service_emergencies_applied_at", ["applied_at"], {}),
    ("uq_service_emergencies_open", ["service_id"], {"unique": True, "postgresql_where": OPEN}),
)


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("service_id", sa.Integer(), sa.ForeignKey("user_services.id", ondelete="CASCADE"), nullable=False),
            sa.Column("shop_id", sa.Integer(), nullable=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("gb", sa.Integer(), nullable=False),
            sa.Column("hours", sa.Integer(), nullable=False),
            sa.Column("target_expire", sa.BigInteger(), nullable=True),
            sa.Column("target_data_limit", sa.BigInteger(), nullable=True),
            sa.Column("lock_token", sa.String(32), nullable=True),
            sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decided_by", sa.String(64), nullable=True),
            sa.Column("note", sa.String(255), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        )
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}
    for name, columns, options in INDEXES:
        if name not in existing:
            op.create_index(name, TABLE, columns, **options)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
