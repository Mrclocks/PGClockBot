"""Index the platform wallet so customer lists sort every customer by balance quickly.

Revision ID: 0177_customer_wallet_sort_index
Revises: 0176_pg_admin_creations

The bot's and the web panel's customer lists offer «بیشترین موجودی», which orders every
platform customer by ``bot_users.wallet_balance`` (newest first among equal balances). The index
on ``(wallet_balance, id)`` serves that order read backwards. Idempotent; the downgrade drops it.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0177_customer_wallet_sort_index"
down_revision: Union[str, None] = "0176_pg_admin_creations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "bot_users"
INDEX = "ix_bot_users_wallet_balance_id"


def _has_index() -> bool:
    return INDEX in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    if not _has_index():
        op.create_index(INDEX, TABLE, ["wallet_balance", "id"])


def downgrade() -> None:
    if _has_index():
        op.drop_index(INDEX, table_name=TABLE)
