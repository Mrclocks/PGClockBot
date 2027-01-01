from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ColumnElement,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy import event
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from app.db import Base


class Role(str, Enum):
    USER = "user"
    RESELLER = "reseller"
    ADMIN = "admin"


class OrderStatus(str, Enum):
    PENDING = "pending"
    AWAITING_RECEIPT = "awaiting_receipt"
    AWAITING_APPROVAL = "awaiting_approval"
    PAID = "paid"
    DELIVERING = "delivering"
    DELIVERED = "delivered"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class PaymentMethod(str, Enum):
    WALLET = "wallet"
    CARD = "card"
    GATEWAY = "gateway"
    CRYPTO = "crypto"
    STARS = "stars"
    PSP = "psp"  # Iranian/online PSP with request→verify (additive)
    BBC = "bbc"  # BezanBeCard card-to-card match (per-shop API key)
    CARDPAY = "cardpay"  # CardPay: the shop's own self-hosted card-to-card match
    STAFF_FREE = "staff_free"  # platform owner / shop operator took their own order free
    REWARD_GIFT = "reward_gift"  # a gift service a customer won (wheel, club, invite, cashback)


class PaymentStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    VOIDED = "voided"


class TicketStatus(str, Enum):
    OPEN = "open"
    ANSWERED = "answered"
    CLOSED = "closed"


class PanelTicketStatus(str, Enum):
    """Internal panel tickets (reseller / pg_staff ↔ platform admin)."""

    OPEN = "open"  # منتظر پاسخ صاحب
    IN_PROGRESS = "in_progress"  # در حال بررسی
    ANSWERED = "answered"  # پاسخ داده شد
    CLOSED = "closed"


class PanelTicketPriority(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class BotUser(Base):
    __tablename__ = "bot_users"
    # «بیشترین موجودی» in the customer lists sorts every customer by the platform wallet.
    __table_args__ = (Index("ix_bot_users_wallet_balance_id", "wallet_balance", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(String(32), default=Role.USER.value, index=True)
    wallet_balance: Mapped[int] = mapped_column(Integer, default=0)
    points_balance: Mapped[int] = mapped_column(Integer, default=0)
    referral_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    referred_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # Shop whose bot the referral was made in (NULL = platform); only that shop rewards it.
    # A plain id: the shop may be deleted while the referral stays on record.
    referral_shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # Phase 1E — nullable; NULL ≠ global. Prefer over reseller_id when set.
    owner_principal_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("org_principals.id"), nullable=True, index=True
    )
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), index=True)
    staff_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Staff color marker (fixed palette in app.services.color_tags).
    color_tag: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, index=True)
    risk_flags: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # CSV
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Set once the «عضو جدید» staff notice was claimed (member_join_notify); NULL = not announced yet.
    join_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    services: Mapped[list["UserService"]] = relationship(
        back_populates="owner", foreign_keys="UserService.bot_user_id"
    )
    orders: Mapped[list["Order"]] = relationship(
        back_populates="user", foreign_keys="Order.user_id"
    )


class PlanCategory(Base):
    """Shop-scoped grouping label for plans — selectable when adding a plan.

    ``audience``: ``users`` (sales Plan) or ``resellers`` (ResellerPlan packages).
    Not a replacement for plan kinds (fixed/trial/custom/…) — additive label.
    """

    __tablename__ = "plan_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # ``description`` with its premium emoji, packed by rich_text when edited in the bot; used only
    # while its text still equals ``description`` (a web edit leaves it stale and ignored).
    description_rich: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # users | resellers — which unified-modal audience can pick this label
    audience: Mapped[str] = mapped_column(String(16), default="users", index=True)
    # NULL = platform (admin) catalog; set for reseller-owned shop categories
    owner_reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # NULL = inherit shop_kind_fixed; "" = Telegram default white; else primary/success/danger
    button_style: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # Telegram Bot API icon_custom_emoji_id (premium). Name stays plain display text.
    icon_custom_emoji_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlanCategorySales(Base):
    """How a users category sells besides its fixed plans: a custom plan and wholesale terms.

    One row per category; the shop is the category's owner. Every NULL value falls back to the
    shop's own custom-plan or wholesale setting, so a row only stores what the category changes.
    """

    __tablename__ = "plan_category_sales"

    category_id: Mapped[int] = mapped_column(
        ForeignKey("plan_categories.id", ondelete="CASCADE"), primary_key=True
    )
    custom_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Where the «پلن دلخواه» button sits on the category screen: "top" or "bottom" of the plans.
    custom_position: Mapped[str] = mapped_column(String(8), default="bottom", server_default=text("'bottom'"))
    custom_price_per_gb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    custom_price_per_day: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    custom_min_gb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    custom_max_gb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    custom_min_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    custom_max_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # A PasarGuard template, or comma-separated group ids; both NULL: the shop's custom-plan link.
    custom_template_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    custom_group_ids: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    wholesale_min_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    wholesale_max_qty: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # JSON like the wholesale_tiers setting; NULL: the shop's tiers.
    wholesale_tiers: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


def _legacy_carry_default(context) -> bool:
    """Insert default of the split carry switches: the old combined switch when it was given."""
    value = context.get_current_parameters().get("carry_remaining_quota")
    return True if value is None else bool(value)


def _legacy_keep_extras_default(context) -> bool:
    value = context.get_current_parameters().get("keep_extras_on_renew")
    return True if value is None else bool(value)


# NULL-safe on purpose: a CHECK whose result is NULL passes, so "limit" with no number must be
# refused by IS NOT NULL rather than by the BETWEEN alone.
PLAN_HWID_CHECK = (
    "(hwid_policy = 'limit' AND hwid_limit IS NOT NULL AND hwid_limit BETWEEN 1 AND 100)"
    " OR (hwid_policy IN ('panel', 'unlimited') AND hwid_limit IS NULL)"
)
# PasarGuard's on_hold_timeout is sent as a date; a year keeps it inside every role's sane range.
PLAN_FIRST_CONNECT_WAIT_CHECK = "first_connect_wait_days IS NULL OR first_connect_wait_days BETWEEN 1 AND 365"


class Plan(Base):
    __tablename__ = "plans"
    __table_args__ = (
        CheckConstraint(PLAN_HWID_CHECK, name="ck_plans_hwid"),
        CheckConstraint(PLAN_FIRST_CONNECT_WAIT_CHECK, name="ck_plans_first_connect_wait"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Same as PlanCategory.description_rich: premium emoji of a bot-edited description.
    description_rich: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    price: Mapped[int] = mapped_column(Integer)  # toman
    # 0 = unlimited duration (no expire on custom PG create / renew)
    duration_days: Mapped[int] = mapped_column(Integer, default=30)
    data_limit_gb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    pg_template_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    pg_group_ids: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Group mode with no chosen group: PasarGuard gives the user the groups of the shop's admin.
    pg_panel_groups: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # Optional per-plan username naming; NULL/empty → fall back to global settings
    pg_username_prefix: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pg_username_suffix: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pg_username_pattern: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # NULL = inherit plan-kind btn_style_*; "" = explicit Telegram default (white)
    button_style: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # Optional shop category (fixed plans); NULL = uncategorized
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("plan_categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # NULL = platform (admin) catalog; set for reseller-owned shop plans
    owner_reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_trial: Mapped[bool] = mapped_column(Boolean, default=False)
    # Superseded by carry_remaining_volume / carry_remaining_time; kept one release, no longer read.
    carry_remaining_quota: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    # When true (default), a renewal/upgrade/downgrade adds the leftover volume (time) to the
    # plan's; when false, that part of the new period is exactly this plan's. A row inserted
    # with only the old switch copies it.
    carry_remaining_volume: Mapped[bool] = mapped_column(
        Boolean, default=_legacy_carry_default, server_default=text("true")
    )
    carry_remaining_time: Mapped[bool] = mapped_column(
        Boolean, default=_legacy_carry_default, server_default=text("true")
    )
    # PasarGuard device (HWID) limit the plan gives each service; see app/services/device_limit.py.
    # "panel" sends nothing (template, role or global setting decides), "limit" sends hwid_limit,
    # "unlimited" sends 0 (no device check).
    hwid_policy: Mapped[str] = mapped_column(
        String(16), default="panel", server_default=text("'panel'")
    )
    hwid_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # A group plan's service waits «on hold» and its period starts at the first connection;
    # see app/services/plan_start.py. Ignored for template plans and unlimited periods.
    start_on_first_connect: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # Longest wait for that first connection (PasarGuard on_hold_timeout); NULL = no cap.
    first_connect_wait_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Plan-scoped customer extra stairs (volume GB / duration months), like reseller fixed.
    allow_buy_extra: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    extra_gb_price: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0")
    )  # toman per extra GB
    extra_month_price: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0")
    )  # toman per extra month (stored packs use days = months * 30)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ServiceAddonPack(Base):
    """Customer add-on packs: extra volume (GB) or duration (days) on an existing service.

    Scope (narrowest wins at purchase time):
    - ``plan_id`` set → only services of that sales plan see the pack.
    - else ``category_id`` / ``is_general`` → category or shop-wide (legacy).
    """

    __tablename__ = "service_addon_packs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # volume = GB; duration = days
    kind: Mapped[str] = mapped_column(String(16), index=True)
    amount: Mapped[float] = mapped_column(Float)  # GB or days
    price: Mapped[int] = mapped_column(Integer)  # toman
    # NULL = platform (admin) catalog; set for reseller-owned shop packs
    owner_reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("plan_categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # When set, the pack is exclusive to this sales plan (overrides category/general listing).
    plan_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("plans.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # NULL = inherit plan button style; "" = Telegram default; primary|success|danger
    button_style: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    is_general: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Orders whose chosen service name is still held: unpaid, paid, or being delivered.
OPEN_NAMED_ORDER_SQL = (
    "requested_username IS NOT NULL AND status IN "
    "('pending', 'rejected', 'awaiting_receipt', 'paid', 'delivering')"
)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("uq_orders_renewal_request_key", "renewal_request_key", unique=True),
        Index("uq_orders_addon_request_key", "addon_request_key", unique=True),
        # A buyer's repeated tap or retry finds the order it already made, never another buyer's.
        Index(
            "uq_orders_purchase_request_key", "user_id", "purchase_request_key", unique=True,
            postgresql_where=text("purchase_request_key IS NOT NULL"),
        ),
        Index("ix_orders_created_at", "created_at"),
        Index(
            "uq_orders_service_quota_mutation", "service_id", unique=True,
            postgresql_where=text("service_mutation_pending = true"),
        ),
        # One open order per shop may hold a chosen service name (platform orders: shop 0).
        Index(
            "uq_orders_open_requested_username",
            text("coalesce(reseller_id, 0)"),
            "requested_username",
            unique=True,
            postgresql_where=text(OPEN_NAMED_ORDER_SQL),
        ),
        Index("ix_orders_shop_amount_created", "reseller_id", "amount", "created_at"),
        # Daily reports count deliveries of one shop in one day.
        Index("ix_orders_shop_delivered_at", "reseller_id", "delivered_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("plans.id"), nullable=True, index=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # Phase 1E — nullable; NULL ≠ global. Prefer over reseller_id when set.
    owner_principal_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("org_principals.id"), nullable=True, index=True
    )
    amount: Mapped[int] = mapped_column(Integer)
    discount_amount: Mapped[int] = mapped_column(Integer, default=0)
    random_discount_amount: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    random_discount_id: Mapped[int | None] = mapped_column(
        ForeignKey("random_discounts.id"), nullable=True, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default=OrderStatus.PENDING.value, index=True)
    payment_method: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    discount_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Name the buyer chose for the new service; fills the naming pattern's {random} part.
    requested_username: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Purchased terms and an absolute target, persisted before panel mutation.
    renewal_snapshot: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    renewal_request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Mini App addon preview idempotency — same role as renewal_request_key for packs.
    addon_request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Mini App purchase idempotency: one new-service order per buyer and key.
    purchase_request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Serialize quota changes and retain exclusion while a renewal needs review.
    service_mutation_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # When staff were told about a sale made outside the bot; claimed once, so a retry or
    # a second tap on the same order does not repeat the notice.
    staff_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user_services.id"), nullable=True, index=True
    )
    # When the customer was reminded that the order is unpaid; claimed once, so an order gets one reminder.
    unpaid_reminded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # When the order first became delivered. ``updated_at`` moves on every later edit, so reports
    # that count a day's deliveries and revenue read this instead.
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped["BotUser"] = relationship(back_populates="orders", foreign_keys=[user_id])
    plan: Mapped[Optional["Plan"]] = relationship()
    payments: Mapped[list["Payment"]] = relationship(back_populates="order")


def delivered_stamp(status: str, *, now: datetime | None = None) -> dict[str, object]:
    """Extra ``update(Order).values(...)`` for a bulk status change: stamps the first delivery time.

    A bulk ``UPDATE`` skips the attribute event below, so callers that may set ``delivered``
    through one add these values.
    """
    if status != OrderStatus.DELIVERED.value:
        return {}
    return {"delivered_at": func.coalesce(Order.delivered_at, now or datetime.now(timezone.utc))}


@event.listens_for(Order.status, "set")
def _stamp_first_delivery(target: Order, value: str, _old: object, _initiator: object) -> None:
    if value == OrderStatus.DELIVERED.value and target.delivered_at is None:
        target.delivered_at = datetime.now(timezone.utc)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        # Receipts waiting for a decision, oldest first: what the scheduled approval scans.
        Index(
            "ix_payments_pending_receipt", "receipt_at",
            postgresql_where=text("status = 'pending' AND receipt_at IS NOT NULL"),
        ),
        # Delegated receipts still undecided: what the verifier handoff scans every minute.
        Index(
            "ix_payments_verifier_waiting", "receipt_at",
            postgresql_where=text("status = 'pending' AND verifier_destination IS NOT NULL"),
        ),
        Index("ix_payments_wallet_shop_amount", "wallet_shop_id", "amount", "created_at"),
        # Receipts of one amount waiting for a decision, newest first: the match suggestions beside a receipt.
        Index(
            "ix_payments_pending_amount", "amount", text("created_at DESC"),
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(32), default=PaymentMethod.CARD.value)
    status: Mapped[str] = mapped_column(String(32), default=PaymentStatus.PENDING.value, index=True)
    receipt_file_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Non-null reserves the decision for the configured verifier or staff, even after restart.
    verifier_destination: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # When staff were asked to review a delegated receipt; older than ``receipt_at`` = asked about an earlier one.
    verifier_handoff_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the latest receipt arrived; NULL for payments from before this was recorded (never auto-approved).
    receipt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Crypto quote shown to the customer: amount in millionths of the asset, toman per unit x 10^4, validity.
    crypto_asset: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    crypto_amount_micro: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    crypto_rate_scaled: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    crypto_quote_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # The wallet the customer was sent to, so staff know which one to check the receipt against.
    crypto_network: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    crypto_address: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    reviewed_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Why staff rejected it: a system code or «custom:<id>» (receipt_reject_reasons); NULL = not a staff
    # decision, or rejected before reasons had codes. The reason's title stays in ``review_note``.
    reject_reason_code: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    is_wallet_topup: Mapped[bool] = mapped_column(Boolean, default=False)
    # Shop scope for wallet top-ups (None = platform / main-bot purse).
    # Set at top-up creation from the bot context — never inferred from sticky
    # user.reseller_id at settlement time (that allowed cross-tenant minting).
    wallet_shop_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    order: Mapped[Optional["Order"]] = relationship(back_populates="payments")
    settlements: Mapped[list["PaymentSettlement"]] = relationship(back_populates="payment")


class ReceiptRejectReason(Base):
    """A shop's own receipt rejection reason, or its changes to a system one (shop_id NULL = platform).

    System reasons live in code (``receipt_reject_reasons.SYSTEM_REASONS``); a row with
    ``system_code`` overrides one of them for its shop.
    """

    __tablename__ = "receipt_reject_reasons"
    __table_args__ = (
        Index(
            "uq_receipt_reject_reasons_shop_code", "shop_id", "system_code", unique=True,
            postgresql_where=text("shop_id IS NOT NULL AND system_code IS NOT NULL"),
        ),
        Index(
            "uq_receipt_reject_reasons_platform_code", "system_code", unique=True,
            postgresql_where=text("shop_id IS NULL AND system_code IS NOT NULL"),
        ),
        Index("ix_receipt_reject_reasons_shop", "shop_id", "id"),
        CheckConstraint("penalty BETWEEN 0 AND 50", name="ck_receipt_reject_reasons_penalty"),
        CheckConstraint(
            "duration_days IS NULL OR duration_days BETWEEN 1 AND 730", name="ck_receipt_reject_reasons_duration"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True)
    system_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    title: Mapped[str] = mapped_column(String(60))
    # Shown to the customer under the shop's rejection text.
    customer_text: Mapped[str] = mapped_column(String(300))
    penalty: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # How long the penalty counts; NULL = for good.
    duration_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CustomerTrustEvent(Base):
    """One reason a customer's receipts are trusted more or less in one shop (shop_id NULL = platform).

    The score is the sum of the rows that still count, so nothing is ever recomputed or overwritten: an
    undone event keeps its row and gets ``reversed_at``.
    """

    __tablename__ = "customer_trust_events"
    __table_args__ = (
        # One judgement of each kind counts per payment; an undone one makes room for a new one.
        Index(
            "uq_customer_trust_events_payment_kind", "payment_id", "kind", unique=True,
            postgresql_where=text("payment_id IS NOT NULL AND reversed_at IS NULL"),
        ),
        Index("uq_customer_trust_events_request", "request_key", unique=True,
              postgresql_where=text("request_key IS NOT NULL")),
        Index("ix_customer_trust_events_user", "user_id", "shop_id", "id"),
        Index("ix_customer_trust_events_shop", "shop_id", "created_at"),
        CheckConstraint("delta BETWEEN -50 AND 50", name="ck_customer_trust_events_delta"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))
    delta: Mapped[int] = mapped_column(Integer)
    reason_code: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    title: Mapped[str] = mapped_column(String(120))
    payment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), nullable=True)
    actor: Mapped[str] = mapped_column(String(128))
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # When the event stops counting; NULL = never.
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reversed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reversed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    reversal_note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaymentReviewMessage(Base):
    """Every staff copy of a payment review card, including photo captions."""

    __tablename__ = "payment_review_messages"

    bot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payment_id: Mapped[int] = mapped_column(
        ForeignKey("payments.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text)
    is_photo: Mapped[bool] = mapped_column(Boolean, default=False)
    # The card's rich message as JSON, so a decision edits it as rich; NULL for an HTML card.
    rich: Mapped[str | None] = mapped_column(Text, nullable=True)


class SettlementStatus(str, Enum):
    """Lifecycle of an external settlement attempt (PSP / card-auto)."""

    CREATED = "created"
    AWAITING = "awaiting"
    SETTLING = "settling"  # claimed for approve; not terminal
    SETTLED = "settled"
    FAILED = "failed"
    EXPIRED = "expired"


class PaymentSettlement(Base):
    """Additive settlement ledger for PSP and card-auto channels.

    Existing receipt-based methods never touch this table. Settlement success
    always terminates in ``approve_payment`` (fail-closed, amount-matched).
    """

    __tablename__ = "payment_settlements"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_payment_settlements_idempotency"),
        Index("ix_payment_settlements_external_ref", "provider", "external_ref"),
        # One open attempt per payment+channel (race-safe create).
        Index(
            "uq_payment_settlements_active_payment_channel",
            "payment_id",
            "channel",
            unique=True,
            postgresql_where=text("status IN ('created','awaiting','settling')"),
        ),
        # Duplicate provider events within a tenant.
        Index(
            "uq_payment_settlements_tenant_ext_ref",
            "channel",
            "provider",
            "tenant_key",
            "external_ref",
            unique=True,
            postgresql_where=text("external_ref IS NOT NULL AND status IN ('settling','settled')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"), index=True)
    # NULL = platform shop; set for reseller tenant isolation on webhooks/matching.
    shop_owner_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # 0 = platform; else reseller user id — for UNIQUE indexes (NULL-safe).
    tenant_key: Mapped[int] = mapped_column(Integer, default=0, index=True)
    channel: Mapped[str] = mapped_column(String(32), index=True)  # psp | card_auto | bbc | cardpay
    provider: Mapped[str] = mapped_column(String(32), index=True)  # mock | zarinpal | sunpay | generic | bezanbecard | cardpay
    # PSP channel: which of the shop's API gateways (``psp_gateways`` setting) issued the checkout;
    # NULL = created before several gateways existed (the single configured gateway).
    gateway_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default=SettlementStatus.CREATED.value, index=True
    )
    amount: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="IRT")
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    external_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # One-time token for mock checkout settle (never a substitute for real PSP verify).
    checkout_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    checkout_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provider_payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    settled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set by the one caller that sends the delivery of a settled payment (claim, then send).
    notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the PSP poller may re-verify this row next; NULL = not checked yet (due now).
    next_check_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    payment: Mapped["Payment"] = relationship(back_populates="settlements")


class OldServiceLink(Base):
    """The id a moved service had in its old bot's own subscription links (``https://old-bot/sub/<id>``)."""

    __tablename__ = "old_service_links"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)  # in lower case
    service_id: Mapped[int] = mapped_column(ForeignKey("user_services.id", ondelete="CASCADE"), index=True)


class UserService(Base):
    __tablename__ = "user_services"
    __table_args__ = (
        Index("ix_user_services_pg_username_lower", text("lower(pg_username)")),
        # A panel user can be imported into «سرویس‌های من» by one customer only.
        Index(
            "uq_user_services_imported_pg_user", "pg_user_id", unique=True,
            postgresql_where=text("remark = 'imported'"),
        ),
        # New services waiting for the first-use check; the check stamps the row, so it leaves the index.
        Index("ix_user_services_panel_checked_at", "panel_checked_at"),
        Index("ix_user_services_quota_expire_at", "quota_expire_at"),
        Index(
            "ix_user_services_volume_exhausted", "volume_exhausted_at",
            postgresql_where=text("volume_exhausted_at IS NOT NULL"),
        ),
        Index(
            "ix_user_services_panel_missing", "shop_id",
            postgresql_where=text("panel_missing_at IS NOT NULL"),
        ),
        Index(
            "ix_user_services_cleanup_error", "shop_id",
            postgresql_where=text("cleanup_error IS NOT NULL"),
        ),
        Index(
            "ix_user_services_first_use_pending", "created_at",
            postgresql_where=text("first_use_checked_at IS NULL"),
        ),
        # Services still watched for their first connection, least recently checked first.
        Index(
            "ix_user_services_first_connect_watch", text("on_hold_seen_at NULLS FIRST"), "id",
            postgresql_where=text("first_connect_done_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("plans.id"), nullable=True, index=True)
    # Phase 1E — nullable; shop tenant via BotUser.reseller_id until set.
    owner_principal_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("org_principals.id"), nullable=True, index=True
    )
    pg_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    pg_username: Mapped[str] = mapped_column(String(128))
    # The customer's own label for the service; the panel username never changes. Cleared on transfer.
    display_name: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # The customer turned off this service's low-volume and low-time alerts. Cleared on transfer.
    alerts_muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    cancellation_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    is_cancelled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    subscription_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    subscription_token: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    remark: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    notified_expire: Mapped[bool] = mapped_column(Boolean, default=False)
    notified_traffic: Mapped[bool] = mapped_column(Boolean, default=False)
    # Cached live PG quota for users-list (modal reads PG; list must not fan-out).
    # When quota_synced_at is set: prefer these over plan/created_at approximations.
    # quota_expire_at None + synced ⇒ unlimited time; quota_data_limit_bytes 0 + synced ⇒ unlimited volume.
    quota_expire_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    quota_data_limit_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    quota_synced_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    quota_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Panel usage (and lifetime usage) when the last renewal opened the current period;
    # display and alerts subtract it (service_period). NULL = the raw numbers are the period.
    period_used_baseline_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    period_lifetime_baseline_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    renew_nudge_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set when the first-use check ran for this service, whether or not a message was sent.
    first_use_checked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Shop that sold the service (NULL = platform), written when the service is created.
    # A service whose shop could not be derived when this column was introduced keeps
    # shop_needs_review and is hidden from every shop until the owner assigns it.
    shop_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    shop_needs_review: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), index=True
    )
    # Expired / volume-finished service cleanup (see service_cleanup.py).
    cleanup_exempt: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # A staff-set date before which the service is not deleted, whatever the policy says.
    cleanup_hold_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Highest warning stage already sent for the current expiry (0 = none); reset by a renewal.
    cleanup_warn_stage: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # When the last warning stage was queued; the deletion waits a while after it.
    cleanup_warned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Same for the volume-finished rule, which has its own warnings.
    cleanup_volume_warn_stage: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Lease taken before the delete call; a lease that never finished means the outcome is unknown.
    cleanup_claimed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why the cleanup could not handle the service on its last try (service_cleanup_report codes); NULL = no failure.
    cleanup_error: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    cleanup_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the panel first reported the volume as finished (status «limited»); cleared when it is not.
    volume_exhausted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set when the panel confirmed (HTTP 404 on the user lookup) that this service's panel user is gone.
    panel_missing_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Last time the presence scan looked this service up; the scan takes the oldest first.
    panel_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Connection and usage of the current period, cached by the activity sweep (service_activity.py)
    # so audiences can pick customers without a panel call per row. Ignored once older than its freshness window.
    activity_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activity_online_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activity_used_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 0 = unlimited volume.
    activity_limit_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # First-connection watch (first_connect.py): last time the service was seen waiting for its first
    # connection, when the panel first showed it connected, and when the watch ended for it.
    on_hold_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_connect_done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    owner: Mapped["BotUser"] = relationship(
        back_populates="services", foreign_keys=[bot_user_id]
    )
    plan: Mapped[Optional["Plan"]] = relationship()


class NotifyBotHandoff(Base):
    """A notice the notification bot sent without its buttons, waiting to be reopened in the main bot.

    The notification bot handles no taps, so it shows a «باز کردن در ربات اصلی» link carrying
    ``token``; opening it in the main bot sends ``text`` again with ``markup`` (the original buttons),
    to a chat in ``recipients`` only, until ``expires_at``.
    """

    __tablename__ = "notify_bot_handoffs"
    __table_args__ = (Index("ix_notify_bot_handoffs_expires_at", "expires_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(32), unique=True)
    text: Mapped[str] = mapped_column(Text)
    markup: Mapped[str] = mapped_column(Text)
    # JSON list of the chat ids the notice went to.
    recipients: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OwnerTelegramLink(Base):
    """A one-time link that binds a shop owner's real Telegram account to the shop.

    A shop granted to an existing PasarGuard admin starts on an internal (negative) Telegram id.
    The platform owner issues a link; opening it in the main bot moves the shop owner's account to
    the opener's Telegram id. Only ``token_hash`` (SHA-256) is stored; at most one live link per shop.
    """

    __tablename__ = "owner_telegram_links"
    __table_args__ = (Index("ix_owner_telegram_links_expires_at", "expires_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PgAdminOwnerAccount(Base):
    """The real Telegram account bound to an existing PasarGuard admin's shop (``owner_telegram_link``).

    A revoked shop loses its profile but keeps its owner row; a later grant to the same PasarGuard admin
    finds that row here (the row no longer has the internal Telegram id it was first found by).
    """

    __tablename__ = "pg_admin_owner_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Lower-cased PasarGuard admin username.
    pg_username: Mapped[str] = mapped_column(String(128), unique=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), unique=True)
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CustomerNotice(Base):
    """A message telling a customer what staff did to their service, sent by a throttled worker.

    ``pending`` -> ``sending`` (claimed before the network call) -> ``sent`` / ``skipped`` /
    ``failed``. A row left ``sending`` by a crash becomes ``review``: Telegram may have accepted
    it, so it is never sent again.
    """

    __tablename__ = "customer_notices"
    __table_args__ = (Index("ix_customer_notices_status_due", "status", "next_attempt_at", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    bot_user_id: Mapped[int] = mapped_column(Integer)
    telegram_id: Mapped[int] = mapped_column(BigInteger)
    # The service the notice is about, when it has one (lets the message carry a renew button).
    service_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(32))
    service_name: Mapped[str] = mapped_column(String(128), default="", server_default="")
    reason: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    attempted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BotUserShop(Base):
    """A person is a customer of a shop (shop_id NULL = the platform).

    One person can buy from several shops; BotUser.reseller_id only records the
    shop that attributed them first. Rows are written idempotently on first contact
    with a bot and whenever an order or a service is created.
    """

    __tablename__ = "bot_user_shops"
    __table_args__ = (
        Index(
            "uq_bot_user_shops_shop", "bot_user_id", "shop_id", unique=True,
            postgresql_where=text("shop_id IS NOT NULL"),
        ),
        Index(
            "uq_bot_user_shops_platform", "bot_user_id", unique=True,
            postgresql_where=text("shop_id IS NULL"),
        ),
        Index("ix_bot_user_shops_shop_user", "shop_id", "bot_user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Blocked in this shop only; the account-wide ``BotUser.is_blocked`` stays the owner's.
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    blocked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    blocked_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # This shop's private note and risk tag; the platform's own stay on ``BotUser``.
    staff_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    color_tag: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)


class ServiceImportAttempt(Base):
    """One try to add an existing service by its subscription link (rate limit and audit).

    Only a hash of the token is kept; the link itself is a bearer secret.
    """

    __tablename__ = "service_import_attempts"
    __table_args__ = (Index("ix_service_import_attempts_user_time", "bot_user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(24))
    # Operator-facing cause of a refusal (service_import.Reason); never shown to customers.
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ServiceImportRequest(Base):
    """A customer's request to add an existing service while admin approval is on.

    The subscription token is never stored: approval re-reads the panel user and derives the
    link from the panel's own record.
    """

    __tablename__ = "service_import_requests"
    __table_args__ = (
        Index(
            "uq_service_import_requests_open",
            "bot_user_id",
            "panel_user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_service_import_requests_shop_status", "shop_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    # Owning shop (None = the platform's own customers); fixed when the request is made.
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    panel_user_id: Mapped[int] = mapped_column(Integer)
    panel_username: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PanelAlertState(Base):
    """Last state of a panel alert that is pushed to Telegram, so each change is announced once.

    ``scope_key`` is ``platform`` or ``shop:<id>``; ``alert`` is the kind of alert.
    """

    __tablename__ = "panel_alert_states"
    __table_args__ = (Index("uq_panel_alert_states_scope_alert", "scope_key", "alert", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope_key: Mapped[str] = mapped_column(String(32))
    alert: Mapped[str] = mapped_column(String(32))
    active: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    last_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    fingerprint: Mapped[str] = mapped_column(String(64), default="", server_default="")
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PgLinkHealthState(Base):
    """Single platform row: last known PasarGuard link-health summary across restarts."""

    __tablename__ = "pg_link_health_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pause_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    kind_totals_24h: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False,
    )


class VolumeHold(Base):
    """Volume a shop gives a customer, from just before the panel call until a count has seen it.

    Two concurrent sales cannot both fit into the same free volume. A hold whose panel outcome is
    unknown simply expires; the next counts of the panel have the volume if it was given.
    """

    __tablename__ = "volume_holds"
    __table_args__ = (Index("ix_volume_holds_shop_expires", "shop_id", "expires_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(Integer)
    hold_key: Mapped[str] = mapped_column(String(96), unique=True)
    bytes: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The panel has the volume: it stays counted here until a count that began later has seen it there.
    granted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BotChatMessage(Base):
    """A message the bot may delete later to keep a private chat tidy (see ``app.bot.chat_cleanup``).

    Kept in the database so a restart does not forget what is still on screen. Telegram lets a
    bot delete a message only for 48 hours, so older rows are useless and purged.
    """

    __tablename__ = "bot_chat_messages"
    __table_args__ = (
        UniqueConstraint("bot_id", "chat_id", "message_id", name="uq_bot_chat_messages_message"),
        Index("ix_bot_chat_messages_sent_at", "sent_at"),
        Index("ix_bot_chat_messages_replace", "bot_id", "replace_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_id: Mapped[int] = mapped_column(BigInteger)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    # "throwaway" (panels, prompts, notices, taps), "home" (a message carrying the main menu) or
    # "notice" (a system alert that the next alert with the same ``replace_key`` replaces).
    kind: Mapped[str] = mapped_column(String(16))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    replace_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class ServiceAutomation(Base):
    """Per-service wallet consent; deleted catalog choices become NULL."""

    __tablename__ = "service_automations"

    service_id: Mapped[int] = mapped_column(
        ForeignKey("user_services.id", ondelete="CASCADE"), primary_key=True
    )
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    renew_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    renew_plan_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("plans.id", ondelete="SET NULL"), nullable=True
    )
    duration_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    duration_pack_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("service_addon_packs.id", ondelete="SET NULL"), nullable=True
    )
    volume_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    volume_pack_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("service_addon_packs.id", ondelete="SET NULL"), nullable=True
    )
    renew_notice: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    duration_notice: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    volume_notice: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Persist the order with the debit so a restart cannot buy the same cycle again.
    pending_order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    pending_action: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    lock_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set once when the customer is offered automatic renewal (auto_renew_offer); never offered again.
    renew_offered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceFreeze(Base):
    """A customer's pause of one service: ``pausing`` -> ``frozen`` -> ``resuming`` -> ``done``.

    ``closed`` ends a freeze whose service was cancelled or removed meanwhile (never re-enabled).

    The time left is saved before the panel is told to disable the user, and the target expiry is
    saved before the resume call, so a retry after a timeout reuses the same numbers. At most one
    open freeze per service (partial unique index).
    """

    __tablename__ = "service_freezes"
    __table_args__ = (
        Index("ix_service_freezes_status_resume_by", "status", "resume_by"),
        Index("ix_service_freezes_service_created", "service_id", "created_at"),
        Index(
            "uq_service_freezes_open",
            "service_id",
            unique=True,
            postgresql_where=text("status IN ('pausing', 'frozen', 'resuming')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("user_services.id", ondelete="CASCADE"))
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    status: Mapped[str] = mapped_column(String(16), default="pausing", server_default="pausing")
    remaining_seconds: Mapped[int] = mapped_column(Integer)
    # The panel expiry when the service was paused: a change staff make while it is frozen is kept.
    frozen_expire: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    resume_by: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    target_expire: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    resumed_by: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    resumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ServiceHold(Base):
    """Staff turned one service off: ``applying`` -> ``disabling`` -> ``held`` -> ``releasing`` -> ``enabling`` -> ``released``.

    ``closed`` ends a hold whose service was removed meanwhile (nothing is turned back on).

    Like a freeze, the time left is saved before the panel disables the user and the target
    expiry is saved before release writes it, so a retry reuses the same numbers.
    ``restore_status`` is what release puts back (``active``, ``on_hold``, or NULL to leave it
    off); ``remaining_seconds`` NULL means release does not touch the expiry. At most one open
    hold per service (partial unique index).
    """

    __tablename__ = "service_holds"
    __table_args__ = (
        Index("ix_service_holds_status_id", "status", "id"),
        Index("ix_service_holds_pg_user", "pg_user_id"),
        Index("ix_service_holds_shop_status", "shop_id", "status"),
        Index(
            "uq_service_holds_open",
            "service_id",
            unique=True,
            postgresql_where=text("status IN ('applying', 'disabling', 'held', 'releasing', 'enabling')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("user_services.id", ondelete="CASCADE"))
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    pg_user_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default="applying", server_default="applying")
    reason: Mapped[str] = mapped_column(String(255))
    actor: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Who may release it: 0 for the platform owner, else the shop whose staff placed it.
    placed_by_shop_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    remaining_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The panel expiry when the time was saved: a change staff make on the panel meanwhile is kept.
    frozen_expire: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    # When the time was read; a disable that lands later does not give back the time used meanwhile.
    captured_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    restore_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    target_expire: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    released_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceEmergency(Base):
    """A customer's request for a little free traffic and time on a service that ran out.

    ``pending`` -> ``applying`` -> ``applied``, or ``rejected``; ``review`` when the panel's answer
    was lost. The absolute targets (expiry and data limit) are saved before the panel call, so a
    retry writes the same numbers and never adds the gift twice. At most one open request per
    service (partial unique index).
    """

    __tablename__ = "service_emergencies"
    __table_args__ = (
        Index("ix_service_emergencies_shop_status", "shop_id", "status", "id"),
        Index("ix_service_emergencies_service_created", "service_id", "created_at"),
        Index("ix_service_emergencies_applied_at", "applied_at"),
        Index(
            "uq_service_emergencies_open",
            "service_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'applying', 'review')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("user_services.id", ondelete="CASCADE"))
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    gb: Mapped[int] = mapped_column(Integer)
    hours: Mapped[int] = mapped_column(Integer)
    # Unix seconds and bytes written to the panel; saved before the call.
    target_expire: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    target_data_limit: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    lock_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceTransfer(Base):
    """A one-time link that hands a service to another customer of the same shop.

    ``open`` -> ``accepted`` / ``cancelled`` / ``expired``. Only the SHA-256 of the token is kept.
    At most one open transfer per service (partial unique index).
    """

    __tablename__ = "service_transfers"
    __table_args__ = (
        Index("uq_service_transfers_token", "token_hash", unique=True),
        Index("ix_service_transfers_service_created", "service_id", "created_at"),
        Index("ix_service_transfers_rotation_pending", "id", postgresql_where=text("link_rotation_pending")),
        Index(
            "uq_service_transfers_open",
            "service_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("user_services.id", ondelete="CASCADE"))
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    from_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    to_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set with the acceptance when the shop rotates links; cleared once the panel did it (job retries).
    link_rotation_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ServiceLinkReset(Base):
    """A customer's own change of a service's subscription link.

    ``pending`` -> ``done`` / ``failed``, or ``unknown`` when the panel's answer was lost; the job then
    asks the panel whether the old link still opens and never revokes again. Only the SHA-256 of the old
    token is kept, as a record of which link was changed. At most one open change per service (partial unique index).
    """

    __tablename__ = "service_link_resets"
    __table_args__ = (
        Index("ix_service_link_resets_service_created", "service_id", "created_at"),
        Index("ix_service_link_resets_open_id", "id", postgresql_where=text("status IN ('pending', 'unknown')")),
        Index(
            "uq_service_link_resets_open",
            "service_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'unknown')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("user_services.id", ondelete="CASCADE"))
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    pg_user_id: Mapped[int] = mapped_column(Integer)
    old_token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceReservation(Base):
    """A plan the customer paid for now, applied once to the service when its time or volume runs out.

    ``reserved`` (money held) -> ``activating`` (moved into a paid renewal order) -> ``done`` /
    ``failed`` (the order was refunded by delivery recovery); ``reserved`` -> ``cancelled`` (refunded
    to the payer's wallet). ``terms`` are the frozen renewal terms written to the order. At most one
    open reservation per service (partial unique index). ``service_id`` and ``plan_id`` survive a
    deleted row as NULL so the money record stays and the job can refund it.
    """

    __tablename__ = "service_reservations"
    __table_args__ = (
        Index(
            "uq_service_reservations_open",
            "service_id",
            unique=True,
            postgresql_where=text("status IN ('reserved', 'activating')"),
        ),
        Index("ix_service_reservations_open_id", "id", postgresql_where=text("status IN ('reserved', 'activating')")),
        Index("ix_service_reservations_shop_id", "shop_id", "id"),
        Index("ix_service_reservations_user_id", "user_id"),
        CheckConstraint("amount >= 0", name="ck_service_reservations_amount"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user_services.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("plans.id", ondelete="SET NULL"), nullable=True)
    plan_name: Mapped[str] = mapped_column(String(128))
    # What was paid, after the code; discount_code is held until the order exists (service_reservation_discounts).
    amount: Mapped[int] = mapped_column(Integer)
    discount_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    discount_amount: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    terms: Mapped[str] = mapped_column(Text)
    other_category: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(16), default="reserved", server_default="reserved")
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"), nullable=True)
    # The last reminder sent for this reservation, so a period is reminded once.
    notice: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    closed_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    activated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    # Shop that owns this ticket (None = platform main bot). Same pattern as Order.reseller_id.
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # Phase 1E — nullable; NULL ≠ global. Prefer over reseller_id when set.
    owner_principal_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("org_principals.id"), nullable=True, index=True
    )
    subject: Mapped[str] = mapped_column(String(255))
    # The desk's category the customer chose; NULL when none (a deleted category leaves NULL).
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("ticket_categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(32), default=TicketStatus.OPEN.value, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # Staff were reminded of this unanswered ticket at this time (once per customer message).
    reminded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # The newest visible message the customer has opened the thread on; a staff answer after it is unread.
    customer_seen_message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    messages: Mapped[list["TicketMessage"]] = relationship(back_populates="ticket")


class TicketMessage(Base):
    __tablename__ = "ticket_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    sender_id: Mapped[int] = mapped_column(BigInteger)
    is_staff: Mapped[bool] = mapped_column(Boolean, default=False)
    # A staff note on the ticket: never shown or sent to the customer, never changes the status.
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    body: Mapped[str] = mapped_column(Text)
    # A customer's photo or file, kept as the Telegram file id of the desk's own bot (the file is never stored here).
    attachment_file_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    attachment_kind: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    attachment_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    attachment_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # A staff answer's Telegram-formatted text; ``body`` stays the plain text every other view shows.
    body_html: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The answer's message in the customer's chat, so a fresh answer can be taken back.
    customer_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    ticket: Mapped["Ticket"] = relationship(back_populates="messages")


class TicketCategory(Base):
    """A desk's ticket category, chosen by the customer when opening a ticket; ``shop_id`` NULL is the platform."""

    __tablename__ = "ticket_categories"
    __table_args__ = (Index("ix_ticket_categories_shop", "shop_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TicketCannedReply(Base):
    """A desk's ready-made support answer; ``shop_id`` NULL is the platform desk."""

    __tablename__ = "ticket_canned_replies"
    __table_args__ = (Index("ix_ticket_canned_replies_shop", "shop_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(40))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PanelTicket(Base):
    """Web-panel support thread: reseller / pg_staff → platform admin (owner)."""

    __tablename__ = "panel_tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    subject: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(
        String(32), default=PanelTicketStatus.OPEN.value, index=True
    )
    priority: Mapped[str] = mapped_column(
        String(32), default=PanelTicketPriority.NORMAL.value, index=True
    )
    # opener_role: "reseller" | "pg_staff"
    opener_role: Mapped[str] = mapped_column(String(32), index=True)
    opener_reseller_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    opener_pg_staff_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("pg_staff_access.id"), nullable=True, index=True
    )
    opener_label: Mapped[str] = mapped_column(String(128), default="")
    # True when owner replied and opener has not viewed since
    answered_unread: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # True when opener created/replied and owner has not viewed since
    owner_unread: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    messages: Mapped[list["PanelTicketMessage"]] = relationship(
        back_populates="ticket", order_by="PanelTicketMessage.id"
    )


class PanelTicketMessage(Base):
    __tablename__ = "panel_ticket_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("panel_tickets.id"), index=True)
    # sender_role: "admin" | "reseller" | "pg_staff"
    sender_role: Mapped[str] = mapped_column(String(32))
    sender_label: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    attachment_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    attachment_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    attachment_mime: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    ticket: Mapped["PanelTicket"] = relationship(back_populates="messages")


class DiscountCode(Base):
    __tablename__ = "discount_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    percent: Mapped[int] = mapped_column(Integer, default=0)
    max_uses: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class MessageButtonPreset(Base):
    """A saved set of buttons staff put under broadcasts and direct messages; one shop's own (0 = platform)."""

    __tablename__ = "message_button_presets"
    __table_args__ = (UniqueConstraint("shop_key", "name", name="uq_message_button_presets_shop_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer, default=0, server_default="0", index=True)
    name: Mapped[str] = mapped_column(String(40))
    buttons: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MessageTextPreset(Base):
    """A ready text staff put into a message to customers; one shop's own (0 = platform)."""

    __tablename__ = "message_text_presets"
    __table_args__ = (UniqueConstraint("shop_key", "name", name="uq_message_text_presets_shop_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    name: Mapped[str] = mapped_column(String(40))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BroadcastLog(Base):
    __tablename__ = "broadcast_logs"
    __table_args__ = (
        Index("ix_broadcast_logs_shop_id", "shop_id"),
        Index(
            "uq_broadcast_logs_request_key",
            "request_key",
            unique=True,
            postgresql_where=text("request_key IS NOT NULL"),
        ),
        Index(
            "uq_broadcast_logs_retry_of_id",
            "retry_of_id",
            unique=True,
            postgresql_where=text("retry_of_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # None = platform/owner broadcast; a shop id never shares history or audience with another shop.
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    audience: Mapped[str] = mapped_column(String(32), default="all")
    # Segment, filters and reference time as broadcast_audience.AudienceSpec JSON; NULL on rows queued before
    # filters existed, which keep their ``audience`` key.
    audience_spec: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text)
    # ``text`` is Telegram HTML; off on a shop's rows written before shops could use tags (sent as typed).
    is_html: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Buttons under the message, as message_buttons.dump_buttons wrote them; validated again before sending.
    buttons: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    ok_count: Mapped[int] = mapped_column(Integer, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Durable send state: rows written before the queue existed keep status "done".
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="done", index=True)
    cursor_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # The user a message is being sent to; left set after a crash, the outcome is then unknown.
    inflight_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    review_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lock_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Client nonce scoped by the service (``shop-<id>-<nonce>``); unique when set.
    request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # A resend to the recipients this broadcast did not reach: it only goes to people with a broadcast_failures row
    # of that broadcast (none once it is deleted). A plain id, so deleting the original never widens the resend;
    # unique, so one broadcast is resent at most once.
    retry_of_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The resend also goes to recipients whose outcome was unknown (they may get the message twice).
    retry_unknown: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Scheduled send time (UTC); the worker leaves the broadcast queued until then and recounts its audience
    # when sending starts. NULL = send as soon as possible.
    send_after: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Optional photo or video (broadcast_media): the sending bot's file id once known, else a stored web upload.
    media_kind: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    media_file_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    media_file: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Screen and plan buttons go out as links that open the bot (share_links), so they survive a forward.
    share_buttons: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class ShopChannel(Base):
    """A Telegram channel where one tenant's bot is an admin (``shop_key`` 0 = the platform bot).

    The row is created when the bot is promoted in the channel; a channel promoted by someone who is not the
    tenant's staff waits for staff approval. ``can_post`` / ``can_edit`` are the bot's rights as last read from
    Telegram; ``auto_buttons`` (message_buttons JSON) go under every new post when ``auto_enabled``.
    """

    __tablename__ = "shop_channels"
    __table_args__ = (UniqueConstraint("shop_key", "chat_id", name="uq_shop_channels_shop_chat"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer, default=0, server_default="0", index=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(128), default="")
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    can_post: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    can_edit: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    added_by_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    auto_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    auto_buttons: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # "link": buttons are links that survive a forward; "tap": buttons count every tap, then open the bot.
    button_mode: Mapped[str] = mapped_column(String(8), default="link", server_default="link")
    # Text of the short message that carries a forwarded post's buttons; empty means the default.
    buttons_caption: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ChannelPost(Base):
    """A channel post that carries a tenant's buttons: published by the bot, an existing post given buttons, or a new
    post that got the channel's automatic buttons.

    A post is claimed by its insert (unique ``request_key``, or unique channel and message), so a repeated submit
    or a redelivered update never sends or edits twice. ``token`` marks the post's links, so a visit to the bot
    from them is counted for this post (channel_post_visits).
    """

    __tablename__ = "channel_posts"
    __table_args__ = (
        Index("ix_channel_posts_shop_key_id", "shop_key", "id"),
        Index(
            "uq_channel_posts_message",
            "channel_id",
            "message_id",
            unique=True,
            postgresql_where=text("message_id IS NOT NULL"),
        ),
        Index(
            "uq_channel_posts_request_key",
            "request_key",
            unique=True,
            postgresql_where=text("request_key IS NOT NULL"),
        ),
        Index("ix_channel_posts_due", "send_after", postgresql_where=text("status = 'scheduled'")),
        Index("ix_channel_posts_delete_due", "delete_after", postgresql_where=text("delete_after IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    channel_id: Mapped[int] = mapped_column(ForeignKey("shop_channels.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="published")
    message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    token: Mapped[str] = mapped_column(String(16), unique=True)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    media_kind: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    # A scheduled post keeps its media until it is sent: the bot's file id, or a stored web upload.
    media_file_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    media_file: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    buttons: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The channel's button mode when the buttons were last put under the post ("link" or "tap").
    button_mode: Mapped[str] = mapped_column(String(8), default="link", server_default="link")
    taps: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    send_after: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # A post sent by forwarding the staff member's own message in the bot chat (it keeps their premium emoji).
    source_chat_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    source_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    # The message that carries the buttons when it is not the post itself (a forward Telegram would not edit).
    buttons_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    # Publishing options, kept so a scheduled post goes out with them: no notification, no forwarding or saving,
    # and how a link preview shows ("show", "off" or "above" the text).
    silent: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    protect_content: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    link_preview: Mapped[str] = mapped_column(String(8), default="show", server_default="show")
    # When the bot removes its own post from the channel; cleared once the removal is claimed.
    delete_after: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(16), default="sending", server_default="sending")
    error: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ChannelPostDraft(Base):
    """A post staff saved to publish later, in any of the tenant's channels: text, optional media, buttons."""

    __tablename__ = "channel_post_drafts"
    __table_args__ = (Index("ix_channel_post_drafts_shop_key_id", "shop_key", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    title: Mapped[str] = mapped_column(String(64), default="", server_default="")
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    media_kind: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    media_file_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    buttons: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChannelPostVisit(Base):
    """One person who opened the bot from a channel post's buttons (once per post and person)."""

    __tablename__ = "channel_post_visits"
    __table_args__ = (UniqueConstraint("post_id", "bot_user_id", name="uq_channel_post_visits_person"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("channel_posts.id", ondelete="CASCADE"))
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), index=True)
    # The person first reached the bot after the post went out.
    is_new: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    visited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChannelPostTap(Base):
    """One person who tapped a button of a post in «tap» mode (once per post and person; ``taps`` counts all)."""

    __tablename__ = "channel_post_taps"
    __table_args__ = (UniqueConstraint("post_id", "telegram_id", name="uq_channel_post_taps_person"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("channel_posts.id", ondelete="CASCADE"))
    telegram_id: Mapped[int] = mapped_column(BigInteger)
    tapped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BroadcastFailure(Base):
    """A recipient a broadcast did not reach, or reached with an unknown outcome, and the kind of reason."""

    __tablename__ = "broadcast_failures"
    __table_args__ = (UniqueConstraint("broadcast_id", "bot_user_id", name="uq_broadcast_failures_recipient"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    broadcast_id: Mapped[int] = mapped_column(ForeignKey("broadcast_logs.id", ondelete="CASCADE"))
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), index=True)
    # broadcast_failures.FAILURE_KINDS key; Telegram's own error text is never stored or shown.
    kind: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BroadcastMessage(Base):
    """One delivered group message in one chat, kept while Telegram still lets the bot delete it (broadcast_changes)."""

    __tablename__ = "broadcast_messages"

    broadcast_id: Mapped[int] = mapped_column(ForeignKey("broadcast_logs.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), primary_key=True, index=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class BroadcastChange(Base):
    """Deleting or editing one sent group message in its chats: progress, lease and outcome (broadcast_changes)."""

    __tablename__ = "broadcast_changes"
    __table_args__ = (
        Index("uq_broadcast_changes_open", "broadcast_id", unique=True, postgresql_where=text("status = 'open'")),
        Index("ix_broadcast_changes_broadcast_id", "broadcast_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    broadcast_id: Mapped[int] = mapped_column(ForeignKey("broadcast_logs.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))
    # The new text of an edit, as Telegram HTML.
    text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(8), default="open", server_default="open")
    total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ok_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    fail_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cursor_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lock_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class BroadcastUnreachable(Base):
    """A person one tenant's bot cannot message (blocked it, deleted the account or never started it).

    Group messages skip them; their next /start in that bot removes the row.
    """

    __tablename__ = "broadcast_unreachable"

    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), primary_key=True)
    shop_key: Mapped[int] = mapped_column(Integer, primary_key=True)  # 0 = platform
    reason: Mapped[str] = mapped_column(String(24))
    marked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResellerProfile(Base):
    __tablename__ = "reseller_profiles"
    __table_args__ = (
        Index("ix_reseller_profiles_access_pending", "id", postgresql_where=text("billing_access_pending")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), unique=True)
    can_approve_receipts: Mapped[bool] = mapped_column(Boolean, default=False)
    pg_admin_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Fernet ciphertext of the PasarGuard admin password (shop ops must use this, not owner).
    pg_admin_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Fernet ciphertext of a PasarGuard admin API key (X-Api-Key). Preferred over password when set.
    pg_api_key_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pg_role_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    share_pg_panel_url: Mapped[bool] = mapped_column(Boolean, default=False)
    # Off: no PasarGuard pages, actions or login for this shop (see pg_panel_access).
    allow_pg_panel_access: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    # Off: the shop never gets its PasarGuard password; it works through this panel and the bot only.
    pg_login_allowed: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    # New PasarGuard password saved before the panel call that sets it, so a retry
    # after an unknown outcome sends the same secret (Fernet ciphertext).
    pg_password_rotation_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # A level-2 shop's PAYG price list, set by its level-1 parent (child_pricing).
    child_plan_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # When panel reconciliation took this shop's baseline; a shop with no users still has one.
    payg_baseline_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    web_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, unique=True)
    web_password_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Unified feature permissions (web + bot must stay identical)
    web_permissions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # CSV
    bot_permissions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # CSV — mirrored
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("reseller_plans.id"), nullable=True)
    plan: Mapped[Optional["ResellerPlan"]] = relationship()
    setup_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True, index=True)
    setup_token_expires: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    setup_completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    bot_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # SHA-256 hex of plaintext token for unique lookup without storing/searching ciphertext
    bot_token_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True, index=True)
    bot_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    bot_telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True, index=True)
    # Extra Telegram IDs that get reseller panel on THIS shop's dedicated bot only
    bot_admin_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # CSV
    # Random public key in this shop's Mini App address; the shop bot's token still signs every request.
    miniapp_key: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # --- Unified Billing (PAYG vs fixed package type) ---
    billing_mode: Mapped[str] = mapped_column(String(16), default="fixed")  # fixed | payg
    billing_balance: Mapped[int] = mapped_column(Integer, default=0)  # mirror of shop wallet (payg)
    billing_watermark_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    billing_low_warned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Deepest low-balance level already announced (toman); NULL while above every level.
    billing_low_warned_level: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Fewest hours of balance left already announced (``payg_runway``); NULL while it lasts longer.
    billing_warned_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Last billing problem announced to the owner (see billing_alerts.TickIssue); NULL when healthy.
    billing_tick_issue: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # PAYG empty-balance suspension (admin + users cut until topup)
    billing_suspended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    billing_suspended_user_ids: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )  # JSON list of PG user ids disabled by suspend
    # The panel has not confirmed every step of the last suspension or of its end.
    billing_access_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Why the shop is suspended (``payg_cap_state.CUT_BY_CAP``); NULL for an empty wallet.
    billing_suspend_reason: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # The cap the representative chose for its own usage, and what was used since (``payg_usage_cap``).
    usage_cap_gb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    usage_cap_used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    # The panel counter at the last count; NULL until the first run after the cap was set.
    usage_cap_counter_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    usage_cap_warned: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # After True: shop wallet is SoT; billing_balance is kept as a mirror
    payg_wallet_linked: Mapped[bool] = mapped_column(Boolean, default=False)
    capacity_warned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When False, allocated UserService volume cannot exceed PgAdminSubscription ceiling.
    # Migration default True keeps existing shops open; new profiles set False in code.
    allow_volume_oversell: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("true")
    )
    # This level-1 shop could create sub-representatives before its package alone decided it, and keeps that until
    # the package changes. NULL: not decided yet (``representative_creation_rights``); it counts as off.
    can_create_children: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True, default=False, server_default=text("false")
    )
    # A sub-representative whose volume is a share of its parent's package, so it also stops with the
    # parent. Off for the ones made before shares existed; they keep working as they did.
    shares_parent_package: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # The panel login was closed together with the shop or its parent, not by the owner's own switch.
    panel_login_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # What the admin used plus what its customers may still use, at ``committed_counted_at``; NULL: not
    # counted yet (``volume_count``).
    committed_volume_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    committed_counted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Counts that failed in a row and when the last one did; the job tries such a shop less and less often.
    volume_count_failures: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    volume_count_failed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Not used any more; kept for one release so the previous version still starts.
    external_allocated_bytes: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default=text("0")
    )
    external_alloc_synced_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResellerBillingTransaction(Base):
    """Audit ledger for reseller PAYG (topup / usage / adjustment). Money lives on shop wallet."""

    __tablename__ = "reseller_billing_transactions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_reseller_billing_idempotency"),
        Index("ix_reseller_billing_tx_shop_time", "reseller_user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)  # topup | usage | adjustment
    amount: Mapped[int] = mapped_column(Integer)  # +credit / -debit (toman)
    balance_after: Mapped[int] = mapped_column(Integer)
    bytes_delta: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    rate_per_gb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    watermark_after: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(191))
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResellerCharge(Base):
    """One PAYG charge for a change to a shop's panel user (create, renew, volume, reset).

    The row and the wallet debit are committed together before the panel call; the panel
    outcome then settles, refunds or sends it to review. ``panel_target`` keeps the exact
    change so a retry after an unknown outcome repeats it unchanged. Amounts are totals for
    ``quantity`` users; the per-unit fields are for one user.
    """

    __tablename__ = "reseller_charges"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_reseller_charges_idempotency"),
        Index("ix_reseller_charges_shop_request", "shop_id", "request_key"),
        Index("ix_reseller_charges_shop_created", "shop_id", "created_at"),
        Index("ix_reseller_charges_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    plan_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    event: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    # One confirmed change of the shop; a refunded attempt is followed by attempt + 1.
    request_key: Mapped[str] = mapped_column(String(160))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    pg_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    bytes_charged: Mapped[int] = mapped_column(BigInteger, default=0)
    days_charged: Mapped[int] = mapped_column(Integer, default=0)
    user_units: Mapped[int] = mapped_column(Integer, default=0)
    price_per_gb: Mapped[int] = mapped_column(Integer, default=0)
    user_price: Mapped[int] = mapped_column(Integer, default=0)
    is_unlimited: Mapped[bool] = mapped_column(Boolean, default=False)
    amount: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(191))
    panel_target: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # A level-2 shop's charge points at its parent's charge for the same change; both move together.
    linked_charge_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ChildPricePlan(Base):
    """A level-1 shop's PAYG price list for its level-2 shops (never in the owner's catalog).

    Same PAYG fields as ``ResellerPlan`` so ``payg_pricing.rates_from_plan`` reads it;
    always charged at creation.
    """

    __tablename__ = "child_price_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    payg_basis: Mapped[str] = mapped_column(String(16), default="traffic")
    payg_charge_upfront: Mapped[bool] = mapped_column(Boolean, default=True)
    price_per_gb: Mapped[int] = mapped_column(Integer, default=0)
    payg_user_price: Mapped[int] = mapped_column(Integer, default=0)
    payg_user_price_per_30d: Mapped[bool] = mapped_column(Boolean, default=False)
    payg_unlimited_price: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShopCreditAccount(Base):
    """A PAYG shop's credit line: its wallet may go down to ``-limit`` for PAYG charges."""

    __tablename__ = "shop_credit_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), unique=True)
    credit_limit: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    temp_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    temp_limit_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # active | frozen | overdue | blocked; only active lends (see shop_credit.effective_limit).
    status: Mapped[str] = mapped_column(String(16), default="active", server_default=text("'active'"))
    # Highest «credit used» alert already sent (0, 70, 90, 100), claimed atomically.
    alert_level: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Overdue ladder step now in force (credit_statements.LadderStep), 0 when nothing is overdue.
    restriction: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CashbackRule(Base):
    """One cashback rule of a shop (``shop_id`` NULL is the platform shop)."""

    __tablename__ = "cashback_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # percent (basis points, 1000 = 10%) | fixed (toman) | volume | duration (``gift_amount``)
    mode: Mapped[str] = mapped_column(String(16), default="percent")
    percent_bps: Mapped[int] = mapped_column(Integer, default=0)
    fixed_amount: Mapped[int] = mapped_column(Integer, default=0)
    # volume (GB) | duration (days): a gift the customer puts on a service instead of money.
    gift_amount: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_per_order: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    min_order_amount: Mapped[int] = mapped_column(Integer, default=0)
    # CSV of new | renew | addon
    events: Mapped[str] = mapped_column(String(64), default="new,renew,addon")
    plan_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payment_methods: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    first_purchase_only: Mapped[bool] = mapped_column(Boolean, default=False)
    starts_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Per customer and calendar month.
    customer_max_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    customer_max_amount: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    allow_with_discount: Mapped[bool] = mapped_column(Boolean, default=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CashbackGrant(Base):
    """Cashback of one delivered order or approved wallet top-up: pending, then credited to the
    buyer's shop wallet.

    One per order (unique ``order_id``) and one per top-up payment (unique ``payment_id``). The rule's numbers are stored, so a later rule
    edit never changes a grant.
    """

    __tablename__ = "cashback_grants"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_cashback_grant_order"),
        # A wallet top-up earns at most one grant; order grants leave payment_id NULL.
        Index(
            "uq_cashback_grant_payment",
            "payment_id",
            unique=True,
            postgresql_where=text("payment_id IS NOT NULL"),
        ),
        Index("ix_cashback_grants_status_available", "status", "available_at"),
        Index("ix_cashback_grants_shop_user_created", "shop_id", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    # Exactly one of order_id (a delivered purchase) and payment_id (an approved wallet top-up).
    order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    payment_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rule_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    base_amount: Mapped[int] = mapped_column(Integer)
    amount: Mapped[int] = mapped_column(Integer)
    # pending | available | cancelled | reversed
    status: Mapped[str] = mapped_column(String(16), default="pending")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reversed_amount: Mapped[int] = mapped_column(Integer, default=0)
    unrecoverable_amount: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class RewardFollowup(Base):
    """An event (sale, top-up, void, cancellation) whose reward steps have not all finished yet.

    Written in the event's own transaction and deleted when every step succeeded.
    """

    __tablename__ = "reward_followups"
    __table_args__ = (
        UniqueConstraint("kind", "target_id", name="uq_reward_followups_target"),
        Index("ix_reward_followups_next_at", "next_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16))
    # Order, payment or service id, depending on ``kind``.
    target_id: Mapped[int] = mapped_column(Integer)
    refunded: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BotState(Base):
    """One person's current step in a bot conversation, so a restart does not lose it."""

    __tablename__ = "bot_states"
    __table_args__ = (Index("ix_bot_states_updated_at", "updated_at"),)

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    # Encrypted: a step may hold a typed token or password.
    payload: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JobLastRun(Base):
    """When a job with a long interval last finished; frequent restarts must not postpone it forever."""

    __tablename__ = "job_last_runs"

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WebSession(Base):
    """One signed-in browser of the web panel; the signed cookie carries ``sid``."""

    __tablename__ = "web_sessions"
    __table_args__ = (Index("ix_web_sessions_account", "account", "last_seen_at"),)

    sid: Mapped[str] = mapped_column(String(32), primary_key=True)
    # Which login: "admin", "reseller:<user id>", "pg_staff:<id>" or "principal:<web identity id>".
    account: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ip: Mapped[str] = mapped_column(String(64), default="", server_default="")
    user_agent: Mapped[str] = mapped_column(String(200), default="", server_default="")
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WebAccountSecurity(Base):
    """A web login's second step and the moment before which its sessions no longer count."""

    __tablename__ = "web_account_security"

    account: Mapped[str] = mapped_column(String(64), primary_key=True)
    valid_after: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Encrypted. Set while the owner is still confirming the first code; it counts once enabled.
    totp_secret: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    totp_enabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # The newest 30-second step a code was accepted for; a code works once.
    totp_last_step: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    # SHA-256 of each unused recovery code, space separated.
    recovery_hashes: Mapped[str] = mapped_column(Text, default="", server_default="")


class CashbackBudget(Base):
    """Cashback a shop granted in one calendar month, checked atomically against its budget."""

    __tablename__ = "cashback_budgets"
    __table_args__ = (UniqueConstraint("shop_key", "month", name="uq_cashback_budget_month"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # The shop's user id, or 0 for the platform shop.
    shop_key: Mapped[int] = mapped_column(Integer)
    month: Mapped[str] = mapped_column(String(7))
    used: Mapped[int] = mapped_column(Integer, default=0)


class ReferralReward(Base):
    """The referrer's percentage of one delivered purchase by a customer they invited.

    One per order (unique ``order_id``). It waits until the shop's cancellation window has passed,
    then is credited to the referrer's wallet in the same shop; a cancellation or a void inside the
    wait cancels it. The percent is stored, so a later setting change never alters a reward.
    """

    __tablename__ = "referral_rewards"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_referral_reward_order"),
        Index("ix_referral_rewards_status_available", "status", "available_at"),
        Index("ix_referral_rewards_shop_referrer_created", "shop_id", "referrer_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    referrer_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    buyer_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    order_id: Mapped[int] = mapped_column(Integer)
    base_amount: Mapped[int] = mapped_column(Integer)
    percent: Mapped[int] = mapped_column(Integer)
    amount: Mapped[int] = mapped_column(Integer)
    # pending | available | cancelled | reversed
    status: Mapped[str] = mapped_column(String(16), default="pending")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reversed_amount: Mapped[int] = mapped_column(Integer, default=0)
    unrecoverable_amount: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# A grant in these states is changing its target service right now, or may have changed it;
# at most one per service, and no other quota change of that service may start meanwhile.
REWARD_GRANT_IN_FLIGHT: tuple[str, ...] = ("applying", "review")


class RewardGrant(Base):
    """A gift of volume or days a customer keeps until they choose the service to put it on.

    Issued once per event (unique ``issue_key``), it waits (``pending``) until ``available_at``, can
    be used until ``expires_at``, and moves to ``applying`` with its target saved before the panel is
    called. A panel call with an unknown outcome leaves it in ``review`` for staff; it is never
    repeated blindly. The kind and amount are stored, so a later setting change never alters a grant.
    """

    __tablename__ = "reward_grants"
    __table_args__ = (
        UniqueConstraint("issue_key", name="uq_reward_grants_issue_key"),
        Index(
            "uq_reward_grants_service_in_flight",
            "target_service_id",
            unique=True,
            postgresql_where=text("status IN ('applying', 'review')"),
        ),
        Index("ix_reward_grants_status_available", "status", "available_at"),
        Index("ix_reward_grants_status_expires", "status", "expires_at"),
        Index("ix_reward_grants_shop_user_status", "shop_id", "user_id", "status"),
        Index("ix_reward_grants_source_order", "source_order_id"),
        Index("uq_reward_grants_order", "order_id", unique=True, postgresql_where=text("order_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    # referral_inviter | referral_invitee
    source: Mapped[str] = mapped_column(String(32))
    source_order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The rule that gave it, when a rule did (a cashback rule); its monthly cap counts these.
    source_rule_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The other side of the event: the invited friend for the inviter, the inviter for the friend.
    source_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    issue_key: Mapped[str] = mapped_column(String(96))
    # volume (GB) | duration (days), the kinds of service_addons | service (a new service of ``plan_id``)
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[int] = mapped_column(Integer)
    # A service gift's plan, with its name at issue time so a later rename never changes the gift.
    plan_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    plan_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # The zero-amount order that delivers a service gift; its status is the gift's real outcome.
    order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # pending | available | applying | applied | review | expired | cancelled
    status: Mapped[str] = mapped_column(String(16), default="pending")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    target_service_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    apply_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CreditStatement(Base):
    """One closed calendar month of a shop's credit line, with the debt due and its due date.

    Paid when the shop's balance plus the PAYG spending since ``period_end`` is no longer
    negative: payments clear the oldest debt first. Never edited after issue except status.
    """

    __tablename__ = "credit_statements"
    __table_args__ = (UniqueConstraint("shop_id", "period_start", name="uq_credit_statement_period"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    amount_due: Mapped[int] = mapped_column(Integer, default=0)
    charges_total: Mapped[int] = mapped_column(Integer, default=0)
    payments_total: Mapped[int] = mapped_column(Integer, default=0)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # issued | paid | written_off
    status: Mapped[str] = mapped_column(String(16), default="issued", index=True)
    # Highest notice already sent for this statement (issued, each ladder step), claimed atomically.
    notified_step: Mapped[int] = mapped_column(Integer, default=0)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CreditEvent(Base):
    """Audit row for every change to a shop's credit line (who, what, from, to, why)."""

    __tablename__ = "credit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    old_value: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    new_value: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    actor: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaygPanelSnapshot(Base):
    """Last panel state of a PAYG shop's user that reconciliation has billed up to.

    A difference to the live panel that no charge since ``seen_at`` paid for is a change
    made outside the bot. ``revision`` keys the reconciliation charges of one difference,
    so a rerun after a crash cannot charge it twice.
    """

    __tablename__ = "payg_panel_snapshots"
    __table_args__ = (UniqueConstraint("shop_id", "pg_user_id", name="uq_payg_snapshot_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    pg_user_id: Mapped[int] = mapped_column(Integer)
    pg_username: Mapped[str] = mapped_column(String(128))
    data_limit: Mapped[int] = mapped_column(BigInteger, default=0)
    expire_ts: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    used_traffic: Mapped[int] = mapped_column(BigInteger, default=0)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UsageRateMark(Base):
    """From which value of a PAYG shop's traffic counter a rate applies (see ``usage_rates``)."""

    __tablename__ = "usage_rate_marks"
    __table_args__ = (Index("ix_usage_rate_marks_shop_from", "reseller_user_id", "from_bytes"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    from_bytes: Mapped[int] = mapped_column(BigInteger)
    # 0: traffic from here on is not billed by usage.
    rate_per_gb: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShopPaygPrice(Base):
    """A representative's own PAYG prices; the newest row is in force (see ``shop_payg_prices``)."""

    __tablename__ = "shop_payg_prices"
    __table_args__ = (Index("ix_shop_payg_prices_shop_id", "shop_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    # NULL: the package's price.
    price_per_gb: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_price: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    unlimited_price: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    changed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShopRateNotice(Base):
    """The PAYG prices a representative was last told, and a change waiting to be told (``payg_rate_notices``)."""

    __tablename__ = "shop_rate_notices"

    shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), primary_key=True)
    # The price list the prices come from: moving to another package is told by that change itself.
    source: Mapped[str] = mapped_column(String(32))
    told: Mapped[str] = mapped_column(Text)
    pending: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pending_since: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResellerBillingRate(Base):
    """Extensible price table. MVP UI uses global Setting; this enables per-reseller/plan/inbound/node later."""

    __tablename__ = "reseller_billing_rates"
    __table_args__ = (
        UniqueConstraint(
            "scope_kind",
            "scope_key",
            "reseller_user_id",
            name="uq_reseller_billing_rate_scope",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # scope_kind: default | reseller | plan | inbound | node
    scope_kind: Mapped[str] = mapped_column(String(32), index=True, default="reseller")
    scope_key: Mapped[str] = mapped_column(String(128), default="")  # plan id / inbound / node id
    reseller_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    price_per_gb: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResellerSetting(Base):
    """Per-reseller shop bot settings (welcome, menus, payments, …)."""

    __tablename__ = "reseller_settings"
    __table_args__ = (UniqueConstraint("reseller_user_id", "key", name="uq_reseller_setting"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    key: Mapped[str] = mapped_column(String(128), index=True)
    value: Mapped[str] = mapped_column(Text, default="")


class ResellerPlan(Base):
    """Sellable reseller packages (price + default permissions / PG role)."""

    __tablename__ = "reseller_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    price: Mapped[int] = mapped_column(Integer, default=0)  # toman; 0 = free apply
    can_approve_receipts: Mapped[bool] = mapped_column(Boolean, default=False)
    web_permissions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    bot_permissions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    create_pg_admin: Mapped[bool] = mapped_column(Boolean, default=True)
    create_web_access: Mapped[bool] = mapped_column(Boolean, default=True)
    share_pg_panel_url: Mapped[bool] = mapped_column(Boolean, default=False)
    # Defaults of the PasarGuard pages and login for resellers granted this package.
    allow_pg_panel_access: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    # Whether they may also sign in to PasarGuard itself; new packages turn it off.
    pg_login_allowed: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    pg_role_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Default billing for new resellers on this package: fixed | payg
    billing_mode: Mapped[str] = mapped_column(String(16), default="fixed")
    # PAYG: toman per GB for resellers on this package (overrides global Setting via plan rate)
    price_per_gb: Mapped[int] = mapped_column(Integer, default=0)
    # PAYG basis: traffic | user | user_traffic (see payg_pricing).
    payg_basis: Mapped[str] = mapped_column(
        String(16), default="traffic", server_default=text("'traffic'")
    )
    # Traffic is charged for the volume set on a user when it is set, not as it is used.
    # Stored default off (usage billing); the plan form offers it switched on for new plans.
    payg_charge_upfront: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    payg_user_price: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # True: the user price is per started 30 days of the user's period.
    payg_user_price_per_30d: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # Price of an unlimited user; NULL forbids unlimited users on this package.
    payg_unlimited_price: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # PasarGuard group ids of this package (comma-separated).
    pg_group_ids: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # New representatives of this package reach only those groups; off for packages made before this switch.
    limit_to_groups: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Representatives of this package may create sub-representatives, at most ``max_children`` of them (0: any number).
    can_create_children: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    max_children: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # subscription | current_capacity | addon_volume | addon_users
    plan_kind: Mapped[str] = mapped_column(String(32), default="subscription")
    # Subscription period in days; 0 = no time limit (also skip for PAYG)
    duration_days: Mapped[int] = mapped_column(Integer, default=0)
    included_gb: Mapped[int] = mapped_column(Integer, default=0)
    included_users: Mapped[int] = mapped_column(Integer, default=0)
    # Pack size for addon_volume / addon_users kinds
    addon_gb: Mapped[int] = mapped_column(Integer, default=0)
    addon_users: Mapped[int] = mapped_column(Integer, default=0)
    # fixed = renew_price/price; from_capacity = base + extras×unit
    renew_pricing_mode: Mapped[str] = mapped_column(String(32), default="fixed")
    # Reseller capacity add-ons (buy extra volume/users) + renew
    allow_buy_extra: Mapped[bool] = mapped_column(Boolean, default=False)
    extra_gb_price: Mapped[int] = mapped_column(Integer, default=0)  # toman per extra GB
    extra_user_price: Mapped[int] = mapped_column(Integer, default=0)  # toman per extra user slot
    renew_price: Mapped[int] = mapped_column(Integer, default=0)  # 0 = use plan.price
    # When true (default), renew extends from a future expiry instead of from now.
    carry_remaining_period: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    # Superseded by keep_extra_gb_on_renew / keep_extra_users_on_renew; kept one release, no longer read.
    keep_extras_on_renew: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    # When true (default), purchased extra GB (user slots) survive into the next period.
    keep_extra_gb_on_renew: Mapped[bool] = mapped_column(
        Boolean, default=_legacy_keep_extras_default, server_default=text("true")
    )
    keep_extra_users_on_renew: Mapped[bool] = mapped_column(
        Boolean, default=_legacy_keep_extras_default, server_default=text("true")
    )
    # When true, the volume a period did not use is added to the next one.
    carry_unused_volume: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # When true, moving up to this package in the middle of a period also pays the difference of the entry fees.
    charge_entry_on_upgrade: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # NULL = inherit plan-kind btn_style_*; "" = explicit Telegram default (white)
    button_style: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # Optional category label (audience=resellers); NULL = uncategorized
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("plan_categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Platform seed plans (e.g. «ظرفیت فعلی») — not operator-deletable / not sellable
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    extra_packs: Mapped[list["ResellerPlanExtraPack"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )


class ResellerPlanExtraPack(Base):
    """Per-plan quick-buy stairs for reseller extra GB / user slots.

    Amounts are priced with the parent plan's unit rates (``extra_gb_price`` /
    ``extra_user_price``). Packs never leak across plans: every list and purchase
    path filters by ``plan_id``.
    """

    __tablename__ = "reseller_plan_extra_packs"
    __table_args__ = (
        UniqueConstraint(
            "plan_id", "kind", "amount", name="uq_reseller_plan_extra_pack_amount"
        ),
        Index("ix_reseller_plan_extra_packs_plan_kind", "plan_id", "kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("reseller_plans.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # gb | users
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL = inherit plan button style; "" = Telegram default; primary|success|danger
    button_style: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    plan: Mapped["ResellerPlan"] = relationship(back_populates="extra_packs")


class ChildPackage(Base):
    """What a representative offers its sub-representatives: volume, users, time, groups, permissions and a price.

    Its own table, so nothing that lists the owner's packages (``ResellerPlan``) can show or sell one of these.
    Groups and permissions are cut to what the representative has at the moment they are given.
    """

    __tablename__ = "child_packages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_shop_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("plan_categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    price: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    gb: Mapped[int] = mapped_column(Integer)
    users: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))  # 0: any number
    # 0: as long as the representative's own package.
    duration_days: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # NULL: every group the representative has; else comma-separated PasarGuard group ids.
    pg_group_ids: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # NULL: the usual permissions of a new sub-representative; else a comma-separated list.
    permissions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PgAdminSubscription(Base):
    """Shared time+capacity clock for a PasarGuard admin (reseller and/or pg_staff)."""

    __tablename__ = "pg_admin_subscriptions"
    __table_args__ = (
        Index("ix_pg_admin_subscriptions_access_pending", "id", postgresql_where=text("access_pending")),
        Index("ix_pg_admin_subscriptions_refill_pending", "id", postgresql_where=text("refill_pending")),
        Index(
            "ix_pg_admin_subscriptions_limits_pending",
            "id",
            postgresql_where=text("limits_version <> limits_applied_version"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pg_username: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    plan_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("reseller_plans.id"), nullable=True, index=True
    )
    # The package a sub-representative has from its representative; it is renewed with it.
    child_package_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("child_packages.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # active | expired | revoked
    access_status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    base_gb: Mapped[int] = mapped_column(Integer, default=0)
    base_users: Mapped[int] = mapped_column(Integer, default=0)
    extra_gb_purchased: Mapped[int] = mapped_column(Integer, default=0)
    extra_users_purchased: Mapped[int] = mapped_column(Integer, default=0)
    # What this period has besides the package and never pays for: unused volume of the last one, less what
    # customers of a deleted sub-representative had used of its share. Replaced at each renewal.
    # A sub-representative has here the volume for this period only; it ends when its representative's renewal
    # has emptied its counter.
    carried_gb: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Volume its sub-representatives hold that it paid for per gigabyte; the first package it moves to gets it on top.
    prepaid_gb: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # When the end was acted on; a sub-representative keeps ``active``, because its state is derived from ``expires_at``.
    expired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expiry_disabled_user_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The panel has not confirmed every step of the last expiry or of the return after it.
    access_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # A new period started and the panel has not confirmed that the admin's usage went back to zero.
    refill_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # The usage read just before the reset; less on the panel means that a lost answer was a yes.
    refill_from_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    last_renewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    renew_generation: Mapped[int] = mapped_column(Integer, default=0)
    # Renewal price of the package when this period began; NULL for a period older than this column.
    period_price: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # What was paid for this period; NULL when nobody recorded it, 0 when the owner gave it free.
    period_paid: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    warn_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Raised with every change of the limits the panel must get; they differ until the panel confirms.
    limits_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    limits_applied_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    plan: Mapped[Optional["ResellerPlan"]] = relationship()

    @hybrid_property
    def added_gb(self) -> int:
        """Volume on top of the package in this period; negative when a deleted sub-representative used some of it."""
        return max(0, int(self.extra_gb_purchased or 0)) + int(self.carried_gb or 0)

    @added_gb.inplace.expression
    @classmethod
    def _added_gb_sql(cls) -> ColumnElement[int]:
        return func.coalesce(cls.extra_gb_purchased, 0) + func.coalesce(cls.carried_gb, 0)


class PackageChange(Base):
    """One move of a representative to another package: done, or chosen for its next period."""

    __tablename__ = "package_changes"
    __table_args__ = (
        Index(
            "uq_package_changes_open", "subscription_id", unique=True, postgresql_where=text("status = 'scheduled'"),
        ),
        Index("ix_package_changes_finished", "status", "finished_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    subscription_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("pg_admin_subscriptions.id", ondelete="SET NULL"), nullable=True
    )
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True, index=True)
    pg_username: Mapped[str] = mapped_column(String(128))
    from_plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("reseller_plans.id", ondelete="SET NULL"), nullable=True)
    to_plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("reseller_plans.id", ondelete="SET NULL"), nullable=True)
    # The names as they were, for a package renamed or deleted since.
    from_name: Mapped[str] = mapped_column(String(128), default="", server_default="")
    to_name: Mapped[str] = mapped_column(String(128), default="", server_default="")
    direction: Mapped[str] = mapped_column(String(16))
    way: Mapped[str] = mapped_column(String(16))
    # What was paid; for a waiting choice, what it costs with the extras of that moment.
    amount: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # The prices a waiting choice was agreed at; a higher one is never charged.
    agreed_base: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    agreed_gb_price: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    agreed_user_price: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # scheduled | done | cancelled | failed
    status: Mapped[str] = mapped_column(String(16))
    # ``last_renewed_at`` of the period this choice follows.
    period_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    tried_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ResellerApplicationStatus(str, Enum):
    PENDING_PAYMENT = "pending_payment"
    AWAITING_APPROVAL = "awaiting_approval"
    # Claimed for provision; prevents a second approve from creating another PG admin.
    PROVISIONING = "provisioning"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class ResellerApplication(Base):
    """A request to become a representative of the platform, or, with ``shop_id``, a sub-representative of that shop.

    A request to a shop names one of its ``ChildPackage`` offers instead of a ``ResellerPlan`` and keeps what was
    agreed, so a later change of the offer never changes what somebody already paid for.
    """

    __tablename__ = "reseller_applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    # NULL only for a request to a shop.
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("reseller_plans.id"), nullable=True, index=True)
    # The representative it was made to; NULL: the platform.
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True, index=True)
    # new | renewal (of an existing sub-representative)
    kind: Mapped[str] = mapped_column(String(16), default="new", server_default="new")
    child_package_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("child_packages.id", ondelete="SET NULL"), nullable=True, index=True
    )
    agreed_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    agreed_gb: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    agreed_users: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    agreed_days: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # What it keeps free in the representative's package; while unpaid only until ``held_until``.
    held_gb: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    held_users: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    held_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why the last attempt to carry it out was refused.
    last_error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default=ResellerApplicationStatus.AWAITING_APPROVAL.value, index=True
    )
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    # Final shop name the applicant chose; approval uses it while it is still free.
    requested_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    admin_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["BotUser"] = relationship(foreign_keys=[user_id])
    plan: Mapped[Optional["ResellerPlan"]] = relationship()


class Setting(Base):
    __tablename__ = "settings"
    __table_args__ = (UniqueConstraint("key", name="uq_settings_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(128), index=True)
    value: Mapped[str] = mapped_column(Text, default="")


class WalletTransaction(Base):
    __tablename__ = "wallet_transactions"
    __table_args__ = (
        Index(
            "uq_wallet_tx_idempotency",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(255))
    # None = platform / main-bot purse; set = per-shop wallet ledger row.
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # Optional: repeated admin/form submits with the same key insert once.
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShopWallet(Base):
    """Per-shop customer purse — isolated from platform ``BotUser.wallet_balance``.

    Credits minted inside a reseller shop (gift codes, loyalty, referral, top-up)
    land here and can only be spent on that shop's orders. PAYG / main-bot money
    stays on ``BotUser.wallet_balance``.
    """

    __tablename__ = "shop_wallets"
    __table_args__ = (
        UniqueConstraint("user_id", "reseller_id", name="uq_shop_wallets_user_reseller"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    reseller_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    balance: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PgStaffAccess(Base):
    """Web-panel login for an existing PasarGuard admin (owner-granted)."""

    __tablename__ = "pg_staff_access"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pg_username: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    web_username: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    web_password_hash: Mapped[str] = mapped_column(String(255))
    # Phase C5: encrypted PasarGuard password (same secret_box as resellers)
    pg_admin_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Fernet ciphertext of a PasarGuard admin API key (X-Api-Key). Preferred over password when set.
    pg_api_key_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pg_role_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PgBulkJob(Base):
    """One change of time, volume or groups for many panel users: ``draft`` -> ``listing`` -> ``running`` ->
    ``finished`` | ``stopped``.

    The change and its filters are saved at the draft, so what runs is what staff reviewed. ``listing`` saves the
    users as steps; ``running`` sends them one step at a time. At most one job is open (partial unique index).
    """

    __tablename__ = "pg_bulk_jobs"
    __table_args__ = (
        Index("uq_pg_bulk_jobs_open", "shop_key", unique=True, postgresql_where=text("status IN ('listing', 'running')")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 0 is the platform, the only one that runs these today.
    shop_key: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default="draft")
    # Seconds or bytes, negative to take away; 0 for a change of groups.
    amount: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Comma-separated panel group ids to add or remove.
    group_ids: Mapped[str] = mapped_column(Text, default="", server_default="")
    filter_admin: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    filter_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    filter_group: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The change and the users it covers in words, as staff reviewed them.
    summary: Mapped[str] = mapped_column(String(512), default="", server_default="")
    total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    changed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Users whose panel answer was lost and whose values do not tell whether the change arrived.
    uncertain: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # The panel could not be reached on the last try; the job goes on by itself.
    waiting: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    stop_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    actor: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PgBulkStep(Base):
    """Users of a bulk job sent in one panel call: ``pending`` -> ``sending`` -> ``done`` | ``uncertain``.

    ``before`` holds each sent user's value as JSON and is committed before the call. When the answer is lost the
    next try compares it with the panel, so a step that arrived is never sent twice.
    """

    __tablename__ = "pg_bulk_steps"
    __table_args__ = (Index("ix_pg_bulk_steps_job_state", "job_id", "state", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("pg_bulk_jobs.id", ondelete="CASCADE"))
    user_ids: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    before: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PgAdminCreation(Base):
    """A PasarGuard admin this platform created from the «ادمین‌ها» page.

    PasarGuard keeps no record of who created an admin. A bot connected with a
    non-owner panel account lists only the admins this platform created or manages.
    """

    __tablename__ = "pg_admin_creations"
    __table_args__ = (Index("uq_pg_admin_creations_username", text("lower(pg_username)"), unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pg_username: Mapped[str] = mapped_column(String(128))
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OrgPrincipal(Base):
    """Hierarchy SoT: Owner (depth 0) → depth-1 → depth-2. Not derived from role names."""

    __tablename__ = "org_principals"
    __table_args__ = (
        UniqueConstraint("reseller_profile_id", name="uq_org_principals_reseller_profile"),
        UniqueConstraint("pg_staff_id", name="uq_org_principals_pg_staff"),
        # At most one depth-0 / parent_id NULL row (active or disabled).
        Index(
            "uq_org_principals_single_owner",
            "depth",
            unique=True,
            postgresql_where=text("depth = 0 AND parent_id IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("org_principals.id"), nullable=True, index=True
    )
    depth: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    pg_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    # Phase 2C: encrypted PasarGuard password for this Principal's own PG identity
    # (never Owner env credentials). Used for tenant-safe PG client selection.
    pg_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Fernet ciphertext of a PasarGuard admin API key (X-Api-Key). Preferred over password when set.
    pg_api_key_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reseller_profile_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("reseller_profiles.id"), nullable=True
    )
    pg_staff_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("pg_staff_access.id"), nullable=True
    )
    bot_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


def _parent_permissions() -> ColumnElement[Optional[str]]:
    """The permissions of the representative above a level-2 shop; NULL for a shop with nobody above it."""
    child, parent = OrgPrincipal.__table__.alias("own_principal"), OrgPrincipal.__table__.alias("parent_principal")
    above = ResellerProfile.__table__.alias("parent_profile")
    return (
        select(func.coalesce(above.c.web_permissions, PARENT_HAS_DEFAULTS))
        .select_from(child.join(parent, parent.c.id == child.c.parent_id).join(above, above.c.id == parent.c.reseller_profile_id))
        .where(child.c.reseller_profile_id == ResellerProfile.id, child.c.depth == 2)
        .correlate_except(child, parent, above)
        .scalar_subquery()
    )


# What ``ResellerProfile.parent_permissions`` says for a parent that never had its permissions edited.
PARENT_HAS_DEFAULTS = "default"
# Read with the row itself, so narrowing a representative narrows everybody below it at once (``authz``).
ResellerProfile.parent_permissions = column_property(_parent_permissions())


class OrgPrincipalProvision(Base):
    """Idempotency ledger for Level-1 Principal provisioning (Phase 2A).

    Does not store Owner PG credentials. Records completed provisions so retries
    return the same Principal instead of minting duplicates.
    """

    __tablename__ = "org_principal_provisions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_org_principal_provision_idem"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    principal_id: Mapped[int] = mapped_column(
        ForeignKey("org_principals.id"), nullable=False, index=True
    )
    pg_username: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    pg_role_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by_principal_id: Mapped[int] = mapped_column(
        ForeignKey("org_principals.id"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(32), default="completed", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OrgPrincipalWebIdentity(Base):
    """Independent Web login for a Level-1 OrgPrincipal (Phase 2B).

    Resolves server-side to ``principal_id``. Does not store PG passwords or
    Owner credentials. Cookie sessions may carry ``web_identity_id`` only as a
    lookup key — hierarchy fields are never trusted from the client.
    """

    __tablename__ = "org_principal_web_identities"
    __table_args__ = (
        UniqueConstraint("principal_id", name="uq_org_principal_web_identity_principal"),
        UniqueConstraint("web_username", name="uq_org_principal_web_identity_username"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    principal_id: Mapped[int] = mapped_column(
        ForeignKey("org_principals.id"), nullable=False, index=True
    )
    web_username: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    web_password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TrialClaim(Base):
    """The free trials one user took in one shop — the unique constraint closes the race window.

    Optional phone_hash (HMAC-SHA256, never raw) and telegram_id close contact-gated
    abuse windows. Uniques are shop-scoped so platform and reseller shops stay isolated.
    """

    __tablename__ = "trial_claims"
    __table_args__ = (
        UniqueConstraint("user_id", "shop_key", name="uq_trial_claims_user_shop"),
        UniqueConstraint("telegram_id", "shop_key", name="uq_trial_claims_tg_shop"),
        UniqueConstraint("phone_hash", "shop_key", name="uq_trial_claims_phone_shop"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    shop_key: Mapped[str] = mapped_column(String(64))  # "platform" or str(reseller_id)
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    phone_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    used_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # Empty: nothing is left to wait for before the next trial.
    last_claimed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=True
    )


class PurchaseContact(Base):
    """A customer's verified Telegram contact, isolated to the current shop."""

    __tablename__ = "purchase_contacts"
    __table_args__ = (Index("ix_purchase_contacts_shop_phone", "shop_key", "phone_hash"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), primary_key=True)
    shop_key: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger)
    phone_hash: Mapped[str] = mapped_column(String(64))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChargeCodeRedemption(Base):
    """Per-user gift-code redemption — UNIQUE(code_id, user_id) enforces one redeem each."""

    __tablename__ = "charge_code_redemptions"
    __table_args__ = (
        UniqueConstraint("code_id", "user_id", name="uq_charge_code_redemptions_code_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_id: Mapped[int] = mapped_column(
        ForeignKey("charge_codes.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaymentReceipt(Base):
    """A receipt photo sent after the first one for the same pending payment (an album, a second page).

    The first photo stays ``Payment.receipt_file_id``. ``forwarded_at`` is claimed once when the photo is
    sent under the staff review cards, so two photos racing each other are each forwarded once.
    """

    __tablename__ = "payment_receipts"
    __table_args__ = (
        Index(
            "uq_payment_receipts_payment_unique_file", "payment_id", "file_unique_id", unique=True,
            postgresql_where=text("file_unique_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(String(255))
    file_unique_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # The duplicate-receipt warning of this photo, shown to staff with it (plain text).
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    forwarded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PaymentReceiptText(Base):
    """A text a customer sent as the receipt of a card transfer, or beside its photo.

    ``digest`` finds the same text on another payment. ``forwarded_at`` is claimed once when staff get the text.
    """

    __tablename__ = "payment_receipt_texts"
    __table_args__ = (
        Index("uq_payment_receipt_texts_payment_digest", "payment_id", "digest", unique=True),
        Index("ix_payment_receipt_texts_digest", "digest"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(String(64))
    # What staff should check about this text, shown with it when it is sent under the review cards (plain text).
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    forwarded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PaymentReceiptFingerprint(Base):
    """Telegram file_unique_id + image sha256 for duplicate-receipt review warnings."""

    __tablename__ = "payment_receipt_fingerprints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    payment_id: Mapped[int] = mapped_column(
        ForeignKey("payments.id", ondelete="CASCADE"), index=True
    )
    file_unique_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    # Visual signature of the image (receipt_signature); NULL for older or unreadable images.
    signature: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DepositRecord(Base):
    """One bank deposit a shop has counted, so it is never accepted twice (shop_id NULL = platform).

    A deposit arrives through the bot (``payment_id``) or is written down by support staff who sold by hand.
    The row outlives its payment: deleting old orders clears ``payment_id`` and keeps ``payment_ref``.
    ``review`` holds what staff read off a receipt that is not approved yet; ``used`` blocks the same deposit;
    ``released`` was given back by an authorized person, with the reason.
    """

    __tablename__ = "deposit_records"
    __table_args__ = (
        Index("uq_deposit_records_payment", "payment_id", unique=True,
              postgresql_where=text("payment_id IS NOT NULL")),
        Index("uq_deposit_records_request", "request_key", unique=True,
              postgresql_where=text("request_key IS NOT NULL")),
        # The same bank transaction counts once; staff who accept a repeat on purpose leave ``reuse_note``.
        Index(
            "uq_deposit_records_transaction",
            text("coalesce(shop_id, 0)"), "tracking_number", "amount", text("coalesce(paid_on, DATE '1970-01-01')"),
            text("coalesce(card_last4, '')"), unique=True,
            postgresql_where=text("status = 'used' AND tracking_number IS NOT NULL AND reuse_note IS NULL"),
        ),
        Index("ix_deposit_records_shop", "shop_id", "id"),
        Index("ix_deposit_records_shop_amount", "shop_id", "amount", "created_at"),
        Index("ix_deposit_records_tracking", "tracking_number"),
        CheckConstraint("amount > 0", name="ck_deposit_records_amount"),
        CheckConstraint("status IN ('review', 'used', 'released')", name="ck_deposit_records_status"),
        CheckConstraint("source IN ('bot', 'manual')", name="ck_deposit_records_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True)
    source: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(12), default="used", server_default="used")
    amount: Mapped[int] = mapped_column(BigInteger)
    method: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # As printed on the receipt, in ASCII digits.
    tracking_number: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # The shop's card the money went to.
    card_last4: Mapped[Optional[str]] = mapped_column(String(4), nullable=True)
    paid_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    payment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), nullable=True)
    # Plain numbers, kept for staff after the payment and its order are deleted.
    payment_ref: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    order_ref: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Hand sales: what was sold and to whom, in the words of the person who sold it.
    purpose: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    customer_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    actor: Mapped[str] = mapped_column(String(128))
    request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Why an authorized person accepted a deposit that looked already used.
    reuse_note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    reuse_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    release_note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    released_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # A hand sale delivered from its record: ``delivering`` is claimed before the panel is called,
    # ``check`` means the outcome is unknown and a person must look before trying again.
    delivery_status: Mapped[Optional[str]] = mapped_column(String(12), nullable=True)
    delivery_note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    delivery_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user_services.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # The panel account sold or renewed, which may have no customer in the bot. The name (a new account) or the
    # id and target expiry (a renewal) are saved before the panel is called, so a lost answer can be looked up.
    panel_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    panel_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    renews_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    plan_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DepositImage(Base):
    """What identifies one receipt photo of a counted deposit; the photo itself is not kept here."""

    __tablename__ = "deposit_images"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_id: Mapped[int] = mapped_column(ForeignKey("deposit_records.id", ondelete="CASCADE"), index=True)
    file_unique_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    signature: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)


class PointsTransaction(Base):
    """Auditable loyalty points ledger (source of truth; BotUser.points_balance is cache)."""

    __tablename__ = "points_transactions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_points_tx_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)  # signed: +earn / -spend
    balance_after: Mapped[int] = mapped_column(Integer)
    tx_type: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(64), default="system", index=True)
    reference: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    description: Mapped[str] = mapped_column(String(255), default="")
    idempotency_key: Mapped[str] = mapped_column(String(128))
    meta_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reversed_tx_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("points_transactions.id"), nullable=True
    )
    created_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Shop whose balance the entry moved (NULL = the platform's BotUser.points_balance).
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShopPoints(Base):
    """A customer's loyalty points in one shop; the platform's stay on ``BotUser.points_balance``."""

    __tablename__ = "shop_points"
    __table_args__ = (
        UniqueConstraint("user_id", "reseller_id", name="uq_shop_points_user_reseller"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), index=True)
    reseller_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), index=True)
    balance: Mapped[int] = mapped_column(Integer, default=0)


class PointsRule(Base):
    """Configurable earn rules evaluated on loyalty events."""

    __tablename__ = "points_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    event_key: Mapped[str] = mapped_column(String(64), index=True)
    # fixed | per_gb
    amount_mode: Mapped[str] = mapped_column(String(32), default="fixed")
    amount: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    first_time_only: Mapped[bool] = mapped_column(Boolean, default=False)
    min_purchase_toman: Mapped[int] = mapped_column(Integer, default=0)
    min_purchase_gb: Mapped[int] = mapped_column(Integer, default=0)
    max_reward: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cooldown_hours: Mapped[int] = mapped_column(Integer, default=0)
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("plans.id"), nullable=True)
    tier_min_points: Mapped[int] = mapped_column(Integer, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LoyaltyReward(Base):
    """Redeemable catalog items priced in points."""

    __tablename__ = "loyalty_rewards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # traffic_gb | time_days | wallet_credit | discount_percent
    reward_type: Mapped[str] = mapped_column(String(32), index=True)
    reward_value: Mapped[int] = mapped_column(Integer)  # GB / days / toman / percent
    points_cost: Mapped[int] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    max_redemptions_global: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    max_redemptions_per_user: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    redemption_count: Mapped[int] = mapped_column(Integer, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # Discount-only constraints (ignored for other reward types)
    min_purchase_toman: Mapped[int] = mapped_column(Integer, default=0)
    max_discount_toman: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    expires_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RewardRedemption(Base):
    __tablename__ = "reward_redemptions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_reward_redemption_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    reward_id: Mapped[int] = mapped_column(ForeignKey("loyalty_rewards.id"), index=True)
    points_spent: Mapped[int] = mapped_column(Integer)
    reward_type: Mapped[str] = mapped_column(String(32))
    reward_value: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="completed", index=True)
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user_services.id"), nullable=True
    )
    points_tx_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("points_transactions.id"), nullable=True
    )
    wallet_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    discount_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    meta_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LoyaltyDiscountEntitlement(Base):
    """Personal one-time loyalty discount usable via existing checkout discount step."""

    __tablename__ = "loyalty_discount_entitlements"
    __table_args__ = (
        UniqueConstraint("code", name="uq_loyalty_discount_code"),
        # An automatic coupon (next purchase, referral) is issued once per event key.
        Index(
            "uq_loyalty_discount_issue_key",
            "issue_key",
            unique=True,
            postgresql_where=text("issue_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    # Shop that issued the discount (None = platform). Must match order.reseller_id.
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    # Nullable when issued by lucky wheel (no reward redemption row).
    redemption_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("reward_redemptions.id"), nullable=True, index=True
    )
    wheel_spin_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("lucky_wheel_spins.id"), nullable=True, index=True
    )
    code: Mapped[str] = mapped_column(String(64), index=True)
    issue_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    percent: Mapped[int] = mapped_column(Integer)
    min_purchase_toman: Mapped[int] = mapped_column(Integer, default=0)
    max_discount_toman: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # available | reserved | consumed | void
    status: Mapped[str] = mapped_column(String(32), default="available", index=True)
    reserved_order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("orders.id"), nullable=True, index=True
    )
    consumed_order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("orders.id"), nullable=True
    )
    original_amount: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    discount_amount: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    final_amount: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reserved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReferralEvent(Base):
    """Referral lifecycle events (signup / qualification / purchase). Level-1 only."""

    __tablename__ = "referral_events"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_referral_event_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    referrer_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    referred_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    event_key: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(64), default="telegram")
    status: Mapped[str] = mapped_column(String(32), default="recorded")
    qualification_state: Mapped[str] = mapped_column(String(32), default="pending")
    reward_state: Mapped[str] = mapped_column(String(32), default="none")
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    meta_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LoyaltyTier(Base):
    __tablename__ = "loyalty_tiers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64))
    min_points: Mapped[int] = mapped_column(Integer, default=0)
    max_points: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    multiplier_bps: Mapped[int] = mapped_column(Integer, default=10000)  # 10000 = 1.0x
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class DeliveryFailure(Base):
    """Orders that failed Telegram/PG delivery and need retry."""

    __tablename__ = "delivery_failures"
    __table_args__ = (
        # What the retry job scans: open rows still under automatic handling.
        Index(
            "ix_delivery_failures_auto_retry", "next_auto_retry_at",
            postgresql_where=text("resolved_at IS NULL AND auto_retry_stopped_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    payment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("payments.id"), nullable=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    error: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    last_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Automatic retry: attempts made while the panel answered, when the next one is due, and
    # when automatic handling ended (refunded, or handed to staff). NULL due time = not scheduled.
    auto_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_auto_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_retry_stopped_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ChargeCode(Base):
    """Shop-scoped wallet gifts and checkout discount codes."""

    __tablename__ = "charge_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    amount: Mapped[int] = mapped_column(Integer, default=0)  # toman
    kind: Mapped[str] = mapped_column(String(16), default="wallet", server_default="wallet")
    percent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_discount_toman: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    max_uses_per_user: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    first_purchase_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    purchase_types: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Comma-separated ids of the shop's plans a discount code is limited to; NULL = every plan.
    plan_ids: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # Comma-separated ids of the shop's plan categories; beside plan_ids, a plan of either list fits.
    category_ids: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    max_uses: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChargeCodeUse(Base):
    """Reservations count towards limits until an unpaid order is released."""

    __tablename__ = "charge_code_uses"
    __table_args__ = (Index("ix_charge_code_uses_code_user_status", "charge_code_id", "user_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    charge_code_id: Mapped[int] = mapped_column(ForeignKey("charge_codes.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="reserved")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PanelInboxDismissal(Base):
    """Per-staff snooze/hide for computed inbox alerts (not a notification store)."""

    __tablename__ = "panel_inbox_dismissals"
    __table_args__ = (
        UniqueConstraint(
            "staff_key",
            "alert_key",
            "entity_id",
            name="uq_panel_inbox_dismiss_staff_alert",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    staff_key: Mapped[str] = mapped_column(String(128), index=True)
    alert_key: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    mode: Mapped[str] = mapped_column(String(16))  # 24h | forever
    seen_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    dismissed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PanelHomeShortcuts(Base):
    """The home page's shortcuts one staff member chose: page keys in their order (home_shortcuts.py)."""

    __tablename__ = "panel_home_shortcuts"

    staff_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    keys: Mapped[str] = mapped_column(String(255), default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FunnelEvent(Base):
    """Lightweight purchase-funnel analytics."""

    __tablename__ = "funnel_events"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_funnel_events_idem"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True, index=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    step: Mapped[str] = mapped_column(String(64), index=True)
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("plans.id"), nullable=True)
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LuckyWheelPrize(Base):
    """Weighted prize segment for the shop lucky wheel."""

    __tablename__ = "lucky_wheel_prizes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    label: Mapped[str] = mapped_column(String(128))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    weight: Mapped[int] = mapped_column(Integer, default=1)
    # none | points | traffic_gb | time_days | wallet_credit | discount_percent | free_spin
    prize_type: Mapped[str] = mapped_column(String(32), index=True)
    prize_value: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    max_wins_global: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    max_wins_per_user: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    win_count: Mapped[int] = mapped_column(Integer, default=0)
    # Discount-only constraints (ignored for other types)
    min_purchase_toman: Mapped[int] = mapped_column(Integer, default=0)
    max_discount_toman: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    expires_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LuckyWheelSpin(Base):
    """Immutable spin ledger — server-side outcome only."""

    __tablename__ = "lucky_wheel_spins"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_lucky_wheel_spin_idempotency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    prize_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("lucky_wheel_prizes.id"), nullable=True, index=True
    )
    prize_type: Mapped[str] = mapped_column(String(32), default="none")
    prize_value: Mapped[int] = mapped_column(Integer, default=0)
    prize_label_snapshot: Mapped[str] = mapped_column(String(128), default="")
    cost_points: Mapped[int] = mapped_column(Integer, default=0)
    used_free_spin: Mapped[bool] = mapped_column(Boolean, default=False)
    # completed | failed
    status: Mapped[str] = mapped_column(String(32), default="completed", index=True)
    points_tx_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("points_transactions.id"), nullable=True
    )
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user_services.id"), nullable=True
    )
    discount_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    meta_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LuckyWheelUserState(Base):
    """Wheel counters (cooldown, daily limit, free spins) of one customer in one shop's wheel."""

    __tablename__ = "lucky_wheel_user_state"
    __table_args__ = (
        Index(
            "uq_lucky_wheel_state_shop", "user_id", "reseller_id", unique=True,
            postgresql_where=text("reseller_id IS NOT NULL"),
        ),
        Index(
            "uq_lucky_wheel_state_platform", "user_id", unique=True,
            postgresql_where=text("reseller_id IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id"), nullable=True, index=True
    )
    free_spins_balance: Mapped[int] = mapped_column(Integer, default=0)
    # How many daily free spins ``spins_day`` has already given, so the day's allowance is given once and in full.
    free_spins_granted: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Spins won on the wheel; kept apart from the daily free spins so a new day does not absorb them.
    bonus_spins_balance: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    last_spin_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    spins_today: Mapped[int] = mapped_column(Integer, default=0)
    spins_day: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # YYYY-MM-DD UTC
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )



class TermsAcceptance(Base):
    """Per-user acceptance of a terms gate (entry / purchase), scoped per shop."""

    __tablename__ = "terms_acceptances"
    __table_args__ = (
        UniqueConstraint(
            "bot_user_id",
            "shop_owner_id",
            "gate",
            name="uq_terms_acceptances_user_shop_gate",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"), index=True)
    shop_owner_id: Mapped[int] = mapped_column(Integer, default=0, index=True)  # 0 = platform
    gate: Mapped[str] = mapped_column(String(32))  # entry | buy_user | buy_reseller
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PaymentVoid(Base):
    """Audit and retry state of one approved payment that an operator voided.

    ``service_ids`` is the target saved before the panel is touched, so a retry after an
    unknown outcome disables exactly the same services.
    """

    __tablename__ = "payment_voids"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_id: Mapped[int] = mapped_column(
        ForeignKey("payments.id", ondelete="CASCADE"), unique=True
    )
    shop_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    actor: Mapped[str] = mapped_column(String(128))
    reason: Mapped[str] = mapped_column(Text)
    refund_amount: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), default="processing", index=True)
    service_ids: Mapped[str] = mapped_column(Text, default="[]", server_default=text("'[]'"))
    lock_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceCancellation(Base):
    __tablename__ = "service_cancellations"
    __table_args__ = (Index("ix_service_cancellations_notification", "notification_status", "id"), Index(
        "uq_service_cancellations_open", "service_id", unique=True,
        postgresql_where=text("status IN ('pending','processing','review','approved')"),
    ),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("user_services.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), index=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True, index=True)
    reason: Mapped[str] = mapped_column(Text)
    pg_user_id: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    refund_amount: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    # The shop's refund rule applied when the request was made; NULL when the panel did not answer.
    paid_amount: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    remaining_percent: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    suggested_refund: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    # How the service was used when the request was made (the panel user is gone after approval).
    # ``connection_read_at`` is NULL when the panel did not answer; then the other panel fields are NULL too.
    connection_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_online_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sub_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sub_client: Mapped[str | None] = mapped_column(String(255), nullable=True)
    used_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    data_limit_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Approved cancellations of the same customer in the same shop shortly before this request.
    prior_refunds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    operator_note: Mapped[str] = mapped_column(Text, default="")
    processed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lock_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    notification_status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    notification_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TargetedCampaign(Base):
    __tablename__ = "targeted_campaigns"
    __table_args__ = (
        Index(
            "uq_targeted_campaigns_request_key", "request_key", unique=True,
            postgresql_where=text("request_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True, index=True)
    audience: Mapped[str] = mapped_column(String(24))
    days: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    # ``text`` is Telegram HTML; off for texts sent exactly as written.
    is_html: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    created_by: Mapped[str] = mapped_column(String(128))
    # Set by callers that can be repeated (a confirmation tap); one campaign per key.
    request_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    lock_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CampaignRecipient(Base):
    __tablename__ = "campaign_recipients"
    __table_args__ = (UniqueConstraint("campaign_id", "user_id", name="uq_campaign_recipient"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("targeted_campaigns.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    attempted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class MarketingPreference(Base):
    __tablename__ = "marketing_preferences"

    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), primary_key=True)
    shop_key: Mapped[int] = mapped_column(Integer, primary_key=True)  # 0 = platform
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class ServiceImportOfferDismissal(Base):
    """A customer chose «نمایش نده» on the home offer to add a previous service."""

    __tablename__ = "service_import_offer_dismissals"

    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), primary_key=True)
    shop_key: Mapped[int] = mapped_column(Integer, primary_key=True)  # 0 = platform
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EntryApproval(Base):
    """Admin approval of a new customer before the bot opens its menus to them.

    One row per customer and shop (``shop_key`` 0 is the platform). ``status`` moves from
    ``pending`` to ``approved``, ``rejected`` or ``blocked`` through atomic claims; a row
    created ``approved`` records a customer who joined before the gate was switched on.
    """

    __tablename__ = "entry_approvals"
    __table_args__ = (
        UniqueConstraint("bot_user_id", "shop_key", name="uq_entry_approvals_user_shop"),
        Index("ix_entry_approvals_shop_status", "shop_key", "status", "requested_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    shop_key: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Set once by the first sender, so the admins hear about each request one time.
    admin_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CatalogDiscount(Base):
    """Shop price adjustments, with a deduplicated announcement campaign."""

    __tablename__ = "catalog_discounts"
    __table_args__ = (
        UniqueConstraint("shop_key", "request_key", name="uq_catalog_discount_request"),
        UniqueConstraint("shop_key", "active_slot", name="uq_catalog_discount_slot"),
        Index("ix_catalog_discounts_shop_active", "shop_key", "is_active", "ends_at"),
        Index("ix_catalog_discounts_shop_history", "shop_key", "id"),
        Index("ix_catalog_discounts_campaign", "campaign_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer)
    reseller_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    active_slot: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(16))
    plan_id: Mapped[Optional[int]] = mapped_column(ForeignKey("plans.id", ondelete="SET NULL"), nullable=True)
    category_id: Mapped[Optional[int]] = mapped_column(ForeignKey("plan_categories.id", ondelete="SET NULL"), nullable=True)
    mode: Mapped[str] = mapped_column(String(16))
    reduction_kind: Mapped[str] = mapped_column(String(16))
    reduction_value: Mapped[int] = mapped_column(Integer)
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    request_key: Mapped[str] = mapped_column(String(32))
    campaign_id: Mapped[Optional[int]] = mapped_column(ForeignKey("targeted_campaigns.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConnectionMonitorState(Base):
    """Scoped account configuration and the shared local probe lease."""

    __tablename__ = "connection_monitor_states"
    __table_args__ = (
        UniqueConstraint("reseller_id", "probe_id", name="uq_monitor_state_shop_probe"),
        Index("uq_monitor_state_main_probe", "probe_id", unique=True,
              postgresql_where=text("reseller_id IS NULL")),
        Index("ix_monitor_state_lease", "probe_id", "cycle_lease_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_id: Mapped[int | None] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    probe_id: Mapped[str] = mapped_column(String(16), server_default="local")
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    pg_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pg_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    subscription_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_revision: Mapped[str] = mapped_column(String(64), server_default="")
    cycle_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cycle_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    catalog_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ConnectionMonitorTarget(Base):
    """A selected subscription config with private-by-default publication settings."""

    __tablename__ = "connection_monitor_targets"
    __table_args__ = (
        UniqueConstraint("reseller_id", "pg_host_id", name="uq_monitor_target_shop_host"),
        Index("uq_monitor_target_shop_config", "reseller_id", "subscription_key", unique=True),
        Index("uq_monitor_target_main_config", "subscription_key", unique=True,
              postgresql_where=text("reseller_id IS NULL AND subscription_key IS NOT NULL")),
        Index("uq_monitor_target_main_host", "pg_host_id", unique=True,
              postgresql_where=text("reseller_id IS NULL")),
        Index("ix_monitor_target_due", "reseller_id", "test_enabled", "next_check_at", "id"),
        Index("ix_monitor_target_public", "reseller_id", "test_enabled", "is_public", "display_order", "id"),
        Index("ix_monitor_target_lease", "reseller_id", "claim_until"),
        CheckConstraint("display_order >= 0 AND display_order <= 2147483647", name="ck_monitor_target_order"),
        CheckConstraint("endpoint_count >= 0 AND endpoint_count <= 12", name="ck_monitor_target_endpoints"),
        CheckConstraint("NOT is_public OR (test_enabled AND length(trim(public_name)) > 0)", name="ck_monitor_target_public"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_id: Mapped[int | None] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    pg_host_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subscription_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    config_name: Mapped[str] = mapped_column(String(128), server_default="")
    test_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_public: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    public_name: Mapped[str] = mapped_column(String(64), server_default="")
    display_order: Mapped[int] = mapped_column(Integer, server_default="0")
    generation: Mapped[str] = mapped_column(String(64), server_default="")
    endpoint_count: Mapped[int] = mapped_column(Integer, server_default="0")
    next_check_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    claim_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    manual_available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    manual_pending: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class ConnectionMonitorSnapshot(Base):
    """Bounded latest endpoint evidence; raw configs and credentials never belong here."""

    __tablename__ = "connection_monitor_snapshots"
    __table_args__ = (
        UniqueConstraint("target_id", "endpoint_key", "probe_id", name="uq_monitor_snapshot_endpoint"),
        Index("ix_monitor_snapshot_scope_target", "reseller_id", "target_id", "probe_id"),
        CheckConstraint("delay_ms IS NULL OR delay_ms >= 0", name="ck_monitor_snapshot_delay"),
        CheckConstraint("success_streak >= 0 AND failure_streak >= 0", name="ck_monitor_snapshot_streaks"),
        CheckConstraint("status IN ('healthy', 'degraded', 'down', 'unknown', 'not_ready', 'paused')", name="ck_monitor_snapshot_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_id: Mapped[int | None] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("connection_monitor_targets.id", ondelete="CASCADE"))
    endpoint_key: Mapped[str] = mapped_column(String(64))
    probe_id: Mapped[str] = mapped_column(String(16), server_default="local")
    generation: Mapped[str] = mapped_column(String(64), server_default="")
    status: Mapped[str] = mapped_column(String(16), server_default="unknown")
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    destination: Mapped[str | None] = mapped_column(String(32), nullable=True)
    delay_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    success_streak: Mapped[int] = mapped_column(Integer, server_default="0")
    failure_streak: Mapped[int] = mapped_column(Integer, server_default="0")
    has_observation: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    recovery_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    samples_json: Mapped[str] = mapped_column(Text, server_default="[]")


class ShopStaffAction(Base):
    """Who on a shop's staff did what, written in the same transaction as the change itself.

    ``shop_id`` is NULL for the platform shop. Ids are plain integers on purpose: the record
    outlives a deleted customer, staff member or shop.
    """

    __tablename__ = "shop_staff_actions"
    __table_args__ = (
        Index("ix_shop_staff_actions_shop_id_id", "shop_id", "id"),
        Index(
            "uq_shop_staff_actions_request_key",
            "request_key",
            unique=True,
            postgresql_where=text("request_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_kind: Mapped[str] = mapped_column(String(16))
    actor_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_label: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(48))
    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShopWalletAdjustDay(Base):
    """How much one shop's staff changed customer wallets by hand on one UTC day.

    The daily cap is enforced with a conditional UPDATE on this row, so two requests at the
    same moment cannot both pass it.
    """

    __tablename__ = "shop_wallet_adjust_days"
    __table_args__ = (UniqueConstraint("shop_id", "day", name="uq_shop_wallet_adjust_days_shop_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(Integer)
    day: Mapped[str] = mapped_column(String(10))
    used: Mapped[int] = mapped_column(BigInteger, server_default="0")


class ShopPointsAdjustDay(Base):
    """How many loyalty points one shop's staff changed by hand on one UTC day (daily cap)."""

    __tablename__ = "shop_points_adjust_days"
    __table_args__ = (UniqueConstraint("shop_id", "day", name="uq_shop_points_adjust_days_shop_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(Integer)
    day: Mapped[str] = mapped_column(String(10))
    used: Mapped[int] = mapped_column(BigInteger, server_default="0")


class ShopBroadCampaignDay(Base):
    """How many campaigns to a shop's whole audience it created on one UTC day (daily cap)."""

    __tablename__ = "shop_broad_campaign_days"
    __table_args__ = (UniqueConstraint("shop_id", "day", name="uq_shop_broad_campaign_days_shop_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(Integer)
    day: Mapped[str] = mapped_column(String(10))
    used: Mapped[int] = mapped_column(BigInteger, server_default="0")


class ShopTargetedMessageDay(Base):
    """How many group messages and campaigns to a narrower segment a shop sent on one UTC day (daily cap)."""

    __tablename__ = "shop_targeted_message_days"
    __table_args__ = (UniqueConstraint("shop_id", "day", name="uq_shop_targeted_message_days_shop_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(Integer)
    day: Mapped[str] = mapped_column(String(10))
    used: Mapped[int] = mapped_column(BigInteger, server_default="0")


class RandomDiscount(Base):
    """One active shop offer draws an unpredictable checkout reduction."""

    __tablename__ = "random_discounts"
    __table_args__ = (
        UniqueConstraint("shop_key", "active_slot", name="uq_random_discount_active"),
        UniqueConstraint("shop_key", "request_key", name="uq_random_discount_request"),
        UniqueConstraint("shop_key", "code", name="uq_random_discount_code"),
        Index("ix_random_discounts_shop_history", "shop_key", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer)
    reseller_id: Mapped[int | None] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(128))
    mode: Mapped[str] = mapped_column(String(16))
    reduction_kind: Mapped[str] = mapped_column(String(16))
    minimum: Mapped[int] = mapped_column(Integer)
    maximum: Mapped[int] = mapped_column(Integer)
    step: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    window_minutes: Mapped[int] = mapped_column(Integer)
    code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_key: Mapped[str] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    active_slot: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RandomDiscountDraw(Base):
    """Immutable amount selection, kept after cancellation to prevent repeated draws."""

    __tablename__ = "random_discount_draws"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_random_discount_draw_order"),
        Index("ix_random_draw_customer", "shop_key", "user_id", "policy_id", "base_amount", "protected_until"),
        Index("ix_random_draw_amount", "shop_key", "final_amount", "protected_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer)
    reseller_id: Mapped[int | None] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    policy_id: Mapped[int] = mapped_column(ForeignKey("random_discounts.id"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    base_amount: Mapped[int] = mapped_column(Integer)
    discount_amount: Mapped[int] = mapped_column(Integer)
    final_amount: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    protected_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RandomDiscountReservation(Base):
    """A shop cannot allocate an amount twice while its reservation is protected."""

    __tablename__ = "random_discount_reservations"
    __table_args__ = (
        UniqueConstraint("shop_key", "final_amount", name="uq_random_reservation_amount"),
        Index("ix_random_reservation_expiry", "shop_key", "protected_until"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer)
    final_amount: Mapped[int] = mapped_column(Integer)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    protected_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SwitchRevert(Base):
    """A quick switch changed for a while: the value to put back, and when (NULL = by hand).

    ``shop_id`` is 0 for the platform shop so the partial unique index can allow at most one
    pending revert per shop and setting. The revert is claimed and applied in one commit.
    """

    __tablename__ = "switch_reverts"
    __table_args__ = (
        Index("ix_switch_reverts_status_revert_at", "status", "revert_at"),
        Index(
            "uq_switch_reverts_pending",
            "shop_id",
            "setting_key",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int] = mapped_column(Integer, server_default="0")
    setting_key: Mapped[str] = mapped_column(String(64))
    set_value: Mapped[bool] = mapped_column(Boolean)
    revert_value: Mapped[bool] = mapped_column(Boolean)
    revert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scenario: Mapped[str | None] = mapped_column(String(24), nullable=True)
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OrderDiscount(Base):
    """One reduction on one order: where it came from, what it referred to and how much.

    Every reduction source writes its own line (a code, a loyalty or gift entitlement, a
    random draw, an automatic rule), so reports and per-customer limits read one table. The
    order's own ``discount_amount`` stays the total the customer saw. ``shop_key`` is 0 for the
    platform shop. ``released_at`` is set when an unpaid order gives the reduction back.
    """

    __tablename__ = "order_discounts"
    __table_args__ = (
        UniqueConstraint("order_id", "source", name="uq_order_discounts_order_source"),
        Index("ix_order_discounts_shop_source_ref", "shop_key", "source", "source_ref"),
        Index("ix_order_discounts_shop_user", "shop_key", "user_id"),
        # A once-per-customer reduction (first purchase, a rule's per-customer slot) is held by
        # at most one live line, so two concurrent checkouts cannot both take it.
        Index(
            "uq_order_discounts_live_claim",
            "shop_key",
            "user_id",
            "claim_key",
            unique=True,
            postgresql_where=text("claim_key IS NOT NULL AND released_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    shop_key: Mapped[int] = mapped_column(Integer, server_default="0")
    user_id: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16))
    source_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    amount: Mapped[int] = mapped_column(Integer)
    claim_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DiscountRule(Base):
    """A shop's automatic checkout discount: who gets it, on what, and how much.

    Rules apply when an order is created, without a code; the best matching rule of the
    order's shop wins. ``audience`` picks the customers (all, first purchase, repeat buyers,
    returning after ``audience_days`` without a purchase, or renewals within
    ``audience_days`` of expiry). ``used_count`` is claimed atomically against ``max_uses``
    and given back when an unpaid order is cancelled. ``shop_id`` NULL is the platform shop.
    """

    __tablename__ = "discount_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[int | None] = mapped_column(ForeignKey("bot_users.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    audience: Mapped[str] = mapped_column(String(16), default="all", server_default="all")
    min_purchases: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    audience_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    events: Mapped[str] = mapped_column(String(64), default="new", server_default="new")
    plan_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    mode: Mapped[str] = mapped_column(String(16), default="percent", server_default="percent")
    percent_bps: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    fixed_amount: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_per_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    min_order_amount: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    customer_max_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_uses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    used_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CouponProgram(Base):
    """A shop's automatic personal coupon: issued on an event, used like a loyalty discount.

    ``trigger`` is ``next_purchase`` (after a delivered purchase), ``referral_welcome`` (to a
    customer who joined through a referral link) or ``referral_reward`` (to the referrer after
    the friend's first delivered purchase). One row per shop and trigger; ``shop_key`` is 0 for
    the platform shop. ``win_back`` is issued by a daily job to customers without a purchase for
    ``inactive_days``.
    """

    __tablename__ = "coupon_programs"
    __table_args__ = (UniqueConstraint("shop_key", "trigger", name="uq_coupon_programs_shop_trigger"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_key: Mapped[int] = mapped_column(Integer, server_default="0")
    trigger: Mapped[str] = mapped_column(String(24))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    percent: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    max_discount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    min_purchase: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    valid_days: Mapped[int] = mapped_column(Integer, default=14, server_default="14")
    monthly_cap: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # win_back only: days since the customer's last delivered purchase.
    inactive_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class DiscountBudget(Base):
    """Automatic-rule discount a shop gave in one calendar month, checked atomically against its budget."""

    __tablename__ = "discount_budgets"
    __table_args__ = (UniqueConstraint("shop_key", "month", name="uq_discount_budget_month"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # The shop's user id, or 0 for the platform shop.
    shop_key: Mapped[int] = mapped_column(Integer)
    month: Mapped[str] = mapped_column(String(7))
    used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class AccountHold(Base):
    """An owner turned a customer or a shop off: ``applying`` -> ``held`` -> ``releasing`` -> ``released``.

    ``kind`` is ``customer`` or ``shop``. ``scope_shop_id`` is the shop a customer hold belongs to
    (0 for the platform owner's account-wide hold; for a shop hold, the shop itself). The panel
    users it turned off are its items; release turns back on only those. At most one open hold per
    target and scope (partial unique index). ``restore_*`` say what release turns back on: what was
    on before the hold, plus anything another path wanted to re-enable while the hold was open.
    """

    __tablename__ = "account_holds"
    __table_args__ = (
        Index(
            "uq_account_holds_open",
            "kind",
            "target_user_id",
            "scope_shop_id",
            unique=True,
            postgresql_where=text("status <> 'released'"),
        ),
        Index("ix_account_holds_status_id", "status", "id"),
        Index("ix_account_holds_parent", "parent_hold_id"),
        Index("ix_account_holds_admin_open", "pg_admin_username", postgresql_where=text("status <> 'released'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16))
    target_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"))
    scope_shop_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), default="applying", server_default="applying")
    parent_hold_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("account_holds.id", ondelete="CASCADE"), nullable=True
    )
    # Shop holds: the shop's panel admin and what release switches back on.
    pg_admin_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    admin_state: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    restore_shop_active: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Shop holds list the admin's panel users once (a network read), then work from the saved rows.
    items_listed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Customer holds: the block flag release puts back (it may have been on before the hold).
    restore_unblock: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    actor: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Who may release it: 0 for the platform owner, else the shop whose staff placed it.
    placed_by_shop_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lease_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AccountHoldItem(Base):
    """One panel user a hold covers: ``pending`` -> ``sending`` -> ``disabled`` | ``skipped`` | ``gone``.

    On release: ``disabled`` -> ``enabling`` -> ``restored`` | ``left`` (kept off: frozen, held by
    another open hold, or removed). ``sending`` and ``enabling`` mean the panel call may have run;
    a retry repeats the same call, which is safe because disabling or enabling twice changes nothing.
    """

    __tablename__ = "account_hold_items"
    __table_args__ = (
        UniqueConstraint("hold_id", "pg_user_id", name="uq_account_hold_items_user"),
        Index("ix_account_hold_items_pg_user", "pg_user_id"),
        Index("ix_account_hold_items_hold_state", "hold_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hold_id: Mapped[int] = mapped_column(ForeignKey("account_holds.id", ondelete="CASCADE"))
    pg_user_id: Mapped[int] = mapped_column(BigInteger)
    service_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("user_services.id", ondelete="SET NULL"), nullable=True
    )
    state: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FaqItem(Base):
    """One frequently asked question a shop shows under «پشتیبانی» as a button.

    ``reseller_id`` is the shop (NULL for the platform's own bot). ``answer`` is Telegram HTML, so
    bold text, links and premium emoji written in the bot survive. ``button_style`` NULL inherits the
    «سوال‌های متداول» color; ``""`` is the client default. The two counters only ever grow by an
    atomic ``UPDATE`` and tell staff which answers are read and which still end in a ticket.
    """

    __tablename__ = "faq_items"
    __table_args__ = (Index("ix_faq_items_shop_order", "reseller_id", "sort_order", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True
    )
    question: Mapped[str] = mapped_column(String(160))
    answer: Mapped[str] = mapped_column(Text)
    button_style: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    icon_custom_emoji_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Up to four buttons under the answer, stored like a group message's (``message_buttons``).
    buttons: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    view_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ticket_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class StartWatch(Base):
    """A staff member asked to hear when a person first starts the bot, to make them a reseller.

    ``target`` is ``id:<telegram id>`` or ``u:<lower-case username>``. The watch never grants anything:
    it only tells the watcher who matched (with the numeric id) and offers the usual make-reseller
    step, so a username that changed hands cannot slip someone into a role. At most one open watch
    per watcher and target (partial unique index); ``notified_at`` is the atomic claim.
    """

    __tablename__ = "start_watches"
    __table_args__ = (
        Index(
            "uq_start_watches_open",
            "watcher_telegram_id",
            "target",
            unique=True,
            postgresql_where=text("notified_at IS NULL"),
        ),
        Index("ix_start_watches_open_expiry", "expires_at", postgresql_where=text("notified_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    watcher_telegram_id: Mapped[int] = mapped_column(BigInteger)
    target: Mapped[str] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class OutageReport(Base):
    """One customer saying one config does not connect on one operator (an outage report).

    A report form with several configs and operators stores one row per (config, operator), so
    counts by config, operator and province stay plain ``COUNT(DISTINCT bot_user_id)`` queries.
    ``reseller_id`` is the shop whose bot took the report (``NULL`` = platform bot).
    ``is_bulk`` marks a report where the customer ticked every config they have. ``closed_at``
    is set when staff resolve the outage it belongs to: the atomic claim of the «fixed» message (a
    reporter hears it once per report), and the customer may report that config again after it.
    """

    __tablename__ = "outage_reports"
    __table_args__ = (
        Index("ix_outage_reports_host_time", "pg_host_id", "created_at"),
        Index("ix_outage_reports_shop_host_time", "reseller_id", "pg_host_id", "created_at"),
        Index("ix_outage_reports_user_host_time", "bot_user_id", "pg_host_id", "created_at"),
        Index("ix_outage_reports_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    bot_user_id: Mapped[int] = mapped_column(ForeignKey("bot_users.id"))
    pg_host_id: Mapped[int] = mapped_column(Integer)
    host_name: Mapped[str] = mapped_column(String(128), server_default="")
    operator: Mapped[str] = mapped_column(String(16))
    province: Mapped[str] = mapped_column(String(16))
    is_bulk: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class OutageIncident(Base):
    """Reports on one config grouped while they keep coming, for one shop or the whole platform.

    ``reseller_id`` ``NULL`` is the platform's incident, which counts every shop's reports (the panel
    is shared); a shop's incident counts only its own customers. At most one ``open`` incident per
    scope and config (partial unique index). It ends ``resolved`` by staff or ``expired`` when no
    report arrived within the shop's counting window. ``alert_status`` moves ``none`` -> ``pending``
    (threshold reached) -> ``sending`` (claimed before Telegram) -> ``sent``; a crash mid-send leaves
    ``review`` and is never sent again.
    """

    __tablename__ = "outage_incidents"
    __table_args__ = (
        Index(
            "uq_outage_incidents_open",
            text("coalesce(reseller_id, 0)"),
            "pg_host_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_outage_incidents_alert", "alert_status", "id"),
        Index("ix_outage_incidents_scope", "reseller_id", "status", "last_report_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reseller_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id"), nullable=True)
    pg_host_id: Mapped[int] = mapped_column(Integer)
    host_name: Mapped[str] = mapped_column(String(128), server_default="")
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_report_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    alert_status: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    alert_attempted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class AssistantModel(Base):
    """An AI model a shop connected with its own key; ``shop_id`` NULL is the platform.

    ``role`` is ``main``, ``backup`` or NULL (kept but not used); at most one model per role and shop.
    ``api_key_encrypted`` is sealed with ``secret_box`` and never shown again. ``tools_ok`` records that
    the model passed the test, which a role requires.
    """

    __tablename__ = "assistant_models"
    __table_args__ = (
        Index(
            "uq_assistant_models_role", text("coalesce(shop_id, 0)"), "role",
            unique=True, postgresql_where=text("role IS NOT NULL"),
        ),
        Index("ix_assistant_models_shop_id", "shop_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True)
    provider: Mapped[str] = mapped_column(String(16))
    base_url: Mapped[str] = mapped_column(String(255))
    model_name: Mapped[str] = mapped_column(String(128))
    api_key_encrypted: Mapped[str] = mapped_column(Text)
    role: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    tools_ok: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    test_report: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReceiptVerifier(Base):
    """The external service that reviews one shop's card receipts; ``shop_id`` NULL is the main shop.

    ``token_encrypted`` is sealed with ``secret_box`` and never shown again. ``last_outcome`` is how the last
    call ended (``receipt_verifier_config.Outcome``); NULL = not called since the service was set.
    """

    __tablename__ = "receipt_verifiers"
    __table_args__ = (Index("uq_receipt_verifiers_shop", text("coalesce(shop_id, 0)"), unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True)
    url: Mapped[str] = mapped_column(String(500))
    token_encrypted: Mapped[str] = mapped_column(Text)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    last_outcome: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    last_outcome_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AssistantMessage(Base):
    """One line of a person's chat with the assistant, deleted on use once it is 30 days old.

    ``actor_key`` names the person and the surface (bot or panel); ``chat_key`` separates their chats.
    ``cards`` is the JSON of the results shown under an answer.
    """

    __tablename__ = "assistant_messages"
    __table_args__ = (
        Index("ix_assistant_messages_actor", "actor_key", "id"),
        Index("ix_assistant_messages_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True, index=True)
    actor_key: Mapped[str] = mapped_column(String(96))
    chat_key: Mapped[str] = mapped_column(String(32))
    is_answer: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    body: Mapped[str] = mapped_column(Text)
    cards: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AssistantUsage(Base):
    """Tokens one shop used with its own AI keys in one month (``shop_key`` 0 is the platform)."""

    __tablename__ = "assistant_usage"

    shop_key: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    requests: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class AssistantAction(Base):
    """A change the assistant prepared; it is applied only after the same person taps «تأیید».

    ``actor_key`` is the person and surface it was prepared for. ``status`` moves once from ``pending`` to
    ``running`` (or ``cancelled``) by an atomic claim, then to ``done``, ``failed`` (nothing changed) or
    ``unknown`` (the outcome could not be confirmed; never repeated). ``arguments`` is the checked JSON the
    change runs with, so what was shown is exactly what is applied.
    """

    __tablename__ = "assistant_actions"
    __table_args__ = (
        Index("ix_assistant_actions_actor", "actor_key", "id"),
        Index("ix_assistant_actions_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shop_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bot_users.id", ondelete="CASCADE"), nullable=True, index=True)
    actor_key: Mapped[str] = mapped_column(String(96))
    kind: Mapped[str] = mapped_column(String(24))
    arguments: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(String(255))
    details: Mapped[str] = mapped_column(Text, default="", server_default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    result: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
