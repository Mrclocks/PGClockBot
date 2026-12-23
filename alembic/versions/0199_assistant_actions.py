"""Changes the assistant prepared and a person confirms.

Revision ID: 0199_assistant_actions
Revises: 0198_assistant

Adds ``assistant_actions``. Idempotent; the downgrade drops only this table.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0199_assistant_actions"
down_revision: Union[str, None] = "0198_assistant"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ACTIONS = "assistant_actions"
INDEXES: dict[str, list[str]] = {
    "ix_assistant_actions_actor": ["actor_key", "id"],
    "ix_assistant_actions_created_at": ["created_at"],
    "ix_assistant_actions_shop_id": ["shop_id"],
}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(ACTIONS):
        op.create_table(
            ACTIONS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("actor_key", sa.String(96), nullable=False),
            sa.Column("kind", sa.String(24), nullable=False),
            sa.Column("arguments", sa.Text(), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("details", sa.Text(), server_default="", nullable=False),
            sa.Column("status", sa.String(16), server_default="pending", nullable=False),
            sa.Column("result", sa.Text(), server_default="", nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        )
    existing = {index["name"] for index in sa.inspect(bind).get_indexes(ACTIONS)}
    for name, columns in INDEXES.items():
        if name not in existing:
            op.create_index(name, ACTIONS, columns)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(ACTIONS):
        op.drop_table(ACTIONS)
