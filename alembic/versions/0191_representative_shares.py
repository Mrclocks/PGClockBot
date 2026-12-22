"""Shares a representative passes on to its sub-representatives.

Revision ID: 0191_representative_shares
Revises: 0190_unpaid_order_reminder

``reseller_profiles.can_create_children`` is the owner's switch for creating sub-representatives; it
starts on for representatives that already have some. ``pg_admin_subscriptions.limits_version`` and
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
VERSIONS = ("limits_version", "limits_applied_version")
PENDING_INDEX = "ix_pg_admin_subscriptions_limits_pending"


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes() -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(SUBSCRIPTIONS)}


def upgrade() -> None:
    if SWITCH not in _columns(PROFILES):
        op.add_column(PROFILES, sa.Column(SWITCH, sa.Boolean(), nullable=False, server_default=sa.text("false")))
        op.execute(
            "UPDATE reseller_profiles SET can_create_children = true WHERE id IN ("
            "SELECT parent.reseller_profile_id FROM org_principals child "
            "JOIN org_principals parent ON parent.id = child.parent_id "
            "WHERE child.depth = 2 AND parent.reseller_profile_id IS NOT NULL)"
        )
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
    if SWITCH in _columns(PROFILES):
        op.drop_column(PROFILES, SWITCH)
