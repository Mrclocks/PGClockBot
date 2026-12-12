"""First-connect notice for purchased services.

Revision ID: 0165_first_connect_notice
Revises: 0164_ticket_answer_delivery

``user_services.first_connect_notified_at`` claims that the customer's first connection was
congratulated (app/services/first_connect_notice.py), so the message happens once. A partial
index keeps the lookup of un-notified services cheap; the check reads the newest candidates
first, so the index is on ``id``. Existing rows keep NULL and are picked up from now on.
Idempotent; the downgrade drops the index and the column and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0165_first_connect_notice"
down_revision: Union[str, None] = "0164_ticket_answer_delivery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_services"
COLUMN = "first_connect_notified_at"
INDEX = "ix_user_services_first_connect_pending"


def _columns(bind: sa.Connection) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(TABLE)}


def _indexes(bind: sa.Connection) -> set[str]:
    return {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    if COLUMN not in _columns(bind):
        op.add_column(TABLE, sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))
    if INDEX not in _indexes(bind):
        where = sa.text(f"{COLUMN} IS NULL")
        op.create_index(INDEX, TABLE, ["id"], postgresql_where=where)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    if INDEX in _indexes(bind):
        op.drop_index(INDEX, table_name=TABLE)
    if COLUMN in _columns(bind):
        op.drop_column(TABLE, COLUMN)
