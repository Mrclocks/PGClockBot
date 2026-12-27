"""Index the pending payments by amount, for the match suggestions beside a waiting receipt.

Revision ID: 0205_pending_amount_index
Revises: 0204_volume_count_retries

The index is built with ``CREATE INDEX CONCURRENTLY`` outside the migration transaction, so payments keep
being written while a large table is indexed. An interrupted build leaves an invalid index behind; the next
run drops and rebuilds it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0205_pending_amount_index"
down_revision = "0204_volume_count_retries"
branch_labels = None
depends_on = None

TABLE = "payments"
INDEX = "ix_payments_pending_amount"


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
    with op.get_context().autocommit_block():
        valid = _index_is_valid(bind)
        if valid is False:
            op.drop_index(INDEX, table_name=TABLE, postgresql_concurrently=True)
        if not valid:
            op.create_index(
                INDEX, TABLE, ["amount", sa.text("created_at DESC")], postgresql_concurrently=True,
                postgresql_where=sa.text("status = 'pending'"),
            )


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(TABLE) and _index_is_valid(bind) is not None:
        with op.get_context().autocommit_block():
            op.drop_index(INDEX, table_name=TABLE, postgresql_concurrently=True)
