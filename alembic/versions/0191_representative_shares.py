"""Shares a representative passes on to its sub-representatives.

Revision ID: 0191_representative_shares
Revises: 0190_unpaid_order_reminder

``reseller_profiles.can_create_children`` is the owner's switch for creating sub-representatives. It
starts on for representatives that already have some and undecided (NULL) for the others that exist
now: whether they could create some is only known on the panel, and the scheduler reads it there.
``shares_parent_package`` marks sub-representatives made with a share; it stays off for the existing
ones, so nothing changes for them. ``panel_login_paused`` marks a panel login closed with the shop.
``pg_login_allowed``, on for everything that exists now, separates signing in to PasarGuard itself from
the PasarGuard pages of this panel. ``pg_admin_subscriptions.limits_version`` and
``limits_applied_version`` differ while the panel has not confirmed the admin's current limits yet.
Idempotent; the downgrade drops only these columns.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0191_representative_shares"
down_revision: Union[str, None] = "0190_unpaid_order_reminder"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PROFILES, SUBSCRIPTIONS = "reseller_profiles", "pg_admin_subscriptions"
SWITCH = "can_create_children"
LOGIN, PLANS = "pg_login_allowed", "reseller_plans"
MARKS = ("shares_parent_package", "panel_login_paused")
VERSIONS = ("limits_version", "limits_applied_version")
PENDING_INDEX = "ix_pg_admin_subscriptions_limits_pending"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes() -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(SUBSCRIPTIONS)}


def upgrade() -> None:
    if SWITCH not in _columns(PROFILES):
        op.add_column(PROFILES, sa.Column(SWITCH, sa.Boolean(), nullable=True))
        # Set apart from the column, so the rows that exist now stay undecided.
        op.alter_column(PROFILES, SWITCH, server_default=sa.text("false"))
        op.execute(
            "UPDATE reseller_profiles SET can_create_children = true WHERE id IN ("
            "SELECT parent.reseller_profile_id FROM org_principals child "
            "JOIN org_principals parent ON parent.id = child.parent_id "
            "WHERE child.depth = 2 AND parent.reseller_profile_id IS NOT NULL)"
        )
    present = _columns(PROFILES)
    for name in MARKS:
        if name not in present:
            op.add_column(PROFILES, sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.text("false")))
    for table in (PROFILES, PLANS):
        if LOGIN not in _columns(table):
            op.add_column(table, sa.Column(LOGIN, sa.Boolean(), nullable=False, server_default=sa.text("true")))
    present = _columns(SUBSCRIPTIONS)
    for name in VERSIONS:
        if name not in present:
            op.add_column(SUBSCRIPTIONS, sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
    if PENDING_INDEX not in _indexes():
        op.create_index(
            PENDING_INDEX, SUBSCRIPTIONS, ["id"],
            postgresql_where=sa.text("limits_version <> limits_applied_version"),
        )


def downgrade() -> None:
    if PENDING_INDEX in _indexes():
        op.drop_index(PENDING_INDEX, table_name=SUBSCRIPTIONS)
    present = _columns(SUBSCRIPTIONS)
    for name in VERSIONS:
        if name in present:
            op.drop_column(SUBSCRIPTIONS, name)
    if LOGIN in _columns(PLANS):
        op.drop_column(PLANS, LOGIN)
    present = _columns(PROFILES)
    for name in (*MARKS, LOGIN, SWITCH):
        if name in present:
            op.drop_column(PROFILES, name)
