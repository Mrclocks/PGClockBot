"""Bind a shop owner's real Telegram account to a shop granted to an existing PasarGuard admin.

Revision ID: 0178_owner_telegram_links
Revises: 0177_customer_wallet_sort_index

A shop granted to an existing PasarGuard admin starts on an internal Telegram id, so its owner could
not use the main bot as a reseller. Adds two tables:

* ``owner_telegram_links``: at most one live one-time link per shop, storing only the SHA-256 of its
  token and its expiry;
* ``pg_admin_owner_accounts``: the owner account a PasarGuard admin's shop was bound to, so granting
  that admin a shop again after a revoke reuses the same account.

No existing row changes. Idempotent; the downgrade drops both tables (open links stop working; shops
already linked keep their Telegram id).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0178_owner_telegram_links"
down_revision: Union[str, None] = "0177_customer_wallet_sort_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LINKS = "owner_telegram_links"
LINKS_INDEX = "ix_owner_telegram_links_expires_at"
ACCOUNTS = "pg_admin_owner_accounts"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _user_fk() -> sa.ForeignKey:
    return sa.ForeignKey("bot_users.id", ondelete="CASCADE")


def upgrade() -> None:
    tables = _tables()
    if LINKS not in tables:
        op.create_table(
            LINKS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_id", sa.Integer(), _user_fk(), nullable=False, unique=True),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(LINKS_INDEX, LINKS, ["expires_at"])
    if ACCOUNTS not in tables:
        op.create_table(
            ACCOUNTS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("pg_username", sa.String(128), nullable=False, unique=True),
            sa.Column("bot_user_id", sa.Integer(), _user_fk(), nullable=False, unique=True),
            sa.Column("linked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    tables = _tables()
    if ACCOUNTS in tables:
        op.drop_table(ACCOUNTS)
    if LINKS in tables:
        op.drop_index(LINKS_INDEX, table_name=LINKS)
        op.drop_table(LINKS)
