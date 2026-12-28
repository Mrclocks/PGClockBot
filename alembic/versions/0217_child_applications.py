"""Requests to become a sub-representative, in the same table as requests to become a representative.

Revision ID: 0217_child_applications
Revises: 0216_child_packages

``plan_id`` becomes nullable because a request to a shop names one of the shop's own packages. Every request there
is stays a request to the platform. Idempotent; the downgrade keeps the platform's requests and removes those made
to shops, which the older version cannot show or decide. It refuses while a paid one still waits for a decision.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0217_child_applications"
down_revision: Union[str, None] = "0216_child_packages"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "reseller_applications"
SHOP_FK, PACKAGE_FK = "fk_reseller_applications_shop", "fk_reseller_applications_child_package"
STILL_WAITING = "sub-representative requests are still open; approve or reject them before the downgrade"


def _new_columns() -> list[sa.Column]:
    zero = sa.text("0")
    return [
        sa.Column("shop_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="new"),
        sa.Column("child_package_id", sa.Integer(), nullable=True),
        sa.Column("agreed_name", sa.String(128), nullable=True),
        *(sa.Column(name, sa.Integer(), nullable=False, server_default=zero)
          for name in ("agreed_gb", "agreed_users", "agreed_days", "held_gb", "held_users")),
        sa.Column("held_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
    ]


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _foreign_keys() -> set[str | None]:
    return {key["name"] for key in sa.inspect(op.get_bind()).get_foreign_keys(TABLE)}


def upgrade() -> None:
    present = _columns()
    for column in _new_columns():
        if column.name not in present:
            op.add_column(TABLE, column)
    keys = _foreign_keys()
    if SHOP_FK not in keys:
        op.create_foreign_key(SHOP_FK, TABLE, "bot_users", ["shop_id"], ["id"])
    if PACKAGE_FK not in keys:
        op.create_foreign_key(PACKAGE_FK, TABLE, "child_packages", ["child_package_id"], ["id"], ondelete="SET NULL")
    for name in ("shop_id", "child_package_id"):
        op.create_index(f"ix_{TABLE}_{name}", TABLE, [name], if_not_exists=True)
    op.alter_column(TABLE, "plan_id", existing_type=sa.Integer(), nullable=True)


def downgrade() -> None:
    present = _columns()
    if "shop_id" in present:
        waiting = op.get_bind().scalar(sa.text(
            f"SELECT count(*) FROM {TABLE} WHERE shop_id IS NOT NULL AND status IN ('awaiting_approval', 'provisioning')"
        ))
        if waiting:
            raise RuntimeError(STILL_WAITING)
        op.execute(sa.text(f"DELETE FROM {TABLE} WHERE shop_id IS NOT NULL"))
    for column in reversed(_new_columns()):
        if column.name in present:
            op.drop_column(TABLE, column.name)
    op.alter_column(TABLE, "plan_id", existing_type=sa.Integer(), nullable=False)
