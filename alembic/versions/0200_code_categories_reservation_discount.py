"""Discount codes limited to plan categories, and the code a paid reservation holds.

Revision ID: 0200_code_categories
Revises: 0199_assistant_actions

Adds the nullable ``charge_codes.category_ids`` (comma-separated ids; NULL keeps meaning "no category
limit") and ``service_reservations.discount_code`` / ``discount_amount``. Idempotent; the downgrade
drops only these columns and keeps every row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0200_code_categories"
down_revision: Union[str, None] = "0199_assistant_actions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ("charge_codes", "category_ids", sa.String(512), None),
    ("service_reservations", "discount_code", sa.String(64), None),
    ("service_reservations", "discount_amount", sa.Integer(), "0"),
)


def _columns(table: str) -> set[str] | None:
    inspector = sa.inspect(op.get_bind())
    return {column["name"] for column in inspector.get_columns(table)} if inspector.has_table(table) else None


def upgrade() -> None:
    for table, name, kind, default in COLUMNS:
        existing = _columns(table)
        if existing is not None and name not in existing:
            op.add_column(table, sa.Column(name, kind, nullable=default is None, server_default=default))


def downgrade() -> None:
    for table, name, _kind, _default in COLUMNS:
        if name in (_columns(table) or set()):
            op.drop_column(table, name)
