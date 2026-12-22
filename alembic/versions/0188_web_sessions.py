"""List and end web panel sessions, and an optional second login step.

Revision ID: 0188_web_sessions
Revises: 0187_bot_states_job_runs

Adds ``web_sessions`` and ``web_account_security``. Existing tables are not touched and signed-in people
stay signed in. Idempotent; the downgrade drops only these two tables (the second step is then off).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0188_web_sessions"
down_revision: Union[str, None] = "0187_bot_states_job_runs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SESSIONS = "web_sessions"
SESSIONS_INDEX = "ix_web_sessions_account"
SECURITY = "web_account_security"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(SESSIONS):
        op.create_table(
            SESSIONS,
            sa.Column("sid", sa.String(32), primary_key=True),
            sa.Column("account", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("ip", sa.String(64), nullable=False, server_default=""),
            sa.Column("user_agent", sa.String(200), nullable=False, server_default=""),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
    if SESSIONS_INDEX not in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(SESSIONS)}:
        op.create_index(SESSIONS_INDEX, SESSIONS, ["account", "last_seen_at"])
    if not inspector.has_table(SECURITY):
        op.create_table(
            SECURITY,
            sa.Column("account", sa.String(64), primary_key=True),
            sa.Column("valid_after", sa.DateTime(timezone=True), nullable=True),
            sa.Column("totp_secret", sa.Text(), nullable=True),
            sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("totp_last_step", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("recovery_hashes", sa.Text(), nullable=False, server_default=""),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in (SECURITY, SESSIONS):
        if inspector.has_table(table):
            op.drop_table(table)
