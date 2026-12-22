"""Index the referrer of a customer and the plan of a service.

Revision ID: 0189_referrer_plan_indexes
Revises: 0188_web_sessions

Referral counts and «services of this plan» read these columns; without an index both scan the whole table.
Idempotent; the downgrade drops only the two indexes.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0189_referrer_plan_indexes"
down_revision: Union[str, None] = "0188_web_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEXES = (
    ("ix_bot_users_referred_by_id", "bot_users", "referred_by_id"),
    ("ix_user_services_plan_id", "user_services", "plan_id"),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, table, column in INDEXES:
        if name not in {index["name"] for index in inspector.get_indexes(table)}:
            op.create_index(name, table, [column])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, table, _column in INDEXES:
        if name in {index["name"] for index in inspector.get_indexes(table)}:
            op.drop_index(name, table_name=table)
