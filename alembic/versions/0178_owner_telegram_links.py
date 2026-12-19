"""One-time links that bind a shop owner's real Telegram account to the shop.

Revision ID: 0178_owner_telegram_links
Revises: 0177_customer_wallet_sort_index

A shop granted to an existing PasarGuard admin starts on an internal Telegram id, so its owner could
not use the main bot as a reseller. Adds ``owner_telegram_links``: at most one live link per shop,
storing only the SHA-256 of its token and its expiry. Idempotent; the downgrade drops the table (open
links stop working; shops already linked keep their Telegram id).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0178_owner_telegram_links"
down_revision: Union[str, None] = "0177_customer_wallet_sort_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "owner_telegram_links"
INDEX = "ix_owner_telegram_links_expires_at"


def _has_table() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if _has_table():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "shop_id",
            sa.Integer(),
            sa.ForeignKey("bot_users.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(INDEX, TABLE, ["expires_at"])


def downgrade() -> None:
    if _has_table():
        op.drop_index(INDEX, table_name=TABLE)
        op.drop_table(TABLE)
