from __future__ import annotations

import asyncio
import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy import func, inspect, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.services.redact import user_safe_error
from app.services.shop_usernames import (
    USERNAME_TAKEN,
    AdminLookup,
    PanelUnreachableError,
    UsernameTakenError,
    check_chosen_shop_username,
    generate_shop_username,
    load_shop_username_affixes,
)
from app.db.models import (
    PARENT_HAS_DEFAULTS,
    BotUser,
    Order,
    OrderStatus,
    Payment,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerPlan,
    ResellerProfile,
    Role,
    UserService,
)
from app.services.admin_subscription_cleanup import delete_unheld_subscription
from app.services.db_safe import rollback_quiet
from app.services.owner_telegram_link import linked_owner_for_pg_admin
from app.services.chat_records import keeps_sent
from app.services import pasarguard
from app.services.pasarguard import PasarGuardError
from app.services.pg_access import (
    resolve_platform_pg_capabilities,
    staff_from_platform_caps,
    staff_may_delete_pg_admin,
)
from app.services.pg_admin_roles import (
    ROLE_LIST_UNREADABLE,
    apply_admin_role,
    is_missing_role_rejection,
    resolve_new_admin_role,
)
from app.services.pg_role_ceiling import new_admin_data_limit
from app.services.deposit_ledger import move_deposits_to_platform
from app.services.representative_group_roles import plan_group_limit, plan_role_id
from app.services.package_children import package_children_limit, package_lets_children
from app.services.representative_role import default_role_id
from app.services.shop_closing_errors import ShopNotClosed
from app.services.shop_payg_prices import (
    FirstPrices,
    add_first_prices,
    drop_own_prices,
    rate_lines,
    shop_prices,
)
from app.services.usage_rates import restart_usage_rates
from app.services.shop_membership import hand_account_to_platform, move_members_to_platform
from app.services.platform_identity import is_explicit_owner_staff
from app.services.renewal_carry import plan_carries_unused
from app.services.pg_panel_access import (
    close_access_warning,
    may_share_pg_credentials,
    pg_login_open,
    pg_password_follows_web,
    set_pg_panel_access,
)

logger = logging.getLogger(__name__)

# Single permission set for BOTH web panel and bot (must stay identical).
FEATURE_PERMS: list[tuple[str, str]] = [
    ("dashboard", "خانه / داشبورد"),
    ("plans", "پلن‌های فروش"),
    ("orders", "سفارش‌ها"),
    ("payments", "پرداخت‌ها و تأیید رسید"),
    ("payment_void", "ابطال پرداخت تأییدشده"),
    ("deposits", "واریزهای مصرف‌شده: جستجو و ثبت فروش دستی"),
    ("deposit_override", "پذیرفتن یا آزاد کردن واریز تکراری"),
    ("tickets", "پشتیبانی"),
    ("stats", "آمار"),
    ("demo_users", "مدیریت کاربران دمو"),
    ("customer_notes", "یادداشت و تگ ریسک مشتری"),
    ("customer_services", "اطلاعات و ویرایش سرویس مشتری"),
    ("shop_settings", "تنظیمات ربات فروشگاه"),
    ("campaigns", "کمپین‌های هدفمند فروشگاه"),
    ("broadcast", "پیام گروهی به مشتریان فروشگاه"),
    ("broadcast_links", "دکمهٔ لینک بیرونی زیر پیام‌های فروشگاه"),
    ("channel_posts", "کانال‌ها: پست و دکمه در کانال فروشگاه"),
    ("trial_users", "مشاهدهٔ کاربران تست و خریداران"),
    ("trial_users_manage", "پیام به کاربران تست"),
    ("trial_reset", "اجازهٔ تست دوباره به کاربران تست بدون خرید"),
    ("catalog_discounts", "تخفیف و کاهش قیمت فروشگاه"),
    ("random_discounts", "تخفیف تصادفی فروشگاه"),
    ("gift_codes", "کد هدیه و کد تخفیف فروشگاه"),
    ("cashback", "کش‌بک خرید فروشگاه"),
    ("referral_gifts", "هدیهٔ حجم و روز برای دعوت دوستان"),
    ("discount_rules", "تخفیف خودکار فروشگاه"),
    ("wallet_adjust", "تنظیم دستی کیف پول مشتری"),
    ("loyalty_adjust", "تغییر دستی امتیاز مشتری"),
    ("trust_adjust", "امتیاز اعتماد: ثبت رسید جعلی، برگرداندن و تغییر دستی"),
    ("customers_block", "مسدودسازی مشتری در فروشگاه"),
    ("accounts_disable", "غیرفعال‌سازی مشتری یا زیرمجموعه با همهٔ سرویس‌ها"),
    ("services_disable", "غیرفعال‌سازی تک‌سرویس مشتری با حفظ زمان"),
    ("customers_approve", "تأیید ورود مشتریان جدید"),
    ("outage_reports", "گزارش قطعی مشتریان"),
    ("loyalty", "باشگاه مشتریان"),
    ("connection_status", "مشاهدهٔ وضعیت اتصال"),
    ("connection_status_manage", "مدیریت تست اتصال"),
    ("service_import", "تأیید افزودن سرویس قبلی"),
    ("service_import_assign", "افزودن سرویس قبلی به مشتری توسط ادمین"),
    ("orders_purge", "حذف کامل سفارش‌ها و پرداخت‌ها"),
    ("finance_export", "خروجی اکسل سفارش‌ها، پرداخت‌ها و کیف پول"),
    ("emergency_service", "تأیید سرویس اضطراری مشتری"),
    ("reservations", "رزرو پلن مشتریان: مشاهده و لغو با برگشت مبلغ"),
    ("service_cleanup", "پاکسازی خودکار سرویس‌های منقضی"),
    ("miniapp", "مینی‌اپ فروشگاه برای مشتریان"),
    ("free_checkout", "دریافت رایگان سفارش خود توسط مالک فروشگاه"),
    ("custom_service_name", "نام دلخواه سرویس هنگام خرید (اجباری)"),
]

DEFAULT_FEATURE_PERMS = "dashboard,plans,orders,payments,tickets,stats,shop_settings,campaigns,loyalty,service_import,miniapp,customer_notes,customer_services,gift_codes,outage_reports"


@dataclass(frozen=True, slots=True)
class FeaturePerm:
    key: str
    label: str
    default: bool


@dataclass(frozen=True, slots=True)
class FeaturePermGroup:
    title: str
    risky: bool
    perms: tuple[FeaturePerm, ...]


# Display groups for the permission switches; every FEATURE_PERMS key is in exactly one group.
# Risky money and data actions sit in their own group and are off by default.
FEATURE_PERM_LAYOUT: tuple[tuple[str, bool, tuple[str, ...]], ...] = (
    ("فروش و سفارش", False, ("dashboard", "plans", "orders", "payments", "deposits", "stats", "custom_service_name")),
    ("مشتریان", False, ("tickets", "customer_notes", "customer_services", "service_import_assign", "demo_users",
                        "trial_users", "trial_users_manage", "trial_reset", "customers_block", "customers_approve",
                        "outage_reports")),
    ("بازاریابی و وفاداری", False, ("campaigns", "broadcast", "broadcast_links", "channel_posts", "catalog_discounts", "random_discounts", "gift_codes", "cashback",
                                   "referral_gifts", "discount_rules", "loyalty")),
    ("فروشگاه و فنی", False, ("shop_settings", "miniapp", "service_import", "connection_status",
                             "connection_status_manage")),
    ("عملیات حساس مالی", True, ("payment_void", "deposit_override", "wallet_adjust", "loyalty_adjust", "trust_adjust", "orders_purge", "finance_export", "emergency_service", "reservations", "service_cleanup", "free_checkout",
                            "accounts_disable", "services_disable")),
)


def feature_perm_groups() -> list[FeaturePermGroup]:
    """Permission switches in display groups, with the default state used when creating a plan."""
    labels = dict(FEATURE_PERMS)
    defaults = set(DEFAULT_FEATURE_PERMS.split(","))
    return [
        FeaturePermGroup(title, risky, tuple(FeaturePerm(k, labels[k], k in defaults) for k in keys))
        for title, risky, keys in FEATURE_PERM_LAYOUT
    ]

# Tabs a reseller may edit for their own shop bot
RESELLER_SETTINGS_TABS: list[tuple[str, str]] = [
    ("welcome", "خوش‌آمد و هویت"),
    ("appearance", "هویت ربات"),
    ("brand", "ظاهر و برند"),
    ("messages", "متن پیام‌ها"),
    ("buttons", "متن دکمه‌ها"),
    ("screens", "تیتر و توضیح منوها"),
    ("colors", "رنگ دکمه‌ها"),
    ("menu", "منوی ربات"),
    ("miniapp", "مینی‌اپ"),
    ("links", "لینک‌های سریع"),
    ("qr", "QR اشتراک"),
    ("limits", "قوانین و محدودیت‌ها"),
    ("service_import", "افزودن سرویس قبلی"),
    ("service_actions", "تنظیمات سرویس"),
    ("guides", "آموزش اتصال"),
    ("naming", "قالب نام‌گذاری"),
    ("customer_alerts", "اعلان‌های مشتری"),
    ("notifications", "هشدارها"),
    ("daily_report", "گزارش روزانه"),
    ("bot", "ربات اختصاصی"),
]

# Legacy shop-settings tabs moved to page modals
SHOP_SETTINGS_DOMAIN_REDIRECTS: dict[str, str] = {
    "payment": "/finance?tab=orders&settings=payment",
    "cleanup": "/finance?tab=orders&settings=cleanup",
    "supports": "/tickets?supports=1",
    "ticket_rules": "/tickets?supports=1&stab=rules",
    "loyalty": "/loyalty?tab=referral",
    "forcejoin": "/shop-settings?tab=limits",
    "terms": "/shop-settings?tab=limits",
}
SHOP_SETTINGS_DOMAIN_POST_TABS = frozenset(SHOP_SETTINGS_DOMAIN_REDIRECTS.keys())


async def get_reseller_panel_base_url(session: AsyncSession) -> str:
    """Custom reseller URL → PUBLIC_BASE_URL → http://{server_ip}:{WEB_PORT}."""
    from app.services.users import get_setting

    custom = (await get_setting(session, "reseller_panel_base_url") or "").strip().rstrip("/")
    return custom or await default_reseller_panel_base_url()


async def default_reseller_panel_base_url() -> str:
    """The representatives' panel link while no custom one is set."""
    from app.services.setup_wizard import default_panel_base_url

    # Reads certificate files, and the first call looks up the server's address.
    return await asyncio.to_thread(default_panel_base_url)


async def get_reseller_pg_panel_base_url(session: AsyncSession) -> str:
    """Custom PG panel URL for resellers → else exact PG_BASE_URL from settings."""
    from app.services.users import get_setting

    return reseller_pg_panel_url(await get_setting(session, "reseller_pg_panel_base_url") or "")


def reseller_pg_panel_url(custom: str) -> str:
    """``custom`` as a panel address, or PG_BASE_URL when it is empty."""
    from app.config import get_settings, normalize_pg_base_url

    return normalize_pg_base_url(custom.strip() or get_settings().pg_base_url or "")


def parse_perms(raw: str | None) -> list[str]:
    if not raw:
        return []
    raw = raw.strip()
    if raw.startswith("["):
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(x).strip() for x in data if str(x).strip()]
        except Exception:
            logger.debug("parse_perms: ignored failure", exc_info=True)
    allowed = {k for k, _ in FEATURE_PERMS}
    # Map legacy bot-only keys
    legacy = {"approve_receipts": "payments"}
    out: list[str] = []
    for p in raw.replace(";", ",").split(","):
        key = legacy.get(p.strip(), p.strip())
        if key in allowed and key not in out:
            out.append(key)
    return out


def parent_permission_cap(profile: object) -> frozenset[str] | None:
    """What the representative above this sub-representative may do, the most it can have; None for level 1."""
    state = inspect(profile, raiseerr=False)
    # Not read from the database yet: the shop is being made right now, with permissions checked by its maker.
    is_new = state is not None and "parent_permissions" in state.unloaded
    above = None if is_new else getattr(profile, "parent_permissions", None)
    if not isinstance(above, str):
        return None
    return frozenset(parse_perms(DEFAULT_FEATURE_PERMS if above == PARENT_HAS_DEFAULTS else above))


def with_shop_settings(perms: list[str] | None) -> list[str]:
    """Keep a usable home surface; do not force-inject the full shop ACL.

    Empty input still expands via ``normalize_feature_perms`` → defaults.
    Intentional subsets (e.g. tickets-only) must remain subsets.
    """
    out = list(perms or [])
    if "dashboard" not in out:
        out.append("dashboard")
    return out


def join_perms(items: Iterable[str] | None) -> str:
    allowed = {k for k, _ in FEATURE_PERMS}
    return ",".join(sorted({str(x).strip() for x in (items or []) if str(x).strip() in allowed}))


def normalize_feature_perms(raw: str | None) -> str:
    perms = parse_perms(raw)
    if not perms:
        perms = parse_perms(DEFAULT_FEATURE_PERMS)
    return join_perms(with_shop_settings(perms))


def has_perm(profile: ResellerProfile | None, key: str, *, role: str | None = None) -> bool:
    """Unified permission check for web + bot (authz decision layer)."""
    from app.services.authz import shop_feature_allowed

    return shop_feature_allowed(key=key, profile=profile, role=role)


def has_bot_perm(profile: ResellerProfile | None, key: str, *, role: str | None = None) -> bool:
    """Bot menu/action check — identical to web shop ACL (``web_permissions``).

    Phase D4 Q3: ``bot_permissions`` is a mirrored DB column only; decisions
    never read it (keep writing both columns in sync).
    """
    return has_perm(profile, key, role=role)


def setup_is_complete(profile: ResellerProfile | None) -> bool:
    """Reseller may log into web when credentials are provisioned (or wizard finished)."""
    if not profile or not profile.is_active:
        return False
    return bool(profile.setup_completed_at and profile.web_username and profile.web_password_hash)


async def reseller_can_review_payment(
    session: AsyncSession,
    reviewer: BotUser,
    payment: Payment,
) -> bool:
    """Shop staff on their bot: payments perm + tenancy.

    Platform admins on the main bot may only review platform-scoped payments
    (wallet top-ups / orders with no reseller_id) — never shop tenants' traffic.
    """
    from app.services.reseller_access import resolve_reseller_owner_id
    from app.services.users import current_shop_reseller_id

    shop_rid = current_shop_reseller_id()

    # Platform top-ups: only platform admin on main bot.
    # Shop-scoped top-ups (wallet_shop_id set): shop staff with payments perm.
    if payment.is_wallet_topup:
        topup_shop = (
            int(payment.wallet_shop_id)
            if getattr(payment, "wallet_shop_id", None)
            else None
        )
        if topup_shop is None:
            return reviewer.role == Role.ADMIN.value and shop_rid is None
        owner_id = await resolve_reseller_owner_id(
            session,
            reviewer,
            is_reseller_bot=shop_rid is not None,
            reseller_owner_id=shop_rid,
        )
        if not owner_id or int(owner_id) != int(topup_shop):
            return False
        profile = await get_reseller_profile(session, owner_id)
        return has_bot_perm(profile, "payments")

    order = None
    if payment.order_id:
        order = await session.get(Order, payment.order_id)

    # Platform admin on main bot: only non-shop orders
    if reviewer.role == Role.ADMIN.value and shop_rid is None:
        if order and order.reseller_id:
            return False
        return True

    owner_id = await resolve_reseller_owner_id(
        session,
        reviewer,
        is_reseller_bot=shop_rid is not None,
        reseller_owner_id=shop_rid,
    )
    if not owner_id:
        return False
    profile = await get_reseller_profile(session, owner_id)
    if not has_bot_perm(profile, "payments"):
        return False
    if not order or order.reseller_id != owner_id:
        return False
    return True


# A closed-access shop's panel password is never shown, so it can be long.
PRIVATE_PG_PASSWORD_LENGTH = 20


def plan_allows_pg_panel_access(plan: ResellerPlan | None) -> bool:
    """A plan's «دسترسی به پاسارگارد» default; no plan keeps access open."""
    if plan is None:
        return True
    value = getattr(plan, "allow_pg_panel_access", True)
    return True if value is None else bool(value)


def plan_allows_pg_login(plan: ResellerPlan | None) -> bool:
    """Whether a package lets its representatives sign in to PasarGuard itself; nobody asked, no login."""
    return plan is not None and plan_allows_pg_panel_access(plan) and getattr(plan, "pg_login_allowed", True) is not False


def _rand_password(length: int = 14) -> str:
    """PasarGuard-compatible password (Phase D1 shared generator)."""
    from app.services.credential_policy import generate_compliant_password

    return generate_compliant_password(length)


async def apply_reseller_panel_password(
    session: AsyncSession,
    profile: ResellerProfile,
    password: str,
    *,
    sync_pg: bool = True,
) -> None:
    """Set web panel password and optionally the linked Pasarguard admin password (same secret)."""
    from app.services.credential_policy import validate_password_strength
    from app.services.pasarguard import get_pg, reset_pg
    # Import cycle: that module needs the panel access switch, which needs this one.
    from app.services.representative_passwords import set_own_admin_password
    from app.services.secret_box import encrypt_secret
    from app.services.web_auth import hash_password

    pwd = (password or "").strip()
    if not pwd:
        raise ValueError("رمز عبور الزامی است")
    ok, err = validate_password_strength(pwd, username=profile.web_username or profile.pg_admin_username)
    if not ok:
        raise ValueError(err)
    profile.web_password_hash = hash_password(pwd)
    if not sync_pg or not pg_password_follows_web(profile) or not (profile.pg_admin_username or "").strip():
        return
    enc = encrypt_secret(pwd)
    if not enc:
        raise ValueError("رمز‌گذاری رمز پاسارگارد ناموفق بود — دوباره تلاش کنید")
    from app.services.org_principals import get_principal_by_reseller_profile

    linked = await get_principal_by_reseller_profile(session, int(profile.id))
    if (
        linked is not None
        and str(getattr(linked, "status", "") or "") == "active"
        and (
            (linked.pg_password_enc or "").strip()
            or (getattr(linked, "pg_api_key_enc", None) or "").strip()
        )
        and int(getattr(linked, "depth", -1) or -1) in (1, 2)
    ):
        from app.services.pasarguard import get_pg_for_principal, invalidate_pg_principal_cache

        try:
            client = await get_pg_for_principal(session, principal_id=int(linked.id))
            await set_own_admin_password(client, profile.pg_admin_username, pwd)
        except Exception as e:
            raise ValueError(f"به‌روزرسانی رمز پاسارگارد ناموفق: {user_safe_error(e)}") from e
        linked.pg_password_enc = enc
        profile.pg_admin_password_enc = None
        try:
            invalidate_pg_principal_cache(int(linked.id))
        except Exception:
            logger.debug("apply_reseller_panel_password: ignored failure", exc_info=True)
        return
    if (profile.pg_admin_password_enc or "").strip() or (
        getattr(profile, "pg_api_key_enc", None) or ""
    ).strip():
        from app.services.pasarguard import get_pg_for_reseller, invalidate_pg_reseller_cache

        try:
            client = await get_pg_for_reseller(session, int(profile.user_id))
            await set_own_admin_password(client, profile.pg_admin_username, pwd)
        except Exception as e:
            raise ValueError(f"به‌روزرسانی رمز پاسارگارد ناموفق: {user_safe_error(e)}") from e
        profile.pg_admin_password_enc = enc
        try:
            invalidate_pg_reseller_cache(int(profile.user_id))
        except Exception:
            logger.debug("apply_reseller_panel_password: ignored failure", exc_info=True)
        return
    # Owner-panel shop with no stored tenant secret — Owner provisioning only.
    profile.pg_admin_password_enc = enc
    try:
        await get_pg().modify_admin(profile.pg_admin_username, {"password": pwd})
    except Exception as e:
        raise ValueError(f"به‌روزرسانی رمز پاسارگارد ناموفق: {user_safe_error(e)}") from e
    # Drop cached PG clients so next shop op uses the new password
    try:
        reset_pg()
    except Exception:
        logger.debug("apply_reseller_panel_password: ignored failure", exc_info=True)


async def apply_reseller_pg_api_key(
    session: AsyncSession,
    profile: ResellerProfile,
    *,
    api_key: str | None = None,
    clear: bool = False,
) -> None:
    """Store or clear the shop's PasarGuard admin API key (encrypted).

    When a linked OrgPrincipal holds the credential SoT, the key is written
    there and the profile column is cleared. Raises ``ValueError`` on failure.
    """
    from app.services.org_principals import get_principal_by_reseller_profile
    from app.services.pasarguard import (
        invalidate_pg_principal_cache,
        invalidate_pg_reseller_cache,
    )
    from app.services.secret_box import encrypt_secret

    linked = await get_principal_by_reseller_profile(session, int(profile.id))

    if clear:
        if linked is not None and int(getattr(linked, "depth", -1) or -1) in (1, 2):
            linked.pg_api_key_enc = None
            try:
                invalidate_pg_principal_cache(int(linked.id))
            except Exception:
                logger.debug("apply_reseller_pg_api_key: ignored failure", exc_info=True)
        profile.pg_api_key_enc = None
        try:
            invalidate_pg_reseller_cache(int(profile.user_id))
        except Exception:
            logger.debug("apply_reseller_pg_api_key: ignored failure", exc_info=True)
        return

    raw = (api_key or "").replace("\r", "").strip()
    if not raw:
        return
    if len(raw) < 16:
        raise ValueError(
            "کلید API پاسارگارد کوتاه است — مقدار کامل را از پنل پاسارگارد کپی کنید"
        )
    enc = encrypt_secret(raw)
    if not enc:
        raise ValueError(
            "رمز‌گذاری کلید API ناموفق بود — تنظیمات رمزنگاری سرور را بررسی کنید"
        )
    if (
        linked is not None
        and str(getattr(linked, "status", "") or "") == "active"
        and int(getattr(linked, "depth", -1) or -1) in (1, 2)
        and (linked.pg_username or "").strip()
    ):
        linked.pg_api_key_enc = enc
        profile.pg_api_key_enc = None
        try:
            invalidate_pg_principal_cache(int(linked.id))
        except Exception:
            logger.debug("apply_reseller_pg_api_key: ignored failure", exc_info=True)
        try:
            invalidate_pg_reseller_cache(int(profile.user_id))
        except Exception:
            logger.debug("apply_reseller_pg_api_key: ignored failure", exc_info=True)
        return
    profile.pg_api_key_enc = enc
    try:
        invalidate_pg_reseller_cache(int(profile.user_id))
    except Exception:
        logger.debug("apply_reseller_pg_api_key: ignored failure", exc_info=True)


async def get_reseller_profile(session: AsyncSession, user_id: int) -> ResellerProfile | None:
    from sqlalchemy.orm import selectinload

    result = await session.execute(
        select(ResellerProfile)
        .options(selectinload(ResellerProfile.plan))
        .where(ResellerProfile.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def list_active_reseller_plans(
    session: AsyncSession,
    *,
    billing_mode: str | None = None,
    plan_kind: str | None = "subscription",
) -> list[ResellerPlan]:
    """Active reseller packages. Optionally filter by ``fixed`` / ``payg`` and kind.

    Default ``plan_kind=subscription`` so apply / grant lists exclude addon packs.
    Pass ``plan_kind=None`` to include every kind.
    """
    from app.services.billing import BILLING_MODE_FIXED, BILLING_MODE_PAYG

    q = select(ResellerPlan).where(ResellerPlan.is_active.is_(True))
    if plan_kind is not None:
        q = q.where(ResellerPlan.plan_kind == str(plan_kind))
    if billing_mode is not None:
        mode = str(billing_mode).strip().lower()
        if mode not in {BILLING_MODE_FIXED, BILLING_MODE_PAYG}:
            mode = BILLING_MODE_FIXED
        q = q.where(ResellerPlan.billing_mode == mode)
    result = await session.execute(q.order_by(ResellerPlan.sort_order, ResellerPlan.id))
    return list(result.scalars().all())


async def grantable_reseller_plan(session: AsyncSession, plan_id: int) -> ResellerPlan:
    """An active subscription package a staff member may grant a new reseller."""
    plan = await session.get(ResellerPlan, int(plan_id))
    if plan is None or not plan.is_active or plan.plan_kind != "subscription":
        raise ValueError("پلن نمایندگی نامعتبر یا غیرفعال است")
    return plan


PLAN_GRANT_OWNER_ONLY = "فقط مالک می‌تواند پلن نمایندگی انتخاب کند"


async def reseller_plan_from_form(session: AsyncSession, staff: dict | None, raw: object) -> ResellerPlan | None:
    """The package chosen on the users page, or ``None`` when none was chosen.

    A package grants its own permissions, limits and panel role, so only the owner may pick one;
    the form hides the field from everyone else, and this refuses a hand-made request too.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    if not is_explicit_owner_staff(staff):
        raise ValueError(PLAN_GRANT_OWNER_ONLY)
    if not text.isascii() or not text.isdigit():
        raise ValueError("پلن نمایندگی نامعتبر یا غیرفعال است")
    return await grantable_reseller_plan(session, int(text))


def normalize_reseller_billing_mode(raw: str | None) -> str:
    from app.services.billing import BILLING_MODE_FIXED, BILLING_MODE_PAYG

    mode = str(raw or "").strip().lower()
    return mode if mode in {BILLING_MODE_FIXED, BILLING_MODE_PAYG} else BILLING_MODE_FIXED


def reseller_billing_mode_label(mode: str | None) -> str:
    from app.services.billing import BILLING_MODE_PAYG

    return "مصرفی" if normalize_reseller_billing_mode(mode) == BILLING_MODE_PAYG else "ثابت"


def reseller_plan_mode_of(plan: ResellerPlan | None) -> str:
    return normalize_reseller_billing_mode(getattr(plan, "billing_mode", None) if plan else None)


def format_reseller_plan_apply_detail(plan: ResellerPlan, *, currency: str) -> str:
    """Type-specific Persian body for apply / review screens."""
    import html

    from app.services.billing import BILLING_MODE_PAYG
    from app.services.formatting import format_toman
    from app.services.pg_admin_subscription import EXTRA_GB, EXTRA_USERS, is_addon_plan, plan_keeps_extra, plan_kind_of
    # Local like the import above: pg_admin_subscription -> billing -> reseller_access -> this module.
    from app.services.reseller_plan_capacity import capacity_summary, has_capacity_fields

    desc = html.escape((plan.description or "").strip() or "بدون توضیح")
    name = html.escape((plan.name or "").strip() or "—")
    if is_addon_plan(plan):
        kind = plan_kind_of(plan)
        if kind == "addon_users":
            qty = int(getattr(plan, "addon_users", 0) or 0)
            qty_line = f"تعداد کاربر: <b>+{qty}</b>"
            kind_label = "بسته کاربر"
        else:
            qty = int(getattr(plan, "addon_gb", 0) or 0)
            qty_line = f"حجم: <b>+{qty} گیگ</b>"
            kind_label = "بسته حجم"
        return "\n".join(
            [
                f"<b>{name}</b>",
                desc,
                "",
                f"نوع: <b>{kind_label}</b>",
                qty_line,
                f"قیمت بسته: <b>{format_toman(plan.price, currency) if plan.price else 'رایگان'}</b>",
                "بدون گروه/نقش/نام‌گذاری سرویس — فقط برای نمایندگان با اشتراک فعال.",
            ]
        )

    mode = reseller_plan_mode_of(plan)
    lines = [
        f"<b>{name}</b>",
        desc,
        "",
        f"نوع: <b>{reseller_billing_mode_label(mode)}</b>",
        f"قیمت ورود: <b>{format_toman(plan.price, currency) if plan.price else 'رایگان'}</b>",
    ]
    if has_capacity_fields(plan):
        lines.extend(capacity_summary(plan, currency=currency))
    if mode == BILLING_MODE_PAYG:
        rate = int(getattr(plan, "price_per_gb", 0) or 0)
        lines.append(
            f"نرخ مصرف: <b>{format_toman(rate, currency) if rate else '—'} / گیگ</b>"
        )
    else:
        if bool(getattr(plan, "allow_buy_extra", False)):
            eg = int(getattr(plan, "extra_gb_price", 0) or 0)
            eu = int(getattr(plan, "extra_user_price", 0) or 0)
            lines.append(
                "خرید اضافه: <b>فعال</b> "
                f"(گیگ {format_toman(eg, currency) if eg else '—'} · "
                f"کاربر {format_toman(eu, currency) if eu else '—'})"
            )
        carry_period = bool(getattr(plan, "carry_remaining_period", True))
        carry_volume = plan_carries_unused(plan)
        keep_gb = plan_keeps_extra(plan, EXTRA_GB)
        keep_users = plan_keeps_extra(plan, EXTRA_USERS)
        lines.append(
            "زمان مانده در تمدید: <b>"
            + ("منتقل می‌شود" if carry_period else "منتقل نمی‌شود")
            + "</b> · حجم مانده: <b>"
            + ("منتقل می‌شود" if carry_volume else "منتقل نمی‌شود")
            + "</b>"
        )
        lines.append(
            "حجم اضافه در تمدید: <b>" + ("حفظ می‌شود" if keep_gb else "پاک می‌شود") + "</b> · "
            "کاربر اضافه در تمدید: <b>" + ("حفظ می‌شود" if keep_users else "پاک می‌شود") + "</b>"
        )
    if package_lets_children(plan):
        limit = package_children_limit(plan)
        lines.append(f"ساخت زیرمجموعه: <b>{f'تا {limit} نفر' if limit else 'دارد'}</b>")
    groups = (getattr(plan, "pg_group_ids", None) or "").strip()
    lines.append(
        f"گروه‌های پاسارگارد: <code>{html.escape(groups) if groups else '—'}</code>"
        + (" (محدود به همین‌ها)" if plan_group_limit(plan) else "")
    )
    role_id = getattr(plan, "pg_role_id", None)
    lines.append(
        f"نقش پاسارگارد: <code>{html.escape(str(role_id)) if role_id else 'نقش آمادهٔ نماینده'}</code>"
    )
    return "\n".join(lines)


async def list_reseller_plans(session: AsyncSession) -> list[ResellerPlan]:
    result = await session.execute(
        select(ResellerPlan).order_by(ResellerPlan.sort_order, ResellerPlan.id)
    )
    return list(result.scalars().all())


CURRENT_CAPACITY_PLAN_NAME = "ظرفیت فعلی"
CURRENT_CAPACITY_PLAN_KIND = "current_capacity"
CURRENT_CAPACITY_PLAN_DESCRIPTION = (
    "سقف حجم و کاربر را از همین ادمین پاسارگارد می‌خواند و عوض نمی‌کند. "
    "فقط برای اعطای نماینده به ادمین از قبل موجود — برای ساخت نمایندهٔ جدید پلن دیگری بزنید."
)


async def ensure_current_capacity_reseller_plan(session: AsyncSession) -> ResellerPlan:
    """Idempotent seed of the system «ظرفیت فعلی» grant plan (singleton)."""
    from app.services.pg_admin_subscription import PLAN_KIND_CURRENT_CAPACITY

    result = await session.execute(
        select(ResellerPlan)
        .where(ResellerPlan.plan_kind == PLAN_KIND_CURRENT_CAPACITY)
        .order_by(ResellerPlan.id)
    )
    rows = list(result.scalars().all())
    if rows:
        plan = rows[0]
        # Heal drift on the singleton; never invent a second row.
        changed = False
        if not bool(getattr(plan, "is_system", False)):
            plan.is_system = True
            changed = True
        if not bool(plan.is_active):
            plan.is_active = True
            changed = True
        if bool(plan.create_pg_admin):
            plan.create_pg_admin = False
            changed = True
        if int(getattr(plan, "included_gb", 0) or 0) != 0:
            plan.included_gb = 0
            changed = True
        if int(getattr(plan, "included_users", 0) or 0) != 0:
            plan.included_users = 0
            changed = True
        if str(getattr(plan, "billing_mode", "") or "").lower() != "fixed":
            plan.billing_mode = "fixed"
            changed = True
        if (plan.name or "").strip() != CURRENT_CAPACITY_PLAN_NAME:
            plan.name = CURRENT_CAPACITY_PLAN_NAME
            changed = True
        for dup in rows[1:]:
            # Extra current_capacity rows are invalid — deactivate, never delete
            # (may still be referenced by subscriptions).
            if dup.is_active or not getattr(dup, "is_system", False):
                dup.is_active = False
                dup.is_system = True
                changed = True
        if changed:
            await session.flush()
        return plan

    plan = ResellerPlan(
        name=CURRENT_CAPACITY_PLAN_NAME,
        description=CURRENT_CAPACITY_PLAN_DESCRIPTION,
        price=0,
        can_approve_receipts=True,
        web_permissions=DEFAULT_FEATURE_PERMS,
        bot_permissions=DEFAULT_FEATURE_PERMS,
        create_pg_admin=False,
        create_web_access=True,
        share_pg_panel_url=False,
        pg_role_id=None,
        billing_mode="fixed",
        price_per_gb=0,
        pg_group_ids=None,
        plan_kind=CURRENT_CAPACITY_PLAN_KIND,
        duration_days=0,
        included_gb=0,
        included_users=0,
        addon_gb=0,
        addon_users=0,
        renew_pricing_mode="fixed",
        allow_buy_extra=False,
        extra_gb_price=0,
        extra_user_price=0,
        renew_price=0,
        button_style=None,
        category_id=None,
        is_system=True,
        is_active=True,
        sort_order=-100,
    )
    session.add(plan)
    await session.flush()
    return plan


async def make_reseller(
    session: AsyncSession,
    user: BotUser,
    *,
    can_approve_receipts: bool = False,
    pg_admin_username: str | None = None,
    pg_admin_password_enc: str | None = None,
    pg_role_id: int | None = None,
    web_username: str | None = None,
    web_password_hash: str | None = None,
    web_permissions: str | None = None,
    bot_permissions: str | None = None,
    plan_id: int | None = None,
    billing_mode: str | None = None,
    issue_setup_token: bool = False,
    confirm_mode_change: bool = False,
    watermark_bytes: int | None = None,
    first_prices: FirstPrices | None = None,
) -> ResellerProfile:
    user.role = Role.RESELLER.value
    result = await session.execute(
        select(ResellerProfile).where(ResellerProfile.user_id == user.id)
    )
    profile = result.scalar_one_or_none()
    # Force web/bot permissions identical
    perms = normalize_feature_perms(web_permissions or bot_permissions)
    if can_approve_receipts and "payments" not in parse_perms(perms):
        perms = join_perms(parse_perms(perms) + ["payments"])
    approve = "payments" in parse_perms(perms)
    mode = (billing_mode or "").strip().lower()
    if mode not in {"fixed", "payg"}:
        mode = None

    mode_change = None
    if profile:
        profile.can_approve_receipts = approve
        if mode:
            # billing_mode imports billing, which imports this module's dependents.
            from app.services.billing_mode import (
                ModeChange,
                apply_mode_fields,
                assert_mode_change_confirmed,
                normalize_mode,
            )

            change = ModeChange(previous=normalize_mode(profile.billing_mode), new=mode)
            if change.changed:
                if profile.is_active:
                    assert_mode_change_confirmed(change.previous, mode, confirmed=confirm_mode_change)
                apply_mode_fields(profile, mode, watermark_bytes=watermark_bytes)
                await restart_usage_rates(session, int(user.id))
                mode_change = change
        if pg_admin_username is not None:
            profile.pg_admin_username = pg_admin_username
        if pg_admin_password_enc is not None:
            profile.pg_admin_password_enc = pg_admin_password_enc
        if pg_role_id is not None:
            profile.pg_role_id = pg_role_id
        if web_username:
            profile.web_username = web_username
        if web_password_hash:
            profile.web_password_hash = web_password_hash
        profile.web_permissions = perms
        profile.bot_permissions = perms
        if profile.plan_id != plan_id:
            profile.can_create_children = False  # From here on the new package decides.
        profile.plan_id = plan_id
        profile.is_active = True
    else:
        profile = ResellerProfile(
            user_id=user.id,
            can_approve_receipts=approve,
            billing_mode=mode or "fixed",
            billing_watermark_bytes=int(watermark_bytes or 0),
            pg_admin_username=pg_admin_username,
            pg_admin_password_enc=pg_admin_password_enc,
            pg_role_id=pg_role_id,
            web_username=web_username,
            web_password_hash=web_password_hash,
            web_permissions=perms,
            bot_permissions=perms,
            plan_id=plan_id,
            allow_volume_oversell=False,
        )
        session.add(profile)
        # The same person may have been a representative before; that one's traffic and prices are not this one's.
        await restart_usage_rates(session, int(user.id))
        await drop_own_prices(session, int(user.id))
    if first_prices is not None:
        add_first_prices(session, int(user.id), first_prices)

    if issue_setup_token:
        # Legacy flag: web credentials unlock the panel; bot token is set in web dashboard.
        # Do not mint one-time /rsetup links anymore.
        has_web = bool(
            (web_username or profile.web_username)
            and (web_password_hash or profile.web_password_hash)
        )
        if has_web:
            profile.setup_completed_at = datetime.now(timezone.utc)
            profile.setup_token = None
            profile.setup_token_expires = None
        else:
            profile.setup_completed_at = None
    elif profile.web_username and profile.web_password_hash and not profile.setup_completed_at:
        profile.setup_completed_at = datetime.now(timezone.utc)
        profile.setup_token = None
        profile.setup_token_expires = None

    await session.flush()
    from app.services.org_principals import bind_reseller_profile_principal

    # Fresh install: map this shop to its depth-1 Principal now (idempotent).
    await bind_reseller_profile_principal(session, profile)
    final_mode = str(profile.billing_mode or "fixed").lower()
    await session.commit()
    if final_mode == "payg" or mode_change is not None:
        from app.services.billing_mode import ModeChange, finish_mode_change

        await finish_mode_change(
            session,
            profile,
            mode_change or ModeChange(previous=final_mode, new=final_mode),
        )
    await session.refresh(profile)
    return profile


# Packs of extra volume or users that a representative adds to its package; any other kind is a package.
PACK_PLAN_KINDS = frozenset({"addon_volume", "addon_users"})
OPEN_APPLICATION_STATUSES = frozenset(
    {
        ResellerApplicationStatus.PENDING_PAYMENT.value,
        ResellerApplicationStatus.AWAITING_APPROVAL.value,
        # In-flight approve still blocks a second application from the same user.
        ResellerApplicationStatus.PROVISIONING.value,
    }
)

# ``ResellerApplication.kind`` of a sub-representative that pays for its next period.
RENEWAL_APPLICATION = "renewal"

# What staff may still reject: during ``provisioning`` the panel admin may already exist.
_DECIDABLE_APPLICATION_STATUSES = frozenset(
    {ResellerApplicationStatus.PENDING_PAYMENT.value, ResellerApplicationStatus.AWAITING_APPROVAL.value}
)
_CLOSED_APPLICATION_STATUSES = frozenset(
    {ResellerApplicationStatus.REJECTED.value, ResellerApplicationStatus.CANCELLED.value}
)

# Stuck ``provisioning`` may be reclaimed only after this lease (AGENTS.md lease+expiry).
PROVISION_LEASE = timedelta(minutes=5)
_TIMEOUT_STATUS = 408


class PanelOutcomeUnknown(ValueError):
    """The panel may have created the shop's admin, so provisioning must not be repeated blindly."""


def is_definite_panel_refusal(exc: BaseException) -> bool:
    """A 4xx answer from PasarGuard (other than a timeout) means the panel created nothing."""
    status = getattr(exc, "status_code", None)
    if not isinstance(exc, PasarGuardError) or not isinstance(status, int):
        return False
    return 400 <= status < 500 and status != _TIMEOUT_STATUS
ALREADY_RESELLER = "این کاربر از قبل نماینده فعال دارد"

# Order statuses that mean the linked reseller-app checkout is dead.
_DEAD_ORDER_STATUSES = frozenset(
    {
        OrderStatus.CANCELLED.value,
        OrderStatus.REJECTED.value,
    }
)


async def release_stale_pending_payment_apps(
    session: AsyncSession, *, user_id: int | None = None
) -> int:
    """Cancel ``pending_payment`` apps whose linked order is already dead.

    Heals the stuck state where checkout failed/cancelled but the application
    row still blocked «یک درخواست باز دارید».
    """
    q = select(ResellerApplication).where(
        ResellerApplication.status == ResellerApplicationStatus.PENDING_PAYMENT.value
    )
    if user_id is not None:
        q = q.where(ResellerApplication.user_id == int(user_id))
    apps = list((await session.execute(q)).scalars().all())
    order_ids = {int(app.order_id) for app in apps if app.order_id}
    orders = {
        int(order.id): order
        for order in (await session.scalars(select(Order).where(Order.id.in_(order_ids)))).all()
    } if order_ids else {}
    released = 0
    for app in apps:
        order = orders.get(int(app.order_id or 0))
        if order is None or (order.status or "") in _DEAD_ORDER_STATUSES:
            app.status = ResellerApplicationStatus.CANCELLED.value
            if not (app.admin_note or "").strip():
                app.admin_note = "auto-cancelled: linked order missing or closed"
            released += 1
    if released:
        await session.flush()
    return released


async def cancel_application_for_order(
    session: AsyncSession,
    order: Order,
    *,
    reason: str | None = None,
    commit: bool = False,
) -> ResellerApplication | None:
    """If order is a reseller apply checkout, close its ``pending_payment`` app."""
    note = (order.note or "").strip()
    if not note.startswith("reseller_app:"):
        return None
    try:
        app_id = int(note.split(":", 1)[1])
    except ValueError:
        return None
    app = await session.get(ResellerApplication, app_id)
    if not app:
        return None
    if app.status != ResellerApplicationStatus.PENDING_PAYMENT.value:
        return None
    app.status = ResellerApplicationStatus.CANCELLED.value
    note_txt = (reason or "").strip() or "linked order cancelled"
    if not (app.admin_note or "").strip():
        app.admin_note = note_txt
    if commit:
        await session.commit()
        await session.refresh(app)
    else:
        await session.flush()
    return app


async def check_requested_username(session: AsyncSession, raw: str | None) -> str | None:
    """Refuse a name already used or asked for in another open application.

    The panel is asked too, but only approval needs it to answer: approval checks again.
    """
    if not (raw or "").strip():
        return None
    affixes = await load_shop_username_affixes(session)
    try:
        username = await check_chosen_shop_username(
            session, str(raw), affixes=affixes, panel=pasarguard.get_pg()
        )
    except PanelUnreachableError:
        username = await check_chosen_shop_username(session, str(raw), affixes=affixes, panel=None)
    asked_before = await session.scalar(
        select(ResellerApplication.id)
        .where(
            func.lower(ResellerApplication.requested_username) == username,
            ResellerApplication.status.in_(OPEN_APPLICATION_STATUSES),
        )
        .limit(1)
    )
    if asked_before is not None:
        raise UsernameTakenError(USERNAME_TAKEN)
    return username


async def lock_applicant(session: AsyncSession, user_id: int) -> None:
    """Two taps at once would open, and charge for, two applications: the second waits here and is refused."""
    await session.execute(select(BotUser.id).where(BotUser.id == int(user_id)).with_for_update())
    await assert_no_open_application(session, int(user_id))


async def assert_no_open_application(session: AsyncSession, user_id: int) -> None:
    open_id = await session.scalar(
        select(ResellerApplication.id)
        .where(
            ResellerApplication.user_id == user_id,
            ResellerApplication.status.in_(OPEN_APPLICATION_STATUSES),
        )
        .limit(1)
    )
    if open_id is not None:
        raise ValueError("یک درخواست باز دارید؛ تا رسیدگی صبر کنید")


async def create_application(
    session: AsyncSession,
    *,
    user: BotUser,
    plan: ResellerPlan,
    note: str | None = None,
    requested_username: str | None = None,
) -> tuple[ResellerApplication, Order | None]:
    """Open an application; ``requested_username`` is the final shop name the applicant chose."""
    from app.services.reseller_access import is_representative  # import cycle: it reads profiles from here

    if await is_representative(session, user):
        raise ValueError("شما هم‌اکنون نماینده هستید")
    if user.role == Role.ADMIN.value:
        raise ValueError("ادمین نیاز به درخواست نمایندگی ندارد")

    from app.services.billing import BillingError, assert_payg_purchase_wallet

    if reseller_plan_mode_of(plan) == "payg":
        from app.services.billing import require_billable_payg_plan

        require_billable_payg_plan(plan)
        try:
            await assert_payg_purchase_wallet(session, int(user.wallet_balance or 0))
        except BillingError as e:
            raise ValueError(e.message) from e

    # Clear orphan pending_payment rows (order cancelled/rejected) before the lock check.
    await release_stale_pending_payment_apps(session, user_id=int(user.id))

    await assert_no_open_application(session, int(user.id))
    username = await check_requested_username(session, requested_username)
    await lock_applicant(session, int(user.id))
    app = ResellerApplication(user_id=user.id, plan_id=plan.id, requested_username=username, note=note)
    return app, await save_application(session, app, amount=int(plan.price))


async def save_application(session: AsyncSession, app: ResellerApplication, *, amount: int) -> Order | None:
    """Store a new application with the order that pays for it, when it costs something. Commits."""
    app.status = (
        ResellerApplicationStatus.PENDING_PAYMENT if amount > 0 else ResellerApplicationStatus.AWAITING_APPROVAL
    ).value
    session.add(app)
    await session.flush()

    order = None
    if amount > 0:
        order = Order(
            user_id=app.user_id,
            reseller_id=app.shop_id,
            plan_id=None,
            amount=amount,
            status=OrderStatus.PENDING.value,
            note=f"reseller_app:{app.id}",
        )
        session.add(order)
        await session.flush()
        app.order_id = order.id

    await session.commit()
    await session.refresh(app)
    if order:
        await session.refresh(order)
    return order


async def get_application(session: AsyncSession, app_id: int) -> ResellerApplication | None:
    """An application to the platform; one made to a shop is that shop's alone (``child_applications``)."""
    result = await session.execute(
        select(ResellerApplication)
        .options(
            selectinload(ResellerApplication.user),
            selectinload(ResellerApplication.plan),
        )
        .where(ResellerApplication.id == app_id, ResellerApplication.shop_id.is_(None))
    )
    return result.scalar_one_or_none()


async def list_applications(
    session: AsyncSession,
    *,
    status: str | None = None,
    statuses: list[str] | tuple[str, ...] | None = None,
    limit: int = 100,
) -> list[ResellerApplication]:
    q = (
        select(ResellerApplication)
        .options(
            selectinload(ResellerApplication.user),
            selectinload(ResellerApplication.plan),
        )
        .where(ResellerApplication.shop_id.is_(None))
        .order_by(ResellerApplication.id.desc())
        .limit(limit)
    )
    if statuses:
        q = q.where(ResellerApplication.status.in_(list(statuses)))
    elif status:
        q = q.where(ResellerApplication.status == status)
    result = await session.execute(q)
    return list(result.scalars().all())


async def list_open_applications(
    session: AsyncSession, *, limit: int = 100
) -> list[ResellerApplication]:
    """Apps that block a new apply: awaiting payment or awaiting admin review."""
    return await list_applications(
        session,
        statuses=OPEN_APPLICATION_STATUSES,
        limit=limit,
    )


async def _refund_unservable_application(
    session: AsyncSession, app: ResellerApplication, order: Order
) -> bool:
    """Give the fee back when the paid application was closed meanwhile or its applicant already has a shop.

    The amount is left on ``order._reseller_app_refunded`` for the message to the applicant.
    """
    # Local import: stuck_order_resolution reaches orders, which imports this module.
    from app.services.stuck_order_resolution import refund_closed_application

    closed = app.status in _CLOSED_APPLICATION_STATUSES
    if not closed and app.kind == RENEWAL_APPLICATION:
        return False
    if not closed and app.status in _DECIDABLE_APPLICATION_STATUSES:
        profile = await get_reseller_profile(session, int(app.user_id))
        if profile is None or not profile.is_active or not (profile.pg_admin_username or "").strip():
            return False
        app.status = ResellerApplicationStatus.CANCELLED.value
        app.admin_note = app.admin_note or "applicant already had a shop when the fee was paid"
    elif not closed:
        return False
    refunded = await refund_closed_application(session, app, reason="application not open")
    await session.commit()
    await session.refresh(order)
    order.__dict__["_reseller_app_refunded"] = refunded
    return True


async def settle_application_order(session: AsyncSession, order: Order) -> Order:
    """Finish a paid application order: start the shop (or queue the review), or keep it refunded."""
    await mark_application_paid(session, order)
    if "_reseller_app_refunded" in order.__dict__:
        return order
    order.status = OrderStatus.DELIVERED.value
    await session.commit()
    await session.refresh(order)
    return order


async def mark_application_paid(session: AsyncSession, order: Order) -> ResellerApplication | None:
    """Mark reseller application paid, then auto-approve (provision) when possible.

    After payment, plan + agency are activated in one step — no second admin click.
    When the panel refuses, the app returns to ``awaiting_approval`` for a manual
    approve; when the outcome is unknown it stays ``provisioning`` until its lease ends.
    Plaintext credentials (when provisioned) are attached as
    ``order._reseller_app_creds`` and a safe failure reason as
    ``order._reseller_app_error`` for the delivery / notify layer.
    """
    note = order.note or ""
    if not note.startswith("reseller_app:"):
        return None
    try:
        app_id = int(note.split(":", 1)[1])
    except ValueError:
        return None
    app = await session.get(ResellerApplication, app_id)
    if not app:
        return None
    if await _refund_unservable_application(session, app, order):
        return app
    if app.status == ResellerApplicationStatus.PENDING_PAYMENT.value:
        app.status = ResellerApplicationStatus.AWAITING_APPROVAL.value
        await session.commit()
        await session.refresh(app)

    if app.shop_id is not None:
        # Local import: the sub-representative services import this module.
        from app.services.child_application_decisions import carry_out_paid

        await carry_out_paid(session, app, order)
        return app

    if app.status == ResellerApplicationStatus.AWAITING_APPROVAL.value:
        try:
            base = await get_reseller_panel_base_url(session)
            creds = await approve_application(
                session,
                app,
                reviewer_tg=None,
                panel_base_url=base,
                admin_note="auto-approved after payment",
            )
            await session.refresh(app)
            if isinstance(creds, dict):
                order.__dict__["_reseller_app_creds"] = creds
        except Exception as exc:  # noqa: BLE001 - payment stands; the app is left for staff review
            logger.exception("auto-approve reseller application %s after payment failed", app_id)
            await rollback_quiet(session)
            order.__dict__["_reseller_app_error"] = user_safe_error(exc)
    return app


async def _start_new_subscription(
    session: AsyncSession, plan: ResellerPlan, profile: ResellerProfile, pg_username: str
) -> None:
    """Record the package's period and capacity for a just-created admin.

    The admin already carries the package's limits from its creation, so when pushing them again
    fails (panel timeout) the subscription is still recorded locally; it is never left unlimited
    and never without an expiry.
    """
    # Function-local: pg_admin_subscription imports billing, which imports this module.
    from app.services.pg_admin_subscription import start_or_refresh_subscription

    try:
        await start_or_refresh_subscription(
            session, pg_username=pg_username, plan=plan, reset_extras=True, apply_pg_limits=True,
        )
        await session.commit()
        return
    except Exception:  # noqa: BLE001 - the admin exists and is limited; record the period below
        logger.exception("subscription start failed after provision reseller pg=%s", pg_username)
        await rollback_quiet(session)
        # The rollback expired them; the retry and the caller still read them.
        await session.refresh(plan)
        await session.refresh(profile)
    try:
        await start_or_refresh_subscription(
            session, pg_username=pg_username, plan=plan, reset_extras=True, apply_pg_limits=False,
        )
        await session.commit()
    except Exception:  # noqa: BLE001 - logged for staff; the admin keeps the limits it was created with
        logger.exception("subscription record failed after provision reseller pg=%s", pg_username)
        await rollback_quiet(session)
        await session.refresh(plan)
        await session.refresh(profile)


async def _new_shop_username(
    session: AsyncSession, *, chosen: str | None, panel: AdminLookup | None
) -> str:
    affixes = await load_shop_username_affixes(session)
    if (chosen or "").strip():
        return await check_chosen_shop_username(session, str(chosen), affixes=affixes, panel=panel)
    return await generate_shop_username(session, affixes=affixes)


async def provision_reseller(
    session: AsyncSession,
    *,
    user: BotUser,
    plan: ResellerPlan | None = None,
    can_approve_receipts: bool | None = None,
    web_permissions: str | None = None,
    bot_permissions: str | None = None,
    create_web_access: bool | None = None,
    share_pg_panel_url: bool | None = None,
    pg_role_id: int | None = None,
    panel_base_url: str = "",
    reuse_existing: bool = False,
    shop_username: str | None = None,
    first_prices: FirstPrices | None = None,
) -> dict:
    """Activate reseller: PG admin + web panel creds + optional bot-token setup link.

    Manual grant paths keep ``reuse_existing=False`` so an already-active shop raises
    instead of silently returning without secrets. Approve retries pass ``True``.
    ``shop_username`` is the admin's chosen login; empty means a generated one.
    ``first_prices`` are its own PAYG prices, chosen by the owner; None follows the package.
    """
    from app.services.pasarguard import get_pg
    from app.services.pg_admin_subscription import (
        assert_new_admin_fits_owner_budget,
        is_current_capacity_plan,
        is_subscription_plan,
        plan_admin_limits,
    )
    from app.services.web_auth import hash_password

    if plan is not None and is_current_capacity_plan(plan):
        raise ValueError(
            "پلن «ظرفیت فعلی» فقط برای اعطای نماینده به ادمین از قبل موجود است — "
            "برای ساخت نمایندهٔ جدید پلن دیگری انتخاب کنید"
        )

    plan_billing = str(getattr(plan, "billing_mode", None) or "fixed").strip().lower()
    if plan_billing not in {"fixed", "payg"}:
        plan_billing = "fixed"
    if plan_billing == "payg":
        from app.services.billing import require_billable_payg_plan

        require_billable_payg_plan(plan)
    perms = normalize_feature_perms(
        web_permissions
        or bot_permissions
        or (plan.web_permissions if plan else None)
        or (plan.bot_permissions if plan else None)
    )
    if can_approve_receipts and "payments" not in parse_perms(perms):
        perms = join_perms(parse_perms(perms) + ["payments"])
    approve = "payments" in parse_perms(perms)

    # Every shop sells through its own PasarGuard admin: delivery, limits, billing and suspension
    # all run as that admin, so a new shop always gets one.
    role_id = pg_role_id if pg_role_id is not None else (plan.pg_role_id if plan else None)

    do_web = True if create_web_access is None else bool(create_web_access)
    if share_pg_panel_url is not None:
        share_pg = bool(share_pg_panel_url)
    elif plan is not None:
        share_pg = bool(getattr(plan, "share_pg_panel_url", False))
    else:
        share_pg = False
    allow_pg_access = plan_allows_pg_panel_access(plan)
    allow_pg_login = plan_allows_pg_login(plan)
    share_pg = may_share_pg_credentials(allow_access=allow_pg_login, share_panel_url=share_pg)

    # One username + password for Pasarguard admin AND bot web panel (when both created).
    from app.services.secret_box import encrypt_secret

    existing = await get_reseller_profile(session, int(user.id))
    already_provisioned = bool(
        existing
        and existing.is_active
        and (existing.pg_admin_username or "").strip()
    )
    if already_provisioned:
        if not reuse_existing:
            raise ValueError(ALREADY_RESELLER)
        # Approve retry / double submit: never create another PG admin for the same shop owner.
        pg_username = (existing.pg_admin_username or "").strip() or None
        if plan is not None and pg_username and is_subscription_plan(plan):
            from app.services.pg_admin_subscription import get_subscription

            # Only finish a missing period; do not refresh/reset an already-running one.
            if await get_subscription(session, pg_username) is None:
                await _start_new_subscription(session, plan, existing, pg_username)
        base = (panel_base_url or "").rstrip("/") or await get_reseller_panel_base_url(session)
        share_pg = share_pg and pg_login_open(existing)
        pg_panel = await get_reseller_pg_panel_base_url(session) if share_pg else ""
        return {
            "profile": existing,
            "pg_username": pg_username,
            "pg_password": None,
            "pg_panel_url": pg_panel,
            "share_pg_panel_url": share_pg,
            "web_username": existing.web_username,
            "web_password": None,
            "panel_username": existing.web_username or pg_username,
            "panel_password": None,
            "unified_credentials": bool(do_web and existing.web_username and pg_username),
            "panel_url": base,
            "permissions": existing.web_permissions or perms,
            "plan_name": (plan.name if plan else None) or None,
            "billing_mode": plan_billing,
            "already_provisioned": True,
        }

    shared_username = await _new_shop_username(session, chosen=shop_username, panel=get_pg())
    shared_password = _rand_password(14)

    pg_username = shared_username
    # Closed login: the panel password is never the web password and never sent.
    pg_password = shared_password if allow_pg_login else _rand_password(PRIVATE_PG_PASSWORD_LENGTH)
    pg_password_enc = encrypt_secret(pg_password)
    if not pg_password_enc:
        raise ValueError("رمز‌گذاری رمز پاسارگارد ناموفق بود — دوباره تلاش کنید")
    payload: dict = {
        "username": pg_username,
        "password": pg_password,
        "note": f"PGClockBot reseller #{user.id}",
    }
    from app.services.platform_identity import deliverable_telegram_id

    tid = deliverable_telegram_id(getattr(user, "telegram_id", None))
    if tid is not None:
        payload["telegram_id"] = tid
    chosen_role = int(role_id) if role_id else await default_role_id(get_pg())
    chosen_role = await plan_role_id(get_pg(), plan, chosen_role)
    role_id, ceiling = await resolve_new_admin_role(get_pg(), chosen_role)
    apply_admin_role(payload, role_id)
    if plan is not None and is_subscription_plan(plan):
        # Refuse before anything exists, and create the admin with the package's limits:
        # a PasarGuard admin without ``data_limit`` is unlimited until something sets one.
        await assert_new_admin_fits_owner_budget(session, plan, pg_username)
        payload.update(plan_admin_limits(plan))
    if ceiling is not None:
        # A limited panel account never creates a shop with more traffic than it has itself.
        data_limit = new_admin_data_limit(ceiling, payload.get("data_limit"))
        if data_limit is not None:
            payload["data_limit"] = data_limit
    try:
        await get_pg().create_admin(payload)
    except Exception as e:
        if role_id is None and is_missing_role_rejection(e):
            # The role list was unreadable, so no role was sent; the panel created nothing.
            raise ValueError(ROLE_LIST_UNREADABLE) from e
        failure = f"ساخت ادمین پاسارگارد ناموفق: {user_safe_error(e)}"
        if is_definite_panel_refusal(e):
            raise ValueError(failure) from e
        # No second create: the first one may have succeeded on the panel.
        raise PanelOutcomeUnknown(failure) from e

    web_username = None
    web_password = None
    web_hash = None
    if do_web:
        web_username = shared_username
        web_password = shared_password
        web_hash = hash_password(web_password)

    try:
        profile = await make_reseller(
            session,
            user,
            can_approve_receipts=approve,
            pg_admin_username=pg_username,
            pg_admin_password_enc=pg_password_enc,
            pg_role_id=role_id,
            web_username=web_username,
            web_password_hash=web_hash,
            web_permissions=perms,
            bot_permissions=perms,
            plan_id=plan.id if plan else None,
            billing_mode=plan_billing,
            issue_setup_token=True,
            first_prices=first_prices,
        )
        profile.share_pg_panel_url = share_pg
        profile.allow_pg_panel_access = allow_pg_access
        profile.pg_login_allowed = allow_pg_login
        profile.panel_login_paused = False
        await session.commit()
    except Exception as e:
        if pg_username:
            # The panel admin exists but no shop records it; a blind retry would make a second one.
            raise PanelOutcomeUnknown(f"ثبت نمایندگی پس از ساخت ادمین «{pg_username}» ناموفق بود") from e
        raise
    await session.refresh(profile)

    if plan is not None and pg_username and is_subscription_plan(plan):
        await _start_new_subscription(session, plan, profile, pg_username)

    base = (panel_base_url or "").rstrip("/")
    if not base:
        base = await get_reseller_panel_base_url(session)
    pg_panel = await get_reseller_pg_panel_base_url(session) if share_pg else ""
    unified = bool(allow_pg_login and do_web and shared_username and shared_password)

    return {
        "profile": profile,
        "pg_username": pg_username,
        "pg_password": pg_password if allow_pg_login and (share_pg or unified) else None,
        "pg_panel_url": pg_panel,
        "share_pg_panel_url": share_pg,
        "pg_panel_access": allow_pg_login,
        "web_username": web_username,
        "web_password": web_password,
        "panel_username": shared_username if unified else (web_username or pg_username),
        "panel_password": shared_password if unified else (web_password or (pg_password if allow_pg_login else None)),
        "unified_credentials": unified,
        "panel_url": base,
        "permissions": perms,
        "plan_name": (plan.name if plan else None) or None,
        "billing_mode": plan_billing,
        "rate_lines": (
            rate_lines(plan, await shop_prices(session, int(user.id)))
            if plan is not None and plan_billing == "payg" else []
        ),
    }


def format_credentials_message(creds: dict) -> str:
    """Short, sectioned delivery of panel credentials (no one-time bot setup link)."""
    import html

    from app.services.formatting import copyable

    plan_name = html.escape(str(creds.get("plan_name") or "").strip())
    billing = str(creds.get("billing_mode") or "").strip().lower()

    lines: list[str] = [
        "✅ <b>نمایندگی فعال شد</b>",
        "",
    ]
    if creds.get("requested_username_unavailable"):
        lines += ["ℹ️ نام کاربری درخواستی شما تا زمان تأیید گرفته شده بود؛ نام زیر برایتان ساخته شد.", ""]
    if plan_name:
        lines.append(f"📦 <b>پلن</b>\n{plan_name}")
        lines.append("")
    if billing == "payg":
        lines.append("💳 <b>نوع</b>\nمصرفی")
        if creds.get("rate_lines"):
            lines += ["", "💱 <b>نرخ شما</b>", *creds["rate_lines"]]
    else:
        lines.append("📦 <b>نوع</b>\nثابت")
    lines.append("")

    panel = (creds.get("panel_url") or "").strip().rstrip("/")
    pg_panel = (creds.get("pg_panel_url") or "").strip().rstrip("/")
    pg_access = bool(creds.get("pg_panel_access", True))
    share_pg = pg_access and (
        bool(creds.get("share_pg_panel_url")) or bool(pg_panel and creds.get("pg_username"))
    )
    unified = pg_access and bool(creds.get("unified_credentials"))
    panel_user = creds.get("panel_username") or creds.get("web_username") or creds.get("pg_username")
    panel_pass = creds.get("panel_password") or creds.get("web_password") or creds.get("pg_password")

    if unified and panel_user and panel_pass:
        lines += [
            "🔐 <b>ورود یکپارچه</b>",
            "<i>همان یوزر و رمز برای وب‌پنل و پاسارگارد</i>",
            "",
        ]
        if panel:
            lines += [f"🌐 <b>آدرس وب‌پنل</b>\n{copyable(panel)}", ""]
        else:
            lines += ["🌐 <b>آدرس وب‌پنل</b>\nهنوز تنظیم نشده — از ادمین بپرسید.", ""]
        if share_pg and pg_panel:
            lines += [f"🛡 <b>آدرس پاسارگارد</b>\n{copyable(pg_panel)}", ""]
        lines += [
            f"👤 <b>نام کاربری</b>\n{copyable(panel_user)}",
            "",
            f"🔑 <b>رمز عبور</b>\n{copyable(panel_pass)}",
            "",
            "💡 رمز را عوض کنید و در جای امن نگه دارید.",
        ]
    else:
        if share_pg or (pg_access and creds.get("pg_username")):
            lines += ["🛡 <b>پنل پاسارگارد</b>", ""]
            if pg_panel:
                lines += [f"آدرس:\n{copyable(pg_panel)}", ""]
            if creds.get("pg_username") and creds.get("pg_password"):
                lines += [
                    f"👤 نام کاربری:\n{copyable(creds['pg_username'])}",
                    "",
                    f"🔑 رمز:\n{copyable(creds['pg_password'])}",
                    "",
                ]
            elif not pg_panel:
                lines += ["ادمین پاسارگارد برای این پلن ساخته نشد.", ""]

        lines += ["🌐 <b>وب‌پنل ربات</b>", ""]
        if panel:
            lines += [f"آدرس:\n{copyable(panel)}", ""]
        else:
            lines += ["آدرس هنوز تنظیم نشده — از ادمین بپرسید.", ""]
        if creds.get("web_username") and creds.get("web_password"):
            lines += [
                f"👤 نام کاربری:\n{copyable(creds['web_username'])}",
                "",
                f"🔑 رمز:\n{copyable(creds['web_password'])}",
                "",
            ]

    lines.append("از داشبورد وب‌پنل می‌توانید ربات اختصاصی فروشگاه را تنظیم کنید.")
    return "\n".join(lines)


def reseller_my_service_list_label(profile) -> str:
    """Inline list label for the reseller capacity row under My Services."""
    uname = (getattr(profile, "pg_admin_username", None) or "").strip()
    if uname:
        return f"🤝 نمایندگی · {uname}"[:64]
    return "🤝 سرویس نمایندگی"


async def format_reseller_my_service_card(session: AsyncSession, profile) -> str:
    """Service info + remaining volume/users for a reseller's PG admin account."""
    # Function-local: the card imports billing, which imports this module.
    from app.services.reseller_service_card import load_reseller_service_card, reseller_service_card_text

    return reseller_service_card_text(await load_reseller_service_card(session, profile))


async def format_reseller_access_card(session: AsyncSession, profile) -> str:
    """Non-secret access info for a reseller on the main bot (no plaintext passwords)."""
    from app.services.representative_desk import shop_share  # its provisioning imports reach this module
    from app.services.subscription_card import share_lines  # same cycle
    from app.services.formatting import copyable, format_message, info_block, kv_line

    panel = (await get_reseller_panel_base_url(session)).rstrip("/")
    lines = [
        "مدیریت فروشگاه فقط از وب‌پنل و ربات اختصاصی خودتان انجام می‌شود.",
        "در ربات اصلی ادمین، پنل عملیاتی نماینده وجود ندارد.",
        "",
    ]
    pg_u = (profile.pg_admin_username or "").strip()
    web_u = (profile.web_username or "").strip()
    signs_in_to_pg = pg_login_open(profile)
    unified = bool(signs_in_to_pg and pg_u and web_u and pg_u.lower() == web_u.lower())
    login_url = f"{panel}/login" if panel else ""
    block = [
        kv_line("🌐", "وب‌پنل", copyable(login_url) if login_url else "—"),
    ]
    if unified:
        block.append(
            kv_line("👤", "یوزر (وب‌پنل + پاسارگارد)", copyable(web_u) if web_u else "—")
        )
    else:
        block.append(kv_line("👤", "نام کاربری وب", copyable(web_u) if web_u else "—"))
        if pg_u and signs_in_to_pg:
            block.append(kv_line("🛡", "کاربر پاسارگارد", copyable(pg_u)))
    if profile.bot_username:
        block.append(kv_line("🤖", "ربات اختصاصی", copyable(f"@{profile.bot_username}")))
    else:
        block.append(
            kv_line("🤖", "ربات اختصاصی", "هنوز ثبت نشده — از وب‌پنل توکن را تنظیم کنید")
        )
    lines.append(info_block(block))
    lines.append("")
    if share := await shop_share(session, int(profile.user_id)):
        lines += [*share_lines(share), ""]
    if unified:
        lines.append(
            "یک یوزر/رمز برای وب‌پنل ربات و پنل پاسارگارد است. "
            "رمز فقط یک‌بار هنگام فعال‌سازی ارسال شده؛ بازنشانی از ادمین یا صفحه امنیت وب‌پنل."
        )
    else:
        lines.append(
            "رمز ورود فقط یک‌بار هنگام فعال‌سازی ارسال شده؛ در صورت فراموشی از ادمین بخواهید بازنشانی کند."
        )
    return format_message("🔐 اطلاعات نمایندگی", "\n".join(lines))


async def complete_reseller_setup(
    session: AsyncSession,
    profile: ResellerProfile,
    *,
    web_username: str | None = None,
    password_hash: str | None = None,
    bot_token: str | None = None,
    bot_username: str | None = None,
    bot_telegram_id: int | None = None,
    bot_only: bool = False,
) -> ResellerProfile:
    """Finalize setup wizard. bot_only=True updates bot token when web creds already exist."""
    if not bot_only:
        from app.services.web_auth import load_web_admin, validate_web_username

        cleaned, uerr = validate_web_username(web_username or "", lowercase=True)
        if uerr:
            raise ValueError(uerr)
        uname = cleaned
        admin_u = (load_web_admin().get("username") or "").strip().lower()
        if uname == admin_u:
            raise ValueError("این نام کاربری برای ادمین اصلی پنل رزرو است")
        clash = await session.execute(
            select(ResellerProfile).where(
                ResellerProfile.web_username == uname,
                ResellerProfile.id != profile.id,
            )
        )
        if clash.scalar_one_or_none():
            raise ValueError("این نام کاربری قبلاً گرفته شده")
        from app.db.models import PgStaffAccess

        clash_staff = await session.execute(
            select(PgStaffAccess).where(PgStaffAccess.web_username == uname)
        )
        if clash_staff.scalar_one_or_none():
            raise ValueError("این نام کاربری قبلاً برای دسترسی وب ادمین پاسارگارد گرفته شده")
        if not password_hash:
            raise ValueError("رمز عبور الزامی است")
        profile.web_username = uname
        profile.web_password_hash = password_hash

    if bot_token:
        token = bot_token.strip()
        from app.config import get_settings

        main_token = (get_settings().bot_token or "").strip()
        if main_token and token == main_token:
            raise ValueError("نمی‌توانید توکن ربات اصلی ادمین را ثبت کنید — ربات اختصاصی بسازید")
        from app.services.secret_box import hash_bot_token, seal_bot_token

        token_hash = hash_bot_token(token)
        clash_bot = await session.execute(
            select(ResellerProfile).where(
                ResellerProfile.bot_token_hash == token_hash,
                ResellerProfile.id != profile.id,
            )
        )
        if clash_bot.scalar_one_or_none():
            raise ValueError("این توکن ربات قبلاً برای نماینده دیگری ثبت شده")
        # Legacy plaintext clash (pre-encryption rows) — still block reuse
        clash_plain = await session.execute(
            select(ResellerProfile).where(
                ResellerProfile.bot_token == token,
                ResellerProfile.id != profile.id,
            )
        )
        if clash_plain.scalar_one_or_none():
            raise ValueError("این توکن ربات قبلاً برای نماینده دیگری ثبت شده")
        sealed = seal_bot_token(token)
        if not sealed:
            raise ValueError("رمزنگاری توکن ربات ناموفق بود — WEB_SECRET را بررسی کنید")
        profile.bot_token = sealed
        profile.bot_token_hash = token_hash
        profile.bot_username = (bot_username or "").lstrip("@") or None
        if bot_telegram_id:
            profile.bot_telegram_id = int(bot_telegram_id)
    elif not bot_only:
        raise ValueError("توکن ربات الزامی است")

    profile.setup_token = None
    profile.setup_token_expires = None
    profile.setup_completed_at = datetime.now(timezone.utc)
    if profile.web_permissions is None:  # An empty list is the owner's «nothing»; finishing the setup keeps it.
        profile.web_permissions = normalize_feature_perms(None)
    profile.bot_permissions = profile.web_permissions
    profile.can_approve_receipts = "payments" in parse_perms(profile.web_permissions)
    await session.commit()
    await session.refresh(profile)
    try:
        await seed_reseller_shop_settings(session, int(profile.user_id))
    except Exception:
        logger.debug("complete_reseller_setup: ignored failure", exc_info=True)
    try:
        from app.services.reseller_bots import clear_reseller_token_cache

        clear_reseller_token_cache()
    except Exception:
        logger.debug("complete_reseller_setup: ignored failure", exc_info=True)
    return profile


async def seed_reseller_shop_settings(session: AsyncSession, reseller_user_id: int) -> None:
    """Seed isolated shop settings from code defaults (never live platform Setting)."""
    from app.db.models import ResellerSetting
    from app.services.users import DEFAULT_SETTINGS

    rid = int(reseller_user_id)
    existing = {
        row[0]
        for row in (
            await session.execute(
                select(ResellerSetting.key).where(ResellerSetting.reseller_user_id == rid)
            )
        ).all()
    }
    # Seed UX-critical keys so shops start independent of platform live values
    seed_keys = (
        "menu_layout",
        "menu_order",
        "shop_title",
        "welcome_text",
        "pay_card_enabled",
        "pay_gateway_enabled",
        "pay_psp_enabled",
        "pay_bbc_enabled",
        "pay_cardpay_enabled",
        "pay_card_auto_enabled",
        "pay_crypto_enabled",
        "pay_wallet_enabled",
        "force_join_enabled",
        "force_join_channel",
        "force_join_msg",
        "btn_force_join",
        "btn_force_join_check",
        "trial_require_contact",
        "purchase_require_contact",
        "trial_require_iran_phone",
        "receipt_accepts",
        "receipt_dup_policy",
        "service_freeze_enabled",
        "service_freeze_max_days",
        "service_freeze_per_period",
        "service_freeze_min_days_left",
        "service_transfer_enabled",
        "service_transfer_link_hours",
        "service_transfer_per_period",
        "service_transfer_new_link",
        "service_transfer_plans",
        "service_link_reset_enabled",
        "service_link_reset_per_period",
        "service_link_reset_plans",
        "service_freeze_plans",
        "deposit_guard_enabled",
        "deposit_similar_enabled",
        "deposit_tracking_required",
        "receipt_risk_enabled",
        "receipt_risk_hold_auto_approve",
        "trust_enforcement_enabled",
        "trust_auto_block_enabled",
        "connection_guides",
        "btn_guides",
        "btn_guide_open_link",
        "btn_style_guides",
        "referral_required",
        "referral_required_text",
        "terms_entry_enabled",
        "terms_entry_text",
        "terms_entry_btn",
        "btn_style_terms_entry",
        "terms_entry_reaccept",
        "terms_buy_user_enabled",
        "terms_buy_user_text",
        "terms_buy_user_btn",
        "btn_style_terms_buy_user",
        "terms_buy_user_reaccept",
        "terms_buy_reseller_enabled",
        "terms_buy_reseller_text",
        "terms_buy_reseller_btn",
        "btn_style_terms_buy_reseller",
        "terms_buy_reseller_reaccept",
        "notify_new_ticket",
        "notify_service_cancellation",
        "show_miniapp",
        "admin_daily_report_enabled",
        "admin_daily_report_hour",
        "admin_daily_report_template",
        "admin_daily_report_metrics",
        "subordinate_report_enabled",
        "subordinate_report_last",
    )
    added = False
    for key in seed_keys:
        if key in existing:
            continue
        if key == "menu_order":
            # Shop-safe order: never seed platform miniapp / reseller_apply
            value = "shop,services,wallet,support,loyalty"
        elif key == "show_miniapp":
            value = "0"
        elif key == "admin_daily_report_enabled":
            # Shops opt in — do not spam by default.
            value = "0"
        elif key == "subordinate_report_enabled":
            # L1 shops opt in for L2 digests.
            value = "0"
        elif key == "subordinate_report_last":
            value = ""
        elif key not in DEFAULT_SETTINGS:
            continue
        else:
            value = str(DEFAULT_SETTINGS[key])
        session.add(
            ResellerSetting(
                reseller_user_id=rid,
                key=key,
                value=value,
            )
        )
        added = True
    if added:
        await session.commit()
        try:
            from app.services.users import clear_settings_cache

            clear_settings_cache(rid)
        except Exception:
            logger.debug("seed_reseller_shop_settings: ignored failure", exc_info=True)


def _synthetic_telegram_id(pg_username: str, *, salt: int = 0) -> int:
    """Stable negative Telegram id for shop owners linked to an existing PG admin.

    Uses CRC32 for backward-compatible ids. Optional *salt* disambiguates rare
    collisions without reshuffling existing mappings (salt=0 preserves legacy).

    Phase D4: these ids are internal — ``is_synthetic_telegram_id`` / notify
    paths must not treat them as real Telegram users.
    """
    import hashlib
    import zlib

    key = (pg_username or "").strip().lower()
    if salt:
        # Disambiguation path only — never used for first mapping of a username
        digest = hashlib.sha256(f"{key}:{salt}".encode("utf-8")).digest()
        h = int.from_bytes(digest[:8], "big")
        return -2_100_000_000_000_000 - (h % 900_000_000_000)
    h = zlib.crc32(key.encode("utf-8")) & 0xFFFFFFFF
    return -2_100_000_000_000_000 - (h % 900_000_000_000)


async def _unique_referral(session: AsyncSession) -> str:
    from app.services.users import _referral_code

    for _ in range(20):
        code = _referral_code()
        exists = (
            await session.execute(select(BotUser).where(BotUser.referral_code == code))
        ).scalar_one_or_none()
        if not exists:
            return code
    return _referral_code() + secrets.token_hex(2).upper()


async def get_or_create_pg_linked_bot_user(
    session: AsyncSession, pg_username: str
) -> BotUser:
    """BotUser that owns the shop profile for an existing PasarGuard admin."""
    from app.services.pg_staff_access import reseller_by_pg_username

    existing = await reseller_by_pg_username(session, pg_username)
    if existing:
        user = await session.get(BotUser, existing.user_id)
        if user:
            return user
    # After a revoke the owner row survives, but once bound to a real Telegram account it no longer
    # has the internal id below; reuse it so the admin keeps the same shop and Telegram account.
    linked_owner = await linked_owner_for_pg_admin(session, pg_username)
    if linked_owner is not None:
        return linked_owner

    tg_id = _synthetic_telegram_id(pg_username)
    user = (
        await session.execute(select(BotUser).where(BotUser.telegram_id == tg_id))
    ).scalar_one_or_none()
    if user:
        # Collision guard: another PG admin may already own this synthetic id
        linked = (
            await session.execute(
                select(ResellerProfile).where(ResellerProfile.user_id == user.id)
            )
        ).scalar_one_or_none()
        other = (linked.pg_admin_username or "").strip().lower() if linked else ""
        mine = (pg_username or "").strip().lower()
        if not other or other == mine:
            return user
        # Rare CRC32 collision — find an unused salted id
        for salt in range(1, 32):
            cand = _synthetic_telegram_id(pg_username, salt=salt)
            clash = (
                await session.execute(select(BotUser).where(BotUser.telegram_id == cand))
            ).scalar_one_or_none()
            if clash is None:
                tg_id = cand
                user = None
                break
        else:
            raise RuntimeError("امکان تخصیص شناسه پایدار برای ادمین پاسارگارد نیست")
        if user:
            return user

    user = BotUser(
        telegram_id=tg_id,
        username=None,
        full_name=f"PG admin {pg_username}",
        role=Role.RESELLER.value,
        referral_code=await _unique_referral(session),
    )
    session.add(user)
    await session.flush()
    return user


async def provision_existing_pg_admin(
    session: AsyncSession,
    *,
    pg_username: str,
    web_username: str,
    password: str,
    plan_id: int,
    note: str = "",
    web_permissions: str | None = None,
    share_pg_panel_url: bool | None = None,
    confirm_mode_change: bool = False,
) -> tuple[ResellerProfile | None, str | None, str | None]:
    """Grant web + shop access to an existing PG admin using a reseller plan.

    Creates/updates a ResellerProfile linked to ``pg_username`` (no new PG admin).
    Refuses when a PgStaffAccess row exists (Phase D2 — no automatic conversion).
    Optional ``web_permissions`` overrides the plan defaults (same keys as create-reseller).
    Returns ``(profile, setup_hint, error)``.
    """
    from app.services.pg_staff_access import (
        access_by_pg_username,
        conflict_message_for_reseller_link,
    )
    from app.services.pg_staff_access import resolve_pg_role_id_for_admin
    from app.services.web_auth import (
        hash_password,
        load_web_admin,
        validate_password_strength,
        validate_web_username,
    )

    from app.services.db_safe import rollback_quiet
    from app.services.pg_admin_subscription import (
        PgCapacityUnreadable,
        is_current_capacity_plan,
        is_subscription_plan,
        read_live_pg_admin_capacity,
        start_or_refresh_subscription,
    )

    pg_u = (pg_username or "").strip().lower()
    if not pg_u:
        return None, None, "نام ادمین پاسارگارد الزامی است"

    plan = await session.get(ResellerPlan, int(plan_id))
    if not plan or not plan.is_active:
        return None, None, "پلن نمایندگی معتبر نیست — ابتدا یک پلن فعال بسازید"
    if reseller_plan_mode_of(plan) == "payg":
        from app.services.billing import PaygRateError, require_billable_payg_plan

        try:
            require_billable_payg_plan(plan)
        except PaygRateError as exc:
            return None, None, str(exc)
    if is_current_capacity_plan(plan):
        # Nothing is created unless the admin's existing limits can be read, so a grant can
        # never record «unlimited» by mistake.
        try:
            await read_live_pg_admin_capacity(pg_u)
        except PgCapacityUnreadable as exc:
            return None, None, str(exc)

    cleaned, uerr = validate_web_username(web_username, lowercase=True)
    if uerr:
        return None, None, uerr

    owner_u = (load_web_admin().get("username") or "").strip().lower()
    if cleaned == owner_u:
        return None, None, "این نام کاربری برای ادمین اصلی پنل رزرو است"

    # Phase D2: never silently convert pg_staff → reseller
    staff_row = await access_by_pg_username(session, pg_u)
    if staff_row is not None:
        return (
            None,
            None,
            "این ادمین دسترسی ادمین فرعی دارد — ابتدا آن را حذف کنید؛ "
            "تبدیل خودکار به نماینده مجاز نیست. "
            "علت: هر ادمین فقط یکی از مسیرهای ادمین فرعی یا نماینده را می‌تواند داشته باشد. "
            "راه حل: از «ادمین‌ها» دسترسی ادمین فرعی را لغو کنید، سپس اعطای نماینده را انجام دهید.",
        )

    # Allow updating the reseller already linked to THIS pg admin; block other links.
    linked = (
        await session.execute(
            select(ResellerProfile).where(
                ResellerProfile.pg_admin_username.is_not(None),
            )
        )
    ).scalars().all()
    current: ResellerProfile | None = None
    for row in linked:
        if (row.pg_admin_username or "").strip().lower() == pg_u:
            current = row
            break
    if current is None:
        conflict = await conflict_message_for_reseller_link(session, pg_u)
        if conflict:
            return None, None, conflict

    from app.services.billing_mode import (
        BillingModeChangeError,
        assert_mode_change_confirmed,
        normalize_mode,
        settle_usage_before_leaving,
        starting_watermark,
    )
    from app.services.prepaid_carry import remember_prepaid_volume  # billing imports this module

    plan_mode = reseller_plan_mode_of(plan)
    watermark_bytes: int | None = None
    try:
        current_mode = normalize_mode(getattr(current, "billing_mode", None))
        if current is not None and current.is_active:
            assert_mode_change_confirmed(current_mode, plan_mode, confirmed=confirm_mode_change)
        if plan_mode == "payg" and (current is None or current_mode != "payg"):
            watermark_bytes = await starting_watermark(pg_u)
        if plan_mode != "payg" and current is not None:
            await settle_usage_before_leaving(session, current)
            await remember_prepaid_volume(session, current)
    except BillingModeChangeError as exc:
        return None, None, str(exc)

    # Unified login: web username must match the Pasarguard admin username.
    if cleaned != pg_u:
        return (
            None,
            None,
            "برای ورود یکپارچه، نام کاربری وب باید دقیقاً همان نام ادمین پاسارگارد باشد",
        )

    # Password: empty on edit keeps previous hash only when enc already present.
    pwd = (password or "").strip()
    if pwd:
        ok, err = validate_password_strength(pwd, username=cleaned)
        if not ok:
            return None, None, err
        web_hash = hash_password(pwd)
    else:
        web_hash = current.web_password_hash if current else None
        if not web_hash:
            return None, None, "رمز عبور الزامی است"
        from app.services.secret_box import decrypt_secret

        if current and not (
            decrypt_secret(current.pg_admin_password_enc)
            or decrypt_secret(getattr(current, "pg_api_key_enc", None))
        ):
            return (
                None,
                None,
                "رمز عبور الزامی است — اعتبارنامه پاسارگارد ذخیره نشده",
            )

    # Username uniqueness (exclude current profile)
    from app.db.models import PgStaffAccess

    taken_res = (
        await session.execute(
            select(ResellerProfile).where(ResellerProfile.web_username == cleaned)
        )
    ).scalar_one_or_none()
    if taken_res and (current is None or int(taken_res.id) != int(current.id)):
        return None, None, "این نام کاربری قبلاً برای یک نماینده گرفته شده"
    taken_staff = (
        await session.execute(
            select(PgStaffAccess).where(PgStaffAccess.web_username == cleaned)
        )
    ).scalar_one_or_none()
    if taken_staff:
        return None, None, "این نام کاربری قبلاً برای دسترسی وب ادمین پاسارگارد گرفته شده"

    role_id = await resolve_pg_role_id_for_admin(pg_u)
    perms = normalize_feature_perms(
        web_permissions or plan.web_permissions or plan.bot_permissions
    )
    # Ensure core shop surfaces are always available for secondary admins
    base = parse_perms(perms)
    for must in ("dashboard", "shop_settings"):
        if must not in base:
            base.append(must)
    perms = join_perms(base)

    user = await get_or_create_pg_linked_bot_user(session, pg_u)
    profile = await make_reseller(
        session,
        user,
        can_approve_receipts="payments" in parse_perms(perms),
        pg_admin_username=pg_u,
        pg_role_id=role_id,
        web_username=cleaned,
        web_password_hash=web_hash,
        web_permissions=perms,
        bot_permissions=perms,
        plan_id=int(plan.id),
        billing_mode=plan_mode,
        issue_setup_token=True,
        confirm_mode_change=confirm_mode_change,
        watermark_bytes=watermark_bytes,
    )
    if note:
        # Store operator note on profile via unused field if present; else ignore
        pass
    profile.is_active = True
    allow_pg_access = plan_allows_pg_panel_access(plan)
    if share_pg_panel_url is not None:
        share_pg = bool(share_pg_panel_url)
    elif getattr(plan, "share_pg_panel_url", None) is not None:
        share_pg = bool(plan.share_pg_panel_url)
    else:
        share_pg = bool(getattr(profile, "share_pg_panel_url", False))
    # This admin already works in PasarGuard: a package that is closed to newcomers does not lock it out.
    profile.share_pg_panel_url = may_share_pg_credentials(
        allow_access=allow_pg_access and pg_login_open(profile), share_panel_url=share_pg
    )
    # Keep Pasarguard password in sync when operator sets a new shared password;
    # with access closed the panel password is replaced below instead.
    if pwd and allow_pg_access and pg_login_open(profile):
        from app.services.pasarguard import get_pg, reset_pg
        from app.services.secret_box import encrypt_secret

        enc = encrypt_secret(pwd)
        if not enc:
            return None, None, "رمز‌گذاری رمز پاسارگارد ناموفق بود — دوباره تلاش کنید"
        profile.pg_admin_password_enc = enc
        try:
            await get_pg().modify_admin(pg_u, {"password": pwd})
            reset_pg()
        except Exception as e:
            return None, None, f"به‌روزرسانی رمز پاسارگارد ناموفق: {user_safe_error(e)}"
    await session.commit()
    await session.refresh(profile)

    if is_subscription_plan(plan):
        try:
            await start_or_refresh_subscription(
                session,
                pg_username=pg_u,
                plan=plan,
                reset_extras=current is None,
                apply_pg_limits=True,
            )
            await session.commit()
        except ValueError as exc:
            await rollback_quiet(session)
            return profile, None, f"نمایندگی فعال شد ولی اشتراک پلن ثبت نشد: {user_safe_error(exc)}"
        except Exception:  # noqa: BLE001 - the panel/DB detail stays in the log, the admin sees a safe text
            logger.exception("subscription start failed after provision_existing pg=%s", pg_u)
            await rollback_quiet(session)
            return profile, None, "نمایندگی فعال شد ولی اشتراک پلن ثبت نشد؛ اتصال پنل را بررسی و دوباره تلاش کنید"

    if not allow_pg_access:
        change = await set_pg_panel_access(session, profile, False)
        warning = await close_access_warning(session, profile, change)
        if warning:
            return profile, None, warning

    setup_hint = None
    if not (profile.bot_token or "").strip():
        setup_hint = "shop-settings?tab=bot"
    return profile, setup_hint, None


async def convert_staff_to_reseller(
    session: AsyncSession,
    *,
    pg_username: str,
    plan_id: int,
    password: str = "",
    note: str = "",
) -> tuple[ResellerProfile | None, str | None, str | None]:
    """Owner-approved explicit migration: pg_staff → reseller (one web path).

    Removes the staff row first, then provisions reseller with the same PG admin.
    Does not create a second grant; keeps fail-closed credential/quota isolation.
    """
    from app.services.pg_staff_access import access_by_pg_username, revoke_web_access
    from app.services.secret_box import decrypt_secret

    pg_u = (pg_username or "").strip().lower()
    if not pg_u:
        return None, None, "نام ادمین پاسارگارد الزامی است"

    staff = await access_by_pg_username(session, pg_u)
    if staff is None:
        return None, None, "دسترسی ادمین فرعی برای این ادمین وجود ندارد"

    # Preserve API key ciphertext across revoke → provision (password still required
    # for web login; API key alone cannot seed a reseller web password).
    staff_api_key_enc = getattr(staff, "pg_api_key_enc", None)

    pwd = (password or "").strip()
    if not pwd:
        pwd = (decrypt_secret(staff.pg_admin_password_enc) or "").strip()
    if not pwd:
        return (
            None,
            None,
            "رمز عبور الزامی است. "
            "علت: رمز پاسارگارد برای ادمین فرعی ذخیره نشده "
            "(کلید API به‌تنهایی برای ورود وب کافی نیست). "
            "راه حل: رمز مشترک را در فرم وارد کنید.",
        )

    web_u = (staff.web_username or pg_u).strip().lower() or pg_u
    # Drop staff row without committing so a failed provision can roll back.
    await revoke_web_access(session, pg_u, commit=False)

    profile, hint, err = await provision_existing_pg_admin(
        session,
        pg_username=pg_u,
        web_username=web_u,
        password=pwd,
        plan_id=plan_id,
        note=note or "converted from pg_staff",
    )
    if err and profile is None:
        # Staff delete was flushed but not committed; restore prior state.
        await session.rollback()
        return None, None, f"تبدیل به نماینده ناموفق بود: {err}"
    if profile is not None and (staff_api_key_enc or "").strip():
        profile.pg_api_key_enc = staff_api_key_enc
        try:
            from app.services.pasarguard import invalidate_pg_reseller_cache

            invalidate_pg_reseller_cache(int(profile.user_id))
        except Exception:
            logger.debug("convert_staff_to_reseller: ignored failure", exc_info=True)
        await session.commit()
    return profile, hint, err


def bot_needs_setup(profile: ResellerProfile | None) -> bool:
    """True when reseller/shop owner has web access but no dedicated Telegram bot yet."""
    if not profile or not profile.is_active:
        return False
    return not bool((profile.bot_token or "").strip())


APP_IN_PROGRESS = "این درخواست در حال آماده‌سازی است — چند لحظه دیگر دوباره تلاش کنید"
APP_ALREADY_DONE = "این درخواست قبلاً تأیید شده است"
APP_NOT_APPROVABLE = "این درخواست قابل تأیید نیست"


async def _claim_application_for_approve(
    session: AsyncSession,
    app_id: int,
    *,
    reviewer_tg: int | None,
) -> ResellerApplication:
    """Atomically move an open application into ``provisioning`` before any panel call.

    A second concurrent approve sees a fresh ``provisioning`` lease and gets
    ``APP_IN_PROGRESS``. A stuck ``provisioning`` row with no shop profile may be
    reclaimed only after ``PROVISION_LEASE`` (lease + expiry).
    """
    now = datetime.now(timezone.utc)
    claimed = await session.execute(
        update(ResellerApplication)
        .where(
            ResellerApplication.id == int(app_id),
            ResellerApplication.status.in_(
                (
                    ResellerApplicationStatus.AWAITING_APPROVAL.value,
                    ResellerApplicationStatus.PENDING_PAYMENT.value,
                )
            ),
        )
        .values(
            status=ResellerApplicationStatus.PROVISIONING.value,
            reviewed_by=reviewer_tg,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount == 1:
        await session.commit()
        app = await session.get(ResellerApplication, int(app_id))
        if app is None:
            raise ValueError(APP_NOT_APPROVABLE)
        return app

    app = await session.get(ResellerApplication, int(app_id))
    if app is None:
        raise ValueError(APP_NOT_APPROVABLE)
    if app.status == ResellerApplicationStatus.APPROVED.value:
        raise ValueError(APP_ALREADY_DONE)
    if app.status == ResellerApplicationStatus.PROVISIONING.value:
        profile = await get_reseller_profile(session, int(app.user_id))
        if profile is not None and (profile.pg_admin_username or "").strip():
            raise ValueError(APP_ALREADY_DONE)
        lease_before = now - PROVISION_LEASE
        reclaimed = await session.execute(
            update(ResellerApplication)
            .where(
                ResellerApplication.id == int(app_id),
                ResellerApplication.status == ResellerApplicationStatus.PROVISIONING.value,
                or_(
                    ResellerApplication.updated_at.is_(None),
                    ResellerApplication.updated_at <= lease_before,
                ),
            )
            .values(reviewed_by=reviewer_tg, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if reclaimed.rowcount != 1:
            raise ValueError(APP_IN_PROGRESS)
        await session.commit()
        await session.refresh(app)
        return app
    raise ValueError(APP_NOT_APPROVABLE)


async def _reopen_application_claim(session: AsyncSession, app_id: int) -> None:
    """Return a claimed application to review after a provisioning attempt that created nothing."""
    await rollback_quiet(session)
    await session.execute(
        update(ResellerApplication)
        .where(
            ResellerApplication.id == int(app_id),
            ResellerApplication.status == ResellerApplicationStatus.PROVISIONING.value,
        )
        .values(
            status=ResellerApplicationStatus.AWAITING_APPROVAL.value,
            updated_at=datetime.now(timezone.utc),
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _creds_from_existing_profile(
    session: AsyncSession,
    *,
    user: BotUser,
    plan: ResellerPlan,
    panel_base_url: str,
) -> dict:
    """Build an approve response when the shop was already provisioned (no plaintext secrets)."""
    return await provision_reseller(
        session, user=user, plan=plan, panel_base_url=panel_base_url, reuse_existing=True,
    )


async def _provision_for_application(
    session: AsyncSession,
    *,
    user: BotUser,
    plan: ResellerPlan,
    panel_base_url: str,
    requested_username: str | None,
    first_prices: FirstPrices | None,
) -> dict:
    """Use the applicant's name while it is free; once taken, a generated name, said in the message."""
    if requested_username:
        try:
            return await provision_reseller(
                session, user=user, plan=plan, panel_base_url=panel_base_url,
                reuse_existing=True, shop_username=requested_username, first_prices=first_prices,
            )
        except UsernameTakenError:
            logger.warning("requested shop username no longer free user_id=%s", user.id)
    creds = await provision_reseller(
        session, user=user, plan=plan, panel_base_url=panel_base_url, reuse_existing=True,
        first_prices=first_prices,
    )
    creds["requested_username_unavailable"] = bool(requested_username)
    return creds


async def approve_application(
    session: AsyncSession,
    app: ResellerApplication,
    *,
    reviewer_tg: int | None,
    panel_base_url: str = "",
    admin_note: str | None = None,
    first_prices: FirstPrices | None = None,
) -> dict:
    """Approve a reseller application once: claim → provision → mark approved.

    ``first_prices`` are the applicant's own PAYG prices, chosen by the owner while approving.
    """
    user = await session.get(BotUser, app.user_id)
    plan = await session.get(ResellerPlan, app.plan_id) if app.plan_id and app.shop_id is None else None
    if not user or not plan:
        raise ValueError("کاربر یا پلن یافت نشد")
    if (
        app.status == ResellerApplicationStatus.PENDING_PAYMENT.value
        and int(plan.price or 0) > 0
    ):
        raise ValueError("هنوز پرداخت این درخواست تکمیل نشده")

    app_id = int(app.id)
    try:
        await _claim_application_for_approve(session, app_id, reviewer_tg=reviewer_tg)
    except ValueError as exc:
        if str(exc) != APP_ALREADY_DONE:
            raise
        fresh = await session.get(ResellerApplication, app_id)
        if fresh is not None and fresh.status != ResellerApplicationStatus.APPROVED.value:
            fresh.status = ResellerApplicationStatus.APPROVED.value
            fresh.reviewed_by = reviewer_tg
            if admin_note:
                fresh.admin_note = admin_note
            await session.commit()
        return await _creds_from_existing_profile(
            session, user=user, plan=plan, panel_base_url=panel_base_url,
        )

    try:
        creds = await _provision_for_application(
            session, user=user, plan=plan, panel_base_url=panel_base_url,
            requested_username=app.requested_username, first_prices=first_prices,
        )
    except PanelOutcomeUnknown:
        # The panel admin may exist: keep ``provisioning`` so only a retry after
        # PROVISION_LEASE (and only without a shop profile) can provision again.
        logger.exception("approve_application provision outcome unknown app_id=%s", app_id)
        raise
    except Exception:
        # Nothing was created on the panel, so the admin may approve again right away.
        logger.warning("approve_application provision refused app_id=%s", app_id, exc_info=True)
        await _reopen_application_claim(session, app_id)
        raise

    fresh = await session.get(ResellerApplication, app_id)
    if fresh is None:
        raise ValueError(APP_NOT_APPROVABLE)
    fresh.status = ResellerApplicationStatus.APPROVED.value
    fresh.reviewed_by = reviewer_tg
    if admin_note:
        fresh.admin_note = admin_note
    await session.commit()
    return creds


async def reject_application(
    session: AsyncSession,
    app: ResellerApplication,
    *,
    reviewer_tg: int | None,
    admin_note: str | None = None,
) -> int:
    """Close an application and return what was paid for it to the applicant's wallet; the amount returned."""
    # Local import: stuck_order_resolution reaches orders, which imports this module.
    from app.services.stuck_order_resolution import refund_closed_application

    claim_values: dict[str, object] = {
        "status": ResellerApplicationStatus.REJECTED.value,
        "reviewed_by": reviewer_tg,
    }
    if admin_note:
        claim_values["admin_note"] = admin_note
    with session.no_autoflush:
        claim = await session.execute(
            update(ResellerApplication)
            .where(
                ResellerApplication.id == int(app.id),
                ResellerApplication.status.in_(tuple(_DECIDABLE_APPLICATION_STATUSES)),
            )
            .values(**claim_values)
            .execution_options(synchronize_session=False)
        )
    if claim.rowcount != 1:
        raise ValueError("وضعیت درخواست قابل تغییر نیست")
    # Close unpaid checkout so it cannot be paid after reject.
    if (
        app.status == ResellerApplicationStatus.PENDING_PAYMENT.value
        and app.order_id
    ):
        order = await session.get(Order, int(app.order_id))
        if order and (order.status or "") not in _DEAD_ORDER_STATUSES:
            await session.execute(
                update(Order)
                .where(
                    Order.id == int(order.id),
                    Order.status.in_(
                        (
                            OrderStatus.PENDING.value,
                            OrderStatus.AWAITING_RECEIPT.value,
                            OrderStatus.AWAITING_APPROVAL.value,
                        )
                    ),
                )
                .values(status=OrderStatus.CANCELLED.value)
                .execution_options(synchronize_session=False)
            )
    app.status = ResellerApplicationStatus.REJECTED.value
    app.reviewed_by = reviewer_tg
    if admin_note:
        app.admin_note = admin_note
    refunded = await refund_closed_application(session, app, reason="application rejected")
    await session.commit()
    return refunded


PANEL_ADMIN_DELETE_REFUSED_MSG = (
    "حساب پاسارگاردی که پنل با آن وصل است اجازهٔ حذف ادمین ندارد؛ نمایندگی حذف نشد."
)
PANEL_ADMIN_DELETE_FAILED_MSG = (
    "حذف ادمین نماینده در پاسارگارد انجام نشد؛ نمایندگی حذف نشد. چند لحظهٔ دیگر دوباره تلاش کنید."
)


PANEL_ADMIN_DELETE_PARTIAL_MSG = (
    "ادمین پاسارگارد این نمایندگی حذف شد، ولی حذف ادمین یکی از زیرمجموعه‌ها انجام نشد؛ "
    "نمایندگی در پنل باقی ماند. تا دوباره تلاش نکنید ربات این فروشگاه به پاسارگارد وصل نمی‌شود. "
    "همین حالا دوباره تلاش کنید."
)


class PanelAdminNotRemoved(ShopNotClosed):
    """PasarGuard did not remove a shop's panel admin, so the shop was left as it was."""


@dataclass(slots=True)
class _RevokeRun:
    """One ``revoke_reseller`` call: shops already visited and PasarGuard admins already removed."""

    delete_pg_admin: bool
    seen: set[int]
    removed_pg_admins: list[str]
    capability_checked: bool = False


async def assert_platform_may_delete_pg_admins() -> None:
    """The connected PasarGuard account must be owner or hold ``admins.delete``."""
    caps = await resolve_platform_pg_capabilities()
    if not caps.get("ok"):
        raise PanelAdminNotRemoved(PANEL_ADMIN_DELETE_FAILED_MSG)
    if not staff_may_delete_pg_admin(staff_from_platform_caps(caps)):
        raise PanelAdminNotRemoved(PANEL_ADMIN_DELETE_REFUSED_MSG)


async def _remove_shop_pg_admin(run: _RevokeRun, pg_username: str) -> bool:
    """Delete the shop's PasarGuard admin; ``False`` when PasarGuard no longer has it.

    PasarGuard is only consulted for a shop that has an admin there: the capability check
    runs once, right before the first delete. A refusal or an unknown outcome raises, so
    the caller changes nothing here; a retry is safe because an admin that is already gone
    answers 404.
    """
    if not run.capability_checked:
        await assert_platform_may_delete_pg_admins()
        run.capability_checked = True
    try:
        await pasarguard.get_pg().delete_admin(pg_username)
    except PasarGuardError as exc:
        if exc.status_code == 404:
            return False
        raise PanelAdminNotRemoved(_not_removed_message(run, refused=exc.status_code == 403)) from exc
    except Exception as exc:  # transport error or timeout: the outcome is unknown
        logger.warning("revoke_reseller: PasarGuard admin delete failed", exc_info=True)
        raise PanelAdminNotRemoved(_not_removed_message(run, refused=False)) from exc
    run.removed_pg_admins.append(pg_username)
    return True


def _not_removed_message(run: _RevokeRun, *, refused: bool) -> str:
    """Say so when an admin of this tree is already gone from PasarGuard: the shop needs a retry."""
    if run.removed_pg_admins:
        return PANEL_ADMIN_DELETE_PARTIAL_MSG
    return PANEL_ADMIN_DELETE_REFUSED_MSG if refused else PANEL_ADMIN_DELETE_FAILED_MSG


async def revoke_reseller(
    session: AsyncSession,
    user_id: int,
    *,
    delete_pg_admin: bool = True,
    commit: bool = True,
    reason: str | None = None,
) -> dict:
    """Remove reseller profile, unlink customers, demote role to user.

    Does not delete the BotUser row. Optional PasarGuard admin cleanup.

    With ``delete_pg_admin`` the customers, their services, open work and wallets of the shop and
    of its sub-shops go to the main shop first (``shop_closing``; a sub-shop removed alone gives them to its
    parent), and then the PasarGuard admins are removed. ``ShopNotClosed`` means the representative stays: something still waits for staff,
    or PasarGuard refused or could not answer. A shop without a PasarGuard admin never touches
    PasarGuard.
    """
    # Deferred: closing a shop bills and counts, and those modules import this one.
    from app.services.shop_closing import handed_over, put_back_abandoned

    run = _RevokeRun(delete_pg_admin=delete_pg_admin, seen=set(), removed_pg_admins=[])
    profile = await get_reseller_profile(session, user_id) if delete_pg_admin else None
    try:
        if profile is None:
            return await _revoke_reseller_tree(session, user_id, run=run, commit=commit, reason=reason)
        async with handed_over(
            session, profile, pasarguard.get_pg(), may_remove_admins=assert_platform_may_delete_pg_admins
        ) as moved:
            info = await _revoke_reseller_tree(session, user_id, run=run, commit=commit, reason=reason)
        if commit:
            await session.commit()
            if moved.receiver is not None:
                await put_back_abandoned(session, pasarguard.get_pg())
        return {**info, **moved.as_info()}
    except ShopNotClosed:
        await rollback_quiet(session)
        raise


async def _drop_removed_admin_subscription(session: AsyncSession, run: _RevokeRun, pg_username: str | None) -> None:
    """The panel admin is gone (removed now or already 404), so its clock and capacity go too."""
    if not (run.delete_pg_admin and pg_username):
        return
    await session.flush()
    await delete_unheld_subscription(session, pg_username)


# A removed shop's application still waiting for review or stuck in provisioning would answer
# every new apply with «یک درخواست باز دارید». ``pending_payment`` stays: its order may still be
# paid, and the order cancel / stale-order flows close it together with the order.
_CLOSED_ON_REVOKE_STATUSES = (
    ResellerApplicationStatus.AWAITING_APPROVAL.value,
    ResellerApplicationStatus.PROVISIONING.value,
)
REVOKED_APPLICATION_NOTE = "بسته شد: نمایندگی حذف شد"


async def _close_applications_of_revoked_shop(session: AsyncSession, user_id: int) -> None:
    """Cancel the user's applications that only waited on staff, in the revoke transaction."""
    await session.execute(
        update(ResellerApplication)
        .where(
            ResellerApplication.user_id == int(user_id),
            # One made to a shop may be paid: it is refunded or carried out there, never closed without a word.
            ResellerApplication.shop_id.is_(None),
            ResellerApplication.status.in_(_CLOSED_ON_REVOKE_STATUSES),
        )
        .values(
            status=ResellerApplicationStatus.CANCELLED.value,
            admin_note=func.coalesce(func.nullif(ResellerApplication.admin_note, ""), REVOKED_APPLICATION_NOTE),
        )
        .execution_options(synchronize_session="fetch")
    )


async def _demote_to_platform_customer(session: AsyncSession, user: BotUser) -> None:
    """The former reseller becomes a plain user whose account the platform holds; the caller commits."""
    if user.role == Role.RESELLER.value:
        user.role = Role.USER.value
    first_shop = await hand_account_to_platform(session, user)
    if first_shop is not None:
        logger.info("revoke_reseller: account %s handed to the platform (was attributed to shop %s)", user.id, first_shop)


async def _revoke_reseller_tree(
    session: AsyncSession,
    user_id: int,
    *,
    run: _RevokeRun,
    commit: bool,
    reason: str | None,
) -> dict:
    """Revoke one shop and, recursively, the shops under it.

    Before deleting ``ResellerProfile``, purges the linked OrgPrincipal tree
    (children, web identities, provisions, owner_principal_id refs) so the
    ``org_principals.reseller_profile_id`` FK cannot block the delete.
    Descendant shop profiles are revoked recursively (no remount as L1).
    """
    user = await session.get(BotUser, user_id)
    if not user:
        raise ValueError("کاربر یافت نشد")
    profile = await get_reseller_profile(session, user_id)
    if not profile:
        raise ValueError("این کاربر نماینده نیست")

    profile_id = int(profile.id)
    if profile_id in run.seen:
        return {
            "user_id": user_id,
            "telegram_id": user.telegram_id,
            "pg_admin_username": (profile.pg_admin_username or "").strip() or None,
            "pg_admin_deleted": False,
            "reason": (reason or "").strip() or None,
        }
    run.seen.add(profile_id)

    pg_username = (profile.pg_admin_username or "").strip() or None
    pg_deleted = False
    if run.delete_pg_admin and pg_username:
        pg_deleted = await _remove_shop_pg_admin(run, pg_username)

    # OrgPrincipal.reseller_profile_id FK — purge tree before profile delete.
    from app.services.org_principals import purge_principal_for_reseller_profile

    purge_info = await purge_principal_for_reseller_profile(session, profile_id)

    # Cascade: child shops under this principal must not remount as L1.
    for child_profile_id in purge_info.detached_reseller_profile_ids:
        if int(child_profile_id) == profile_id or int(child_profile_id) in run.seen:
            continue
        child_profile = await session.get(ResellerProfile, int(child_profile_id))
        if child_profile is None:
            continue
        child_uid = int(getattr(child_profile, "user_id", 0) or 0)
        if child_uid <= 0 or child_uid == int(user_id):
            continue
        try:
            await _revoke_reseller_tree(session, child_uid, run=run, commit=False, reason=reason)
        except PanelAdminNotRemoved:
            raise
        except ValueError:
            # Profile may already be gone / not a reseller — continue.
            logger.debug("revoke_reseller: sub-shop %s already gone", child_uid, exc_info=True)

    await session.execute(
        update(BotUser).where(BotUser.reseller_id == user_id).values(reseller_id=None)
    )
    await move_members_to_platform(session, user_id)
    await move_deposits_to_platform(session, int(user_id))
    await session.execute(
        update(Order).where(Order.reseller_id == user_id).values(reseller_id=None)
    )
    # The services the shop sold follow its customers and orders to the platform.
    await session.execute(update(UserService).where(UserService.shop_id == user_id).values(shop_id=None))
    from app.db.models import Ticket

    await session.execute(
        update(Ticket).where(Ticket.reseller_id == user_id).values(reseller_id=None)
    )

    await _close_applications_of_revoked_shop(session, user_id)

    await session.delete(profile)
    await _drop_removed_admin_subscription(session, run, pg_username)
    await _demote_to_platform_customer(session, user)

    if commit:
        await session.commit()
        await session.refresh(user)

    try:
        from app.services.reseller_bots import get_reseller_bot_manager

        mgr = get_reseller_bot_manager()
        if mgr:
            await mgr.stop_reseller(profile_id)
    except Exception:
        logger.debug("revoke_reseller: ignored failure", exc_info=True)

    return {
        "user_id": user_id,
        "telegram_id": user.telegram_id,
        "pg_admin_username": pg_username,
        "pg_admin_deleted": pg_deleted,
        "reason": (reason or "").strip() or None,
    }


def format_revoke_message(reason: str) -> str:
    """Notify former reseller that their agency access was removed."""
    from app.services.notifications import format_account_edit_subject

    return format_account_edit_subject(event="reseller_revoke", reason=reason)


@keeps_sent
async def notify_reseller_revoked(
    telegram_id: int,
    reason: str,
    *,
    session: AsyncSession | None = None,
    user: BotUser | None = None,
    actor: str | None = None,
) -> bool:
    """Best-effort Telegram notice after revoke. Returns True if subject was notified.

    Never raises — callers (web delete / demote) must not turn notify failures into HTTP 500.
    """
    from app.services.notifications import (
        format_account_edit_subject,
        notify_account_edit,
    )

    try:
        if session is not None and user is not None:
            result = await notify_account_edit(
                session,
                user=user,
                event="reseller_revoke",
                reason=reason,
                new_role=Role.USER.value,
                old_role=Role.RESELLER.value,
                actor=actor,
                notify_subject=True,
            )
            return bool(result.get("subject"))

        # Legacy path (telegram_id only) — subject message, no admin mirror
        tid = int(telegram_id or 0)
        if tid <= 0:
            return False
        from app.bot import create_bot

        bot = create_bot()
        try:
            await bot.send_message(
                tid,
                format_account_edit_subject(event="reseller_revoke", reason=reason),
                parse_mode="HTML",
            )
            return True
        finally:
            await bot.session.close()
    except Exception:
        logger.exception(
            "notify_reseller_revoked failed telegram_id=%s", telegram_id
        )
        return False


async def count_waiting_applications(session: AsyncSession) -> int:
    """Requests to become a reseller that wait for a yes or a no."""
    waiting = ResellerApplication.status == ResellerApplicationStatus.AWAITING_APPROVAL.value
    to_platform = ResellerApplication.shop_id.is_(None)
    return int(await session.scalar(select(func.count(ResellerApplication.id)).where(waiting, to_platform)) or 0)
