"""Bank deposits a shop has already counted, so one receipt is not accepted twice.

Revision ID: 0191_deposit_records
Revises: 0190_unpaid_order_reminder

Creates ``deposit_records`` and ``deposit_images`` and adds the nullable ``payment_receipt_fingerprints.signature``.
Card receipts that were approved before are copied in with their fingerprints. Idempotent; the downgrade drops the
two tables and the column and changes no payment.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0191_deposit_records"
down_revision: Union[str, None] = "0190_unpaid_order_reminder"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RECORDS, IMAGES, FINGERPRINTS = "deposit_records", "deposit_images", "payment_receipt_fingerprints"
SIGNATURE = "signature"

_COPY_RECORDS = """
INSERT INTO deposit_records (shop_id, source, status, amount, method, payment_id, payment_ref, order_ref, actor, created_at)
SELECT CASE WHEN p.is_wallet_topup THEN p.wallet_shop_id ELSE o.reseller_id END,
       'bot', 'used', p.amount, p.method, p.id, p.id, p.order_id, 'ثبت از سوابق قبلی', coalesce(p.created_at, now())
FROM payments p LEFT JOIN orders o ON o.id = p.order_id
WHERE p.status = 'approved' AND p.method = 'card' AND p.amount > 0 AND p.receipt_file_id NOT LIKE '%:%'
  AND EXISTS (SELECT 1 FROM payment_receipt_fingerprints f WHERE f.payment_id = p.id)
ORDER BY p.id
"""
_COPY_IMAGES = """
INSERT INTO deposit_images (record_id, file_unique_id, sha256)
SELECT r.id, f.file_unique_id, f.sha256
FROM payment_receipt_fingerprints f JOIN deposit_records r ON r.payment_id = f.payment_id
ORDER BY f.id
"""


def _inspector() -> sa.Inspector:
    return sa.inspect(op.get_bind())


def _has_signature() -> bool:
    return SIGNATURE in {column["name"] for column in _inspector().get_columns(FINGERPRINTS)}


def _create_records() -> None:
    op.create_table(
        RECORDS,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="used"),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("method", sa.String(32), nullable=True),
        sa.Column("tracking_number", sa.String(40), nullable=True),
        sa.Column("card_last4", sa.String(4), nullable=True),
        sa.Column("paid_on", sa.Date(), nullable=True),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("payment_ref", sa.Integer(), nullable=True),
        sa.Column("order_ref", sa.Integer(), nullable=True),
        sa.Column("purpose", sa.String(16), nullable=True),
        sa.Column("customer_label", sa.String(120), nullable=True),
        sa.Column("note", sa.String(255), nullable=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("request_key", sa.String(64), nullable=True),
        sa.Column("reuse_note", sa.String(255), nullable=True),
        sa.Column("reuse_by", sa.String(128), nullable=True),
        sa.Column("release_note", sa.String(255), nullable=True),
        sa.Column("released_by", sa.String(128), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_status", sa.String(12), nullable=True),
        sa.Column("delivery_note", sa.String(255), nullable=True),
        sa.Column("delivery_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("service_id", sa.Integer(), sa.ForeignKey("user_services.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount > 0", name="ck_deposit_records_amount"),
        sa.CheckConstraint("status IN ('review', 'used', 'released')", name="ck_deposit_records_status"),
        sa.CheckConstraint("source IN ('bot', 'manual')", name="ck_deposit_records_source"),
    )
    op.create_index("uq_deposit_records_payment", RECORDS, ["payment_id"], unique=True,
                    postgresql_where=sa.text("payment_id IS NOT NULL"))
    op.create_index("uq_deposit_records_request", RECORDS, ["request_key"], unique=True,
                    postgresql_where=sa.text("request_key IS NOT NULL"))
    op.create_index(
        "uq_deposit_records_transaction", RECORDS,
        [sa.text("coalesce(shop_id, 0)"), "tracking_number", "amount",
         sa.text("coalesce(paid_on, DATE '1970-01-01')"), sa.text("coalesce(card_last4, '')")],
        unique=True,
        postgresql_where=sa.text("status = 'used' AND tracking_number IS NOT NULL AND reuse_note IS NULL"),
    )
    op.create_index("ix_deposit_records_shop", RECORDS, ["shop_id", "id"])
    op.create_index("ix_deposit_records_shop_amount", RECORDS, ["shop_id", "amount", "created_at"])
    op.create_index("ix_deposit_records_tracking", RECORDS, ["tracking_number"])
    op.create_index("ix_deposit_records_service_id", RECORDS, ["service_id"])


def _create_images() -> None:
    op.create_table(
        IMAGES,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("record_id", sa.Integer(), sa.ForeignKey("deposit_records.id", ondelete="CASCADE"), nullable=False),
        sa.Column("file_unique_id", sa.String(128), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("signature", sa.LargeBinary(), nullable=True),
    )
    for column in ("record_id", "file_unique_id", "sha256"):
        op.create_index(f"ix_{IMAGES}_{column}", IMAGES, [column])


def upgrade() -> None:
    if not _has_signature():
        op.add_column(FINGERPRINTS, sa.Column(SIGNATURE, sa.LargeBinary(), nullable=True))
    if _inspector().has_table(RECORDS):
        return
    _create_records()
    _create_images()
    op.execute(sa.text(_COPY_RECORDS))
    op.execute(sa.text(_COPY_IMAGES))


def downgrade() -> None:
    for table in (IMAGES, RECORDS):
        if _inspector().has_table(table):
            op.drop_table(table)
    if _has_signature():
        op.drop_column(FINGERPRINTS, SIGNATURE)
