"""Watch on-hold services for their first connection.

Revision ID: 0166_first_connect_watch
Revises: 0165_member_join_notice

Adds three nullable columns to ``user_services``:

* ``on_hold_seen_at``: the last time the watch found the service waiting for its first connection;
* ``first_connected_at``: when the panel first reported the on-hold service connected;
* ``first_connect_done_at``: the watch is over for the service (the customer was told, or the service
  turned out not to be on hold). The notice claims it atomically, so it is sent at most once.

A partial index on the services still watched keeps each run's scan small. Services that already
show a connection when the columns are added are closed at once, so the first runs do not read
them from the panel. Idempotent; the downgrade drops the index and columns and keeps every service.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0166_first_connect_watch"
down_revision: Union[str, None] = "0165_member_join_notice"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_services"
COLUMNS = ("on_hold_seen_at", "first_connected_at", "first_connect_done_at")
DONE_COLUMN = "first_connect_done_at"
INDEX = "ix_user_services_first_connect_watch"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _indexes() -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    existing = _columns()
    adds_done = DONE_COLUMN not in existing
    for name in COLUMNS:
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    if adds_done:
        # Only right after adding the column: a rerun must not close services watched since.
        op.execute(sa.text(
            f"UPDATE {TABLE} SET {DONE_COLUMN} = now() "
            f"WHERE {DONE_COLUMN} IS NULL AND activity_online_at IS NOT NULL"
        ))
    if INDEX not in _indexes():
        op.create_index(
            INDEX, TABLE, [sa.text("on_hold_seen_at NULLS FIRST"), "id"],
            postgresql_where=sa.text(f"{DONE_COLUMN} IS NULL"),
        )


def downgrade() -> None:
    if INDEX in _indexes():
        op.drop_index(INDEX, table_name=TABLE)
    existing = _columns()
    for name in reversed(COLUMNS):
        if name in existing:
            op.drop_column(TABLE, name)
