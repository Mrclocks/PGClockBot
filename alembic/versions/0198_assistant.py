"""The smart assistant: connected AI models, chat lines and monthly usage.

Revision ID: 0198_assistant
Revises: 0197_plan_children_right

Adds ``assistant_models``, ``assistant_messages`` and ``assistant_usage``. Idempotent; the
downgrade drops only these tables.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0198_assistant"
down_revision: Union[str, None] = "0197_plan_children_right"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MODELS = "assistant_models"
MESSAGES = "assistant_messages"
USAGE = "assistant_usage"


def _shop_column() -> sa.Column:
    return sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True)


def _created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _add_indexes(table: str, indexes: dict[str, dict]) -> None:
    existing = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}
    for name, spec in indexes.items():
        if name not in existing:
            op.create_index(name, table, **spec)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(MODELS):
        op.create_table(
            MODELS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            _shop_column(),
            sa.Column("provider", sa.String(16), nullable=False),
            sa.Column("base_url", sa.String(255), nullable=False),
            sa.Column("model_name", sa.String(128), nullable=False),
            sa.Column("api_key_encrypted", sa.Text(), nullable=False),
            sa.Column("role", sa.String(16), nullable=True),
            sa.Column("tools_ok", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column("test_report", sa.Text(), server_default="", nullable=False),
            _created_at(),
        )
    if not inspector.has_table(MESSAGES):
        op.create_table(
            MESSAGES,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            _shop_column(),
            sa.Column("actor_key", sa.String(96), nullable=False),
            sa.Column("chat_key", sa.String(32), nullable=False),
            sa.Column("is_answer", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("cards", sa.Text(), server_default="", nullable=False),
            _created_at(),
        )
    if not inspector.has_table(USAGE):
        op.create_table(
            USAGE,
            sa.Column("shop_key", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("month", sa.String(7), primary_key=True),
            sa.Column("requests", sa.Integer(), server_default="0", nullable=False),
            sa.Column("tokens", sa.BigInteger(), server_default="0", nullable=False),
        )
    _add_indexes(MODELS, {
        "uq_assistant_models_role": {
            "columns": [sa.text("coalesce(shop_id, 0)"), "role"], "unique": True,
            "postgresql_where": sa.text("role IS NOT NULL"),
        },
        "ix_assistant_models_shop_id": {"columns": ["shop_id"]},
    })
    _add_indexes(MESSAGES, {
        "ix_assistant_messages_actor": {"columns": ["actor_key", "id"]},
        "ix_assistant_messages_created_at": {"columns": ["created_at"]},
        "ix_assistant_messages_shop_id": {"columns": ["shop_id"]},
    })


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in (USAGE, MESSAGES, MODELS):
        if inspector.has_table(table):
            op.drop_table(table)
