"""Receipt rejection reasons with a penalty and a duration, per shop.

Revision ID: 0183_receipt_reject_reasons
Revises: 0182_plan_first_connect_start

Creates ``receipt_reject_reasons`` (a shop's own reasons and its changes to the built-in ones) and adds
``payments.reject_reason_code``. The lines of each shop's old ``payment_reject_reasons`` text setting
become reasons of that shop with no penalty; the four lines the old setting shipped with are left out,
because the built-in reasons replace them. The old setting stays stored. Idempotent: the lines are
converted only by the run that creates the table. The downgrade drops the table and the column and keeps every payment.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0183_receipt_reject_reasons"
down_revision: Union[str, None] = "0182_plan_first_connect_start"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "receipt_reject_reasons"
PAYMENTS = "payments"
CODE_COLUMN = "reject_reason_code"
OLD_SETTING = "payment_reject_reasons"
# Kept literal: a migration must not change when the app's constants do.
SHIPPED_LINES = frozenset({
    "مبلغ رسید با مبلغ سفارش یکی نیست.",
    "رسید ناخوانا است؛ لطفاً تصویر واضح‌تری بفرستید.",
    "واریزی با این مشخصات به حساب ما نرسیده است.",
    "این رسید قبلاً برای پرداخت دیگری ثبت شده است.",
})
MAX_LINES = 8
MAX_LINE = 120
MAX_TITLE = 60


def _inspector() -> sa.Inspector:
    return sa.inspect(op.get_bind())


def _create_table() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("system_code", sa.String(32), nullable=True),
        sa.Column("title", sa.String(60), nullable=False),
        sa.Column("customer_text", sa.String(300), nullable=False),
        sa.Column("penalty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_days", sa.Integer(), nullable=True),
        sa.Column("needs_confirmation", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("penalty BETWEEN 0 AND 50", name="ck_receipt_reject_reasons_penalty"),
        sa.CheckConstraint(
            "duration_days IS NULL OR duration_days BETWEEN 1 AND 730", name="ck_receipt_reject_reasons_duration"
        ),
    )
    op.create_index(
        "uq_receipt_reject_reasons_shop_code", TABLE, ["shop_id", "system_code"], unique=True,
        postgresql_where=sa.text("shop_id IS NOT NULL AND system_code IS NOT NULL"),
    )
    op.create_index(
        "uq_receipt_reject_reasons_platform_code", TABLE, ["system_code"], unique=True,
        postgresql_where=sa.text("shop_id IS NULL AND system_code IS NOT NULL"),
    )
    op.create_index("ix_receipt_reject_reasons_shop", TABLE, ["shop_id", "id"])


def _own_lines(raw: str | None) -> list[str]:
    """The usable lines a shop wrote itself, read the way the old setting was read."""
    lines: list[str] = []
    for raw_line in (raw or "").splitlines():
        line = " ".join(raw_line.split())[:MAX_LINE]
        if line and line not in lines:
            lines.append(line)
        if len(lines) == MAX_LINES:
            break
    return [line for line in lines if line not in SHIPPED_LINES]


def _stored_lists(bind: sa.Connection) -> list[tuple[int | None, str | None]]:
    inspector = sa.inspect(bind)
    found: list[tuple[int | None, str | None]] = []
    if inspector.has_table("settings"):
        found += [
            (None, value)
            for (value,) in bind.execute(sa.text("SELECT value FROM settings WHERE key = :key"), {"key": OLD_SETTING})
        ]
    if inspector.has_table("reseller_settings"):
        found += [
            (shop_id, value)
            for shop_id, value in bind.execute(
                sa.text("SELECT reseller_user_id, value FROM reseller_settings WHERE key = :key"), {"key": OLD_SETTING}
            )
        ]
    return found


def _convert_old_lists(bind: sa.Connection) -> None:
    table = sa.table(TABLE, sa.column("shop_id"), sa.column("title"), sa.column("customer_text"))
    rows = [
        {"shop_id": shop_id, "title": line[:MAX_TITLE], "customer_text": line}
        for shop_id, raw in _stored_lists(bind)
        for line in _own_lines(raw)
    ]
    if rows:
        bind.execute(sa.insert(table), rows)


def upgrade() -> None:
    inspector = _inspector()
    if inspector.has_table(PAYMENTS) and CODE_COLUMN not in {c["name"] for c in inspector.get_columns(PAYMENTS)}:
        op.add_column(PAYMENTS, sa.Column(CODE_COLUMN, sa.String(48), nullable=True))
    if not inspector.has_table(TABLE):
        # The conversion belongs to the creation, so a second run never adds the lines again.
        _create_table()
        _convert_old_lists(op.get_bind())


def downgrade() -> None:
    inspector = _inspector()
    if inspector.has_table(TABLE):
        op.drop_table(TABLE)
    if inspector.has_table(PAYMENTS) and CODE_COLUMN in {c["name"] for c in inspector.get_columns(PAYMENTS)}:
        op.drop_column(PAYMENTS, CODE_COLUMN)
