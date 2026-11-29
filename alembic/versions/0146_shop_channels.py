"""Channels where a tenant's bot posts with its buttons, the posts that carry them, and visits from them.

Revision ID: 0146_shop_channels
Revises: 0145_service_cleanup_errors

Creates ``shop_channels`` (one row per tenant and channel), ``channel_posts`` (a post published by the bot, an
existing post given buttons, or a post that got the channel's automatic buttons; claimed by a unique request key
or by its channel and message) and ``channel_post_visits`` (one row per post and person who opened the bot from
it). Adds ``broadcast_logs.share_buttons`` (false for every existing row). Idempotent; the downgrade drops only
what this revision added and keeps every other row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0146_shop_channels"
down_revision: Union[str, None] = "0145_service_cleanup_errors"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHANNELS = "shop_channels"
POSTS = "channel_posts"
VISITS = "channel_post_visits"
BROADCASTS = "broadcast_logs"
SHARE_COLUMN = "share_buttons"


def _has_table(bind: sa.Connection, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _indexes(bind: sa.Connection, table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(bind).get_indexes(table)}


def _create_channels(bind: sa.Connection) -> None:
    if not _has_table(bind, CHANNELS):
        op.create_table(
            CHANNELS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_key", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("chat_id", sa.BigInteger(), nullable=False),
            sa.Column("title", sa.String(128), nullable=False, server_default=""),
            sa.Column("username", sa.String(64), nullable=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("can_post", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("can_edit", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("added_by_telegram_id", sa.BigInteger(), nullable=True),
            sa.Column("auto_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("auto_buttons", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("shop_key", "chat_id", name="uq_shop_channels_shop_chat"),
        )
    if "ix_shop_channels_shop_key" not in _indexes(bind, CHANNELS):
        op.create_index("ix_shop_channels_shop_key", CHANNELS, ["shop_key"])


def _create_posts(bind: sa.Connection) -> None:
    if not _has_table(bind, POSTS):
        op.create_table(
            POSTS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("shop_key", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("channel_id", sa.Integer(), sa.ForeignKey(f"{CHANNELS}.id", ondelete="CASCADE"), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False, server_default="published"),
            sa.Column("message_id", sa.BigInteger(), nullable=True),
            sa.Column("token", sa.String(16), nullable=False, unique=True),
            sa.Column("text", sa.Text(), nullable=False, server_default=""),
            sa.Column("media_kind", sa.String(8), nullable=True),
            sa.Column("buttons", sa.Text(), nullable=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="sending"),
            sa.Column("error", sa.String(32), nullable=True),
            sa.Column("request_key", sa.String(64), nullable=True),
            sa.Column("created_by", sa.String(128), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        )
    present = _indexes(bind, POSTS)
    if "ix_channel_posts_channel_id" not in present:
        op.create_index("ix_channel_posts_channel_id", POSTS, ["channel_id"])
    if "ix_channel_posts_shop_key_id" not in present:
        op.create_index("ix_channel_posts_shop_key_id", POSTS, ["shop_key", "id"])
    if "uq_channel_posts_message" not in present:
        op.create_index(
            "uq_channel_posts_message", POSTS, ["channel_id", "message_id"], unique=True,
            postgresql_where=sa.text("message_id IS NOT NULL"),
        )
    if "uq_channel_posts_request_key" not in present:
        op.create_index(
            "uq_channel_posts_request_key", POSTS, ["request_key"], unique=True,
            postgresql_where=sa.text("request_key IS NOT NULL"),
        )


def _create_visits(bind: sa.Connection) -> None:
    if not _has_table(bind, VISITS):
        op.create_table(
            VISITS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("post_id", sa.Integer(), sa.ForeignKey(f"{POSTS}.id", ondelete="CASCADE"), nullable=False),
            sa.Column("bot_user_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("is_new", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("visited_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("post_id", "bot_user_id", name="uq_channel_post_visits_person"),
        )
    if "ix_channel_post_visits_bot_user_id" not in _indexes(bind, VISITS):
        op.create_index("ix_channel_post_visits_bot_user_id", VISITS, ["bot_user_id"])


def upgrade() -> None:
    bind = op.get_bind()
    _create_channels(bind)
    _create_posts(bind)
    _create_visits(bind)
    if _has_table(bind, BROADCASTS):
        columns = {column["name"] for column in sa.inspect(bind).get_columns(BROADCASTS)}
        if SHARE_COLUMN not in columns:
            op.add_column(BROADCASTS, sa.Column(SHARE_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, BROADCASTS):
        columns = {column["name"] for column in sa.inspect(bind).get_columns(BROADCASTS)}
        if SHARE_COLUMN in columns:
            op.drop_column(BROADCASTS, SHARE_COLUMN)
    for table in (VISITS, POSTS, CHANNELS):
        if _has_table(bind, table):
            op.drop_table(table)
