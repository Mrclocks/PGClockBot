"""Remember which bot users were already announced to staff as new members.

Revision ID: 0165_member_join_notice
Revises: 0164_ticket_answer_delivery

Adds the nullable ``bot_users.join_notified_at``. The «عضو جدید» notice claims it atomically
(``UPDATE ... WHERE join_notified_at IS NULL``), so each person is announced once. Users that exist
when the column is added are marked with their creation time, so turning the notice on never
announces the whole user list. Idempotent; the downgrade drops the column and keeps every user.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0165_member_join_notice"
down_revision: Union[str, None] = "0164_ticket_answer_delivery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "bot_users"
COLUMN = "join_notified_at"


def _has_column() -> bool:
    return COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))
    # Only right after adding the column: a rerun must not mark people who joined since.
    op.execute(sa.text(f"UPDATE {TABLE} SET {COLUMN} = COALESCE(created_at, now()) WHERE {COLUMN} IS NULL"))


def downgrade() -> None:
    if _has_column():
        op.drop_column(TABLE, COLUMN)
