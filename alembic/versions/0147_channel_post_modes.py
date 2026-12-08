"""Channel posts: tap counting, scheduled posts and their media.

Revision ID: 0147_channel_post_modes
Revises: 0146_shop_channels

Adds ``shop_channels.button_mode`` and ``channel_posts.button_mode`` ("link" for every existing row),
``channel_posts.taps`` (0), ``send_after``, ``media_file_id`` and ``media_file`` (null), a partial index on the
scheduled posts' send time, and ``channel_post_taps`` (one row per post and person who tapped). Idempotent; the
downgrade drops only what this revision added and keeps every other row.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0147_channel_post_modes"
down_revision: Union[str, None] = "0146_shop_channels"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHANNELS = "shop_channels"
POSTS = "channel_posts"
TAPS = "channel_post_taps"
DUE_INDEX = "ix_channel_posts_due"
CHANNEL_COLUMNS = (("button_mode", sa.String(8), "link"),)
POST_COLUMNS = (
    ("button_mode", sa.String(8), "link"),
    ("taps", sa.Integer(), "0"),
    ("send_after", sa.DateTime(timezone=True), None),
    ("media_file_id", sa.String(256), None),
    ("media_file", sa.String(64), None),
)


def _columns(bind: sa.Connection, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def _add_columns(bind: sa.Connection, table: str, columns: tuple) -> None:
    if not sa.inspect(bind).has_table(table):
        return
    present = _columns(bind, table)
    for name, column_type, default in columns:
        if name in present:
            continue
        if default is None:
            op.add_column(table, sa.Column(name, column_type, nullable=True))
        else:
            op.add_column(table, sa.Column(name, column_type, nullable=False, server_default=default))


def _drop_columns(bind: sa.Connection, table: str, columns: tuple) -> None:
    if not sa.inspect(bind).has_table(table):
        return
    present = _columns(bind, table)
    for name, _type, _default in columns:
        if name in present:
            op.drop_column(table, name)


def upgrade() -> None:
    bind = op.get_bind()
    _add_columns(bind, CHANNELS, CHANNEL_COLUMNS)
    _add_columns(bind, POSTS, POST_COLUMNS)
    inspector = sa.inspect(bind)
    if inspector.has_table(POSTS) and DUE_INDEX not in {i["name"] for i in inspector.get_indexes(POSTS)}:
        op.create_index(DUE_INDEX, POSTS, ["send_after"], postgresql_where=sa.text("status = 'scheduled'"))
    if inspector.has_table(POSTS) and not inspector.has_table(TAPS):
        op.create_table(
            TAPS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("post_id", sa.Integer(), sa.ForeignKey(f"{POSTS}.id", ondelete="CASCADE"), nullable=False),
            sa.Column("telegram_id", sa.BigInteger(), nullable=False),
            sa.Column("tapped_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("post_id", "telegram_id", name="uq_channel_post_taps_person"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table(TAPS):
        op.drop_table(TAPS)
    if inspector.has_table(POSTS) and DUE_INDEX in {i["name"] for i in inspector.get_indexes(POSTS)}:
        op.drop_index(DUE_INDEX, table_name=POSTS)
    _drop_columns(bind, POSTS, POST_COLUMNS)
    _drop_columns(bind, CHANNELS, CHANNEL_COLUMNS)
