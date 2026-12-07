"""Customer outage reports and the incidents they group into.

Revision ID: 0162_outage_reports
Revises: 0161_service_nickname_alert_mute

``outage_reports`` holds one row per customer, config and operator; ``outage_incidents`` groups the
reports on one config per shop (and for the whole platform), with at most one open incident per
scope and config. New tables only; idempotent; the downgrade drops both.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0162_outage_reports"
down_revision: Union[str, None] = "0161_service_nickname_alert_mute"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REPORTS = "outage_reports"
INCIDENTS = "outage_incidents"


def _has(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _create_reports() -> None:
    op.create_table(
        REPORTS,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("reseller_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=True),
        sa.Column("bot_user_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=False),
        sa.Column("pg_host_id", sa.Integer(), nullable=False),
        sa.Column("host_name", sa.String(128), nullable=False, server_default=""),
        sa.Column("operator", sa.String(16), nullable=False),
        sa.Column("province", sa.String(16), nullable=False),
        sa.Column("is_bulk", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_outage_reports_host_time", REPORTS, ["pg_host_id", "created_at"])
    op.create_index("ix_outage_reports_shop_host_time", REPORTS, ["reseller_id", "pg_host_id", "created_at"])
    op.create_index("ix_outage_reports_user_host_time", REPORTS, ["bot_user_id", "pg_host_id", "created_at"])
    op.create_index("ix_outage_reports_created", REPORTS, ["created_at"])


def _create_incidents() -> None:
    op.create_table(
        INCIDENTS,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("reseller_id", sa.Integer(), sa.ForeignKey("bot_users.id"), nullable=True),
        sa.Column("pg_host_id", sa.Integer(), nullable=False),
        sa.Column("host_name", sa.String(128), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_report_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("alert_status", sa.String(16), nullable=False, server_default="none"),
        sa.Column("alert_attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "uq_outage_incidents_open",
        INCIDENTS,
        [sa.text("coalesce(reseller_id, 0)"), "pg_host_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index("ix_outage_incidents_alert", INCIDENTS, ["alert_status", "id"])
    op.create_index("ix_outage_incidents_scope", INCIDENTS, ["reseller_id", "status", "last_report_at"])


def upgrade() -> None:
    if not _has(REPORTS):
        _create_reports()
    if not _has(INCIDENTS):
        _create_incidents()


def downgrade() -> None:
    for table in (INCIDENTS, REPORTS):
        if _has(table):
            op.drop_table(table)
