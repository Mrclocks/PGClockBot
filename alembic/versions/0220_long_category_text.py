"""Room for a category description of several lines.

Revision ID: 0220_long_category_text
Revises: 0219_wheel_free_spins_granted

``plan_categories.description`` becomes TEXT, like the description of a plan; its length is checked by the service.
Idempotent. The downgrade keeps every row and the first 255 characters of a longer description.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0220_long_category_text"
down_revision: Union[str, None] = "0219_wheel_free_spins_granted"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "plan_categories"
COLUMN = "description"
SHORT = 255


def _is_text() -> bool:
    columns = {column["name"]: column["type"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}
    return isinstance(columns[COLUMN], sa.Text)


def upgrade() -> None:
    if not _is_text():
        op.alter_column(TABLE, COLUMN, existing_type=sa.String(SHORT), type_=sa.Text(), existing_nullable=True)


def downgrade() -> None:
    if _is_text():
        op.alter_column(
            TABLE, COLUMN, existing_type=sa.Text(), type_=sa.String(SHORT), existing_nullable=True,
            postgresql_using=f"left({COLUMN}, {SHORT})",
        )
