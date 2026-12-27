"""A Mini App purchase carries a key, so a repeated request finds its order instead of buying again.

Revision ID: 0206_purchase_request_key
Revises: 0205_pending_amount_index

The column is new and empty, so building its partial unique index only scans ``orders`` once. It is still built
concurrently, because orders keep being written meanwhile.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0206_purchase_request_key"
down_revision = "0205_pending_amount_index"
branch_labels = None
depends_on = None

TABLE = "orders"
COLUMN = "purchase_request_key"
INDEX = "uq_orders_purchase_request_key"


def _has_column(bind: sa.Connection) -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def _index_is_valid(bind: sa.Connection) -> bool | None:
    """None when there is no such index."""
    valid = bind.scalar(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND pg_catalog.pg_table_is_visible(c.oid)"
        ),
        {"name": INDEX},
    )
    return None if valid is None else bool(valid)


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    if not _has_column(bind):
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(64), nullable=True))
    with op.get_context().autocommit_block():
        valid = _index_is_valid(bind)
        if valid is False:
            op.drop_index(INDEX, table_name=TABLE, postgresql_concurrently=True)
        if not valid:
            op.create_index(
                INDEX, TABLE, ["user_id", COLUMN], unique=True, postgresql_concurrently=True,
                postgresql_where=sa.text(f"{COLUMN} IS NOT NULL"),
            )


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    if _index_is_valid(bind) is not None:
        with op.get_context().autocommit_block():
            op.drop_index(INDEX, table_name=TABLE, postgresql_concurrently=True)
    if _has_column(bind):
        op.drop_column(TABLE, COLUMN)
