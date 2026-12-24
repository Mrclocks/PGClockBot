"""Finance hub: orders + payments tabs and domain settings modal."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import quote, urlencode

from fastapi import Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.finance_export_pages import export_context
from app.services.cleanup_settings import ACK_RETIRED_PATH, SAVE_PATH as CLEANUP_SAVE_PATH
from app.services.order_purge import purge_panel_context
from app.services.stale_order_cleanup import soft_cancel_retired_notice_on
from app.db.models import BotUser, Order, Payment, PaymentStatus, Plan
from app.services.authz import authz_from_staff, can_shop
from app.services.blupal_webhook import webhook_address as blupal_webhook_address
from app.services.cancellation_snapshot import elapsed_label
from app.services.dashboard_trend import sales_trend_or_empty
from app.services.deposit_ledger import PERMISSION as DEPOSITS_PERMISSION
from app.services.finance_charts import finance_charts, method_segments
from app.services.finance_desks import visible_finance_tabs
from app.services.list_query import (
    DEFAULT_LIST_PAGE_SIZE,
    build_list_pager,
    ilike_pattern,
    list_offset,
    normalize_search_q,
    parse_list_page,
)
from app.services import customer_trust as trust
from app.services.payment_voids import list_voids
from app.services.payment_receipts import MAX_EXTRA_RECEIPTS, photo_counts, receipt_file_id
from app.services.receipt_texts import texts_of_payments
from app.services.receipt_reject_reasons import list_reasons, picker_items
from app.services.receipt_files import fetch_telegram_file, payment_bot_token
from app.services.shop_scope import is_platform_admin, payment_shop_id, shop_owner_id
from app.services.order_target_service import renewal_service_labels
from app.services.stuck_order_resolution import describe_stuck_orders
from app.services.users import SETTING_GROUPS, TAB_SETTING_GROUPS, get_all_settings

logger = logging.getLogger(__name__)

# The tab of receipts that wait for a yes or a no.
WAITING = "waiting"


def _sql_substr(col, pat: str):
    """Case-insensitive substring match."""
    return func.lower(cast(col, String)).like(pat, escape="\\")


def _order_search_clause(pat: str):
    return or_(
        _sql_substr(Order.id, pat),
        _sql_substr(Order.status, pat),
        _sql_substr(Order.payment_method, pat),
        _sql_substr(Order.amount, pat),
        _sql_substr(Order.note, pat),
        _sql_substr(Order.user_id, pat),
        _sql_substr(Order.plan_id, pat),
        _sql_substr(BotUser.username, pat),
        _sql_substr(BotUser.full_name, pat),
        _sql_substr(BotUser.telegram_id, pat),
        _sql_substr(Plan.name, pat),
    )


def _payment_search_clause(pat: str, needle: str):
    parts = [
        _sql_substr(Payment.id, pat),
        _sql_substr(Payment.user_id, pat),
        _sql_substr(Payment.order_id, pat),
        _sql_substr(Payment.amount, pat),
        _sql_substr(Payment.status, pat),
        _sql_substr(Payment.method, pat),
        _sql_substr(Payment.review_note, pat),
        _sql_substr(BotUser.username, pat),
        _sql_substr(BotUser.full_name, pat),
        _sql_substr(BotUser.telegram_id, pat),
    ]
    if "شارژ" in needle:
        parts.append(Payment.is_wallet_topup.is_(True))
    if "خرید" in needle:
        parts.append(Payment.is_wallet_topup.is_(False))
    return or_(*parts)


async def _receipt_ctx(session: AsyncSession, payments: list[Payment]) -> dict[str, dict]:
    """The receipt photos and texts of the payments shown on the page."""
    return {
        "receipt_photos": await photo_counts(session, payments),
        "receipt_texts": await texts_of_payments(session, [int(payment.id) for payment in payments]),
    }


async def _authorize_receipt_access(
    session: AsyncSession,
    staff: dict,
    payment: Payment,
) -> tuple[Order | None, int | None] | None:
    """Return (order, payment shop id) if staff may view this receipt, else None.

    The shop of a payment is its own: a top-up's wallet shop or its order's shop, never the payer's
    attribution. Platform admins see platform payments only; shop staff only their shop's.
    """
    order: Order | None = None
    if payment.order_id:
        order = await session.get(Order, int(payment.order_id))

    tenant_rid = payment_shop_id(payment, order)

    if is_platform_admin(staff):
        if tenant_rid:
            return None
        return order, None

    rid = shop_owner_id(staff)
    if not rid or not tenant_rid or int(tenant_rid) != int(rid):
        return None
    return order, int(tenant_rid)


async def _orders_with_plans(session: AsyncSession, payments: list[Payment]) -> dict[int, Order]:
    """The orders of these payments, each with its plan, by order id."""
    ids = {int(p.order_id) for p in payments if p.order_id}
    if not ids:
        return {}
    query = select(Order).options(selectinload(Order.plan)).where(Order.id.in_(ids))
    return {int(order.id): order for order in (await session.scalars(query)).all()}


def _groups_for_tab(tab: str) -> tuple[list[str], dict]:
    tab_groups = TAB_SETTING_GROUPS.get(tab, [])
    groups = {name: SETTING_GROUPS[name] for name in tab_groups if name in SETTING_GROUPS}
    return tab_groups, groups


def _set_blupal_webhook(ctx: dict, *, tenant_key: int, for_platform: bool) -> None:
    """The BluPal webhook of the shop whose payment settings this page edits; tenant 0 is the main shop."""
    address = blupal_webhook_address(tenant_key, for_platform=for_platform)
    ctx["blupal_webhook_url"] = address.url
    ctx["blupal_webhook_hint"] = address.missing_hint


def _has_shop(staff: dict) -> bool:
    """Whether this person works for the platform or one known shop; without it nothing below may be shown."""
    return is_platform_admin(staff) or bool(shop_owner_id(staff))


def _settings_section(params: Mapping[str, str], openable: frozenset[str]) -> str:
    """The section of «تنظیمات مالی» the address opens; '' leaves the modal closed and «list» opens its list."""
    # A refused export comes back with ``export=1`` and the form's own fields.
    requested = "export" if params.get("export") == "1" else (params.get("settings") or "").strip()
    if requested == "purge":
        requested = "cleanup"  # the deletion rules moved into the cleanup tab
    if requested == "billing" and requested not in openable:
        requested = "payment"
    return requested if requested in openable else ""


async def _reject_reasons(session: AsyncSession, staff: dict, authz: dict, tab: str) -> list[dict]:
    """The reasons of the «رد رسید» dialog; none where this person cannot reject a receipt."""
    shop_id = None if is_platform_admin(staff) else shop_owner_id(staff)
    if tab not in {"orders", "payments", WAITING} or not can_shop(authz, "payments") or not (is_platform_admin(staff) or shop_id):
        return []
    return picker_items(await list_reasons(session, shop_id))


async def _trust_context(session: AsyncSession, staff: dict, authz: dict, payments: list[Payment]) -> dict[str, object]:
    """Each payer's trust and the receipts already recorded as fake, for the shown payments."""
    shop_id = None if is_platform_admin(staff) else shop_owner_id(staff)
    if not can_shop(authz, trust.VIEW_PERMISSION) or not (is_platform_admin(staff) or shop_id):
        return {}
    return {
        "payer_trust": await trust.trust_of_many(session, shop_id, {int(p.user_id) for p in payments}),
        "fake_payments": await trust.flagged_payment_ids(session, [int(p.id) for p in payments]),
        "can_flag_fake": can_shop(authz, trust.ADJUST_PERMISSION),
    }


def register_finance_pages(app, *, render, require_staff, get_db):
    @app.get("/finance", response_class=HTMLResponse)
    async def finance_page(
        request: Request,
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        authz = authz_from_staff(staff)
        can_orders = can_shop(authz, "orders")
        can_payments = can_shop(authz, "payments")
        if not (can_orders or can_payments):
            return RedirectResponse("/home", status_code=303)

        can_finance_settings = staff.get("role") == "admin" or can_shop(authz, "shop_settings")
        can_billing_settings = staff.get("role") == "admin"

        tab = (request.query_params.get("tab") or "").strip()
        if tab == "behavior":
            # The customer-behaviour panel moved to the marketing section.
            return RedirectResponse("/funnel", status_code=303)
        if tab not in {"reports", "orders", "payments", WAITING, "delivery", "cancellations", "automation"}:
            tab = WAITING if can_payments else "reports"
        if tab == WAITING and not can_payments:
            tab = "reports"
        if tab == "reports" and not (can_orders or can_payments):
            tab = "payments"
        if tab == "orders" and not can_orders:
            tab = "reports" if can_payments else "payments"
        if tab == "payments" and not can_payments:
            tab = "reports" if can_orders else "orders"
        if tab == "delivery" and not can_orders:
            tab = "reports" if (can_orders or can_payments) else "payments"
        if tab == "cancellations" and not can_orders:
            tab = "reports" if (can_orders or can_payments) else "payments"
        if tab == "automation" and not can_orders:
            tab = "reports" if (can_orders or can_payments) else "payments"

        report_period = (request.query_params.get("period") or "week").strip().lower()
        if report_period not in {"day", "week", "month"}:
            report_period = "week"

        search_q = normalize_search_q(request.query_params.get("q"))
        export_ctx = export_context(staff, entered=request.query_params)
        can_view_trust = _has_shop(staff) and can_shop(authz, trust.VIEW_PERMISSION)
        can_use_deposits = _has_shop(staff) and can_shop(authz, DEPOSITS_PERMISSION)
        can_purge = staff.get("role") == "admin" or can_shop(authz, "orders_purge")
        open_settings = _settings_section(request.query_params, frozenset(key for key, allowed in {
            "list": can_finance_settings or can_view_trust or can_use_deposits or export_ctx["export_datasets"],
            "payment": can_finance_settings,
            "billing": can_finance_settings and can_billing_settings,
            "cleanup": can_finance_settings and can_purge,
            "export": export_ctx["export_datasets"],
        }.items() if allowed))

        ctx: dict = {
            "staff": staff,
            "finance_tab": tab,
            "can_orders": can_orders,
            "can_payments": can_payments,
            "can_finance_settings": can_finance_settings,
            "can_billing_settings": can_billing_settings and can_finance_settings,
            "can_receipt_reasons": can_finance_settings and _has_shop(staff),
            "can_view_trust": can_view_trust,
            "can_use_deposits": can_use_deposits,
            "can_pending_orders": False,
            "open_finance_settings": open_settings,
            "q": search_q,
            "orders": [],
            "payments_by_order": {},
            "payments": [],
            # Receipt photos and texts per payment shown on the page.
            "receipt_photos": {},
            "receipt_texts": {},
            "payers": {},
            "delivery_failures": [],
            "stuck_paid_orders": [],
            "stuck_order_ids": set(),
            "stuck_only_order_ids": [],
            "orders_by_id": {},
            "delivery_diag_by_order": {},
            "stuck_reasons": {},
            "delivery_payments_by_order": {},
            "pager": None,
            "flash_ok": request.query_params.get("ok")
            or ("ذخیره شد." if request.query_params.get("saved") == "1" else None),
            "flash_err": request.query_params.get("err"),
            "values": {},
            "payment_tab_groups": [],
            "payment_groups": {},
            "billing_tab_groups": [],
            "billing_groups": {},
            "payment_settings_action": "",
            "blupal_webhook_url": "",
            "blupal_webhook_hint": "",
            "billing_settings_action": "",
            "cleanup_settings_action": "",
            "soft_cancel_retired_notice": False,
            "soft_cancel_retired_ack_action": "",
            "purge": None,
            "receipt_matches": {},
            "report": {},
            "report_period": report_period,
            "cancel_requests": [],
            "cancel_next_before": None,
            "cancel_labels": {},
            "can_approve_cancel": False,
            "can_void_payment": False,
            "payment_voids": {},
            "reject_reasons": await _reject_reasons(session, staff, authz, tab),
            "automation_items": [],
            "automation_next": None,
            "automation_labels": {},
            "automation_actions": {},
            "automation_missing_bots": [],
            "automation_flash_err": request.query_params.get("error"),
            "cancel_flash_err": request.query_params.get("error"),
            "finance_access": await visible_finance_tabs(session, staff),
        }
        ctx.update(export_ctx)

        if can_finance_settings:
            # Owner/platform settings only for real Owner. Scoped staff without
            # resolvable shop_owner_id must NOT fall through to Owner settings.
            pay_groups_names, pay_groups = _groups_for_tab("payment")
            bill_groups_names, bill_groups = _groups_for_tab("billing")
            ctx["payment_tab_groups"] = pay_groups_names
            ctx["payment_groups"] = pay_groups
            ctx["billing_tab_groups"] = bill_groups_names
            ctx["billing_groups"] = bill_groups
            next_base = f"/finance?tab={tab}"
            if is_platform_admin(staff):
                ctx["values"] = await get_all_settings(session)
                _set_blupal_webhook(ctx, tenant_key=0, for_platform=True)
                ctx["payment_settings_action"] = (
                    f"/settings?tab=payment&next={quote(next_base + '&settings=payment')}"
                )
                ctx["billing_settings_action"] = (
                    f"/settings?tab=billing&next={quote(next_base + '&settings=billing')}"
                )
                ctx["cleanup_settings_action"] = f"{CLEANUP_SAVE_PATH}?next={quote(next_base + '&settings=cleanup')}"
                ctx["soft_cancel_retired_ack_action"] = (
                    f"{ACK_RETIRED_PATH}?next={quote(next_base + '&settings=payment')}"
                )
                ctx["purge"] = await purge_panel_context(
                    session, staff, ctx["values"], return_to=next_base + "&settings=cleanup"
                )
            else:
                rid = shop_owner_id(staff)
                if rid:
                    ctx["values"] = await get_all_settings(session, reseller_id=rid)
                    _set_blupal_webhook(ctx, tenant_key=rid, for_platform=False)
                    ctx["crypto_rate_scope"] = rid
                    ctx["payment_settings_action"] = (
                        f"/shop-settings?tab=payment&next={quote(next_base + '&settings=payment')}"
                    )
                    ctx["can_billing_settings"] = False
                    ctx["cleanup_settings_action"] = f"{CLEANUP_SAVE_PATH}?next={quote(next_base + '&settings=cleanup')}"
                    ctx["soft_cancel_retired_ack_action"] = (
                        f"{ACK_RETIRED_PATH}?next={quote(next_base + '&settings=payment')}"
                    )
                    ctx["purge"] = await purge_panel_context(
                        session, staff, ctx["values"], return_to=next_base + "&settings=cleanup"
                    )
                # else: leave values={} — fail-closed / degraded, no Owner fallback
            if ctx["values"]:
                ctx["soft_cancel_retired_notice"] = soft_cancel_retired_notice_on(ctx["values"])
            ctx["can_pending_orders"] = ctx["purge"] is not None
            if open_settings == "cleanup" and not ctx["can_pending_orders"]:
                ctx["open_finance_settings"] = "payment" if can_finance_settings else ""

        if ctx["open_finance_settings"]:
            # A settings page of its own at this address; the tab behind it is not read.
            return render(request, "finance.html", ctx)

        page = parse_list_page(request.query_params.get("page"))
        page_size = DEFAULT_LIST_PAGE_SIZE

        if tab == "reports" and (can_orders or can_payments):
            from app.services.db_safe import recover_session
            from app.services.finance_reports import build_finance_report

            await recover_session(session)
            if is_platform_admin(staff):
                rid = None
            else:
                rid = shop_owner_id(staff)
                if not rid:
                    ctx["flash_err"] = ctx["flash_err"] or "محدوده فروشگاه مشخص نیست"
                    return render(request, "finance.html", ctx)
            ctx["report"] = await build_finance_report(
                session, reseller_id=rid, period=report_period
            )
            ctx["report_period"] = report_period
            ctx["trend"] = await sales_trend_or_empty(session, reseller_id=rid)
            ctx["charts"] = await finance_charts(session, reseller_id=rid)
            ctx["method_segments"] = method_segments(ctx["report"]["payment_methods"])

        elif tab == "orders" and can_orders:
            base_filters = []
            if is_platform_admin(staff):
                base_filters.append(Order.reseller_id.is_(None))
            else:
                rid = shop_owner_id(staff)
                if not rid:
                    ctx["flash_err"] = ctx["flash_err"] or "محدوده فروشگاه مشخص نیست"
                    return render(request, "finance.html", ctx)
                base_filters.append(Order.reseller_id == rid)

            search_pat = ilike_pattern(search_q.casefold()) if search_q else ""
            join_user_plan = bool(search_q)

            count_q = select(func.count()).select_from(Order)
            list_q = select(Order).options(
                selectinload(Order.plan), selectinload(Order.user)
            )
            if join_user_plan:
                count_q = count_q.outerjoin(BotUser, BotUser.id == Order.user_id).outerjoin(
                    Plan, Plan.id == Order.plan_id
                )
                list_q = list_q.outerjoin(BotUser, BotUser.id == Order.user_id).outerjoin(
                    Plan, Plan.id == Order.plan_id
                )
            for f in base_filters:
                count_q = count_q.where(f)
                list_q = list_q.where(f)
            if search_q:
                clause = _order_search_clause(search_pat)
                count_q = count_q.where(clause)
                list_q = list_q.where(clause)

            total = int((await session.scalar(count_q)) or 0)
            pager = build_list_pager(
                page=page, page_size=page_size, fetched=0, total=total
            )
            page = int(pager["page"])
            orders = list(
                (
                    await session.execute(
                        list_q.order_by(Order.id.desc())
                        .offset(list_offset(page, page_size))
                        .limit(page_size)
                    )
                )
                .scalars()
                .all()
            )
            pager = build_list_pager(
                page=page,
                page_size=page_size,
                fetched=len(orders),
                total=total,
            )
            payments_by_order: dict[int, Payment] = {}
            if orders:
                ids = [o.id for o in orders]
                pay_rows = (
                    await session.execute(
                        select(Payment)
                        .where(Payment.order_id.in_(ids))
                        .order_by(Payment.id.desc())
                    )
                ).scalars().all()
                for p in pay_rows:
                    if p.order_id is not None and p.order_id not in payments_by_order:
                        payments_by_order[p.order_id] = p
            ctx["orders"] = orders
            ctx["order_renewal_services"] = await renewal_service_labels(session, list(orders))
            ctx["payments_by_order"] = payments_by_order
            ctx.update(await _receipt_ctx(session, list(payments_by_order.values())))
            ctx["pager"] = pager
            ctx["stuck_order_ids"] = {
                int(o.id)
                for o in orders
                if o.status in {"paid", "delivering"} and o.service_id is None
            }

        elif tab in {"payments", WAITING} and can_payments:
            search_pat = ilike_pattern(search_q.casefold()) if search_q else ""
            needle = search_q.casefold() if search_q else ""

            if is_platform_admin(staff):
                # Platform scope only — never list reseller-tenant wallet topups/orders.
                scope = or_(
                    and_(
                        Payment.is_wallet_topup.is_(True),
                        Payment.wallet_shop_id.is_(None),
                    ),
                    and_(
                        Payment.is_wallet_topup.is_(False),
                        Order.reseller_id.is_(None),
                    ),
                )
                count_q = (
                    select(func.count())
                    .select_from(Payment)
                    .outerjoin(Order, Order.id == Payment.order_id)
                    .outerjoin(BotUser, BotUser.id == Payment.user_id)
                    .where(scope)
                )
                list_q = (
                    select(Payment)
                    .outerjoin(Order, Order.id == Payment.order_id)
                    .outerjoin(BotUser, BotUser.id == Payment.user_id)
                    .where(scope)
                )
            else:
                rid = shop_owner_id(staff)
                if not rid:
                    ctx["flash_err"] = ctx["flash_err"] or "محدوده فروشگاه مشخص نیست"
                    return render(request, "finance.html", ctx)
                scope_filters = (
                    Order.reseller_id == rid,
                    Payment.is_wallet_topup.is_(False),
                )
                count_q = (
                    select(func.count())
                    .select_from(Payment)
                    .join(Order, Order.id == Payment.order_id)
                    .outerjoin(BotUser, BotUser.id == Payment.user_id)
                    .where(*scope_filters)
                )
                list_q = (
                    select(Payment)
                    .join(Order, Order.id == Payment.order_id)
                    .outerjoin(BotUser, BotUser.id == Payment.user_id)
                    .where(*scope_filters)
                )

            if tab == WAITING:
                waiting = Payment.status == PaymentStatus.PENDING.value
                count_q = count_q.where(waiting)
                list_q = list_q.where(waiting)
            if search_q:
                clause = _payment_search_clause(search_pat, needle)
                count_q = count_q.where(clause)
                list_q = list_q.where(clause)

            total = int((await session.scalar(count_q)) or 0)
            pager = build_list_pager(
                page=page, page_size=page_size, fetched=0, total=total
            )
            page = int(pager["page"])
            payments = list(
                (
                    await session.execute(
                        list_q.order_by(Payment.id.desc())
                        .offset(list_offset(page, page_size))
                        .limit(page_size)
                    )
                )
                .scalars()
                .unique()
                .all()
            )
            pager = build_list_pager(
                page=page,
                page_size=page_size,
                fetched=len(payments),
                total=total,
            )
            payer_ids = {int(p.user_id) for p in payments if p.user_id}
            payers: dict[int, BotUser] = {}
            if payer_ids:
                payers = {
                    int(u.id): u
                    for u in (
                        await session.execute(select(BotUser).where(BotUser.id.in_(payer_ids)))
                    ).scalars().all()
                }
            ctx["payments"] = payments
            if tab == WAITING:
                ctx["waiting_orders"] = await _orders_with_plans(session, payments)
                now = datetime.now(UTC)
                ctx["waiting_since"] = {int(p.id): elapsed_label(p.receipt_at or p.created_at, now) for p in payments}
            ctx["payers"] = payers
            ctx.update(await _receipt_ctx(session, list(payments)))
            ctx["pager"] = pager
            ctx["can_void_payment"] = can_shop(authz, "payment_void") and (
                is_platform_admin(staff) or bool(shop_owner_id(staff))
            )
            ctx["payment_voids"] = await list_voids(session, [int(p.id) for p in payments])
            ctx.update(await _trust_context(session, staff, authz, payments))
            # Soft receipt match suggestions for pending payments
            from app.services.users import on as _on
            from app.services.receipt_matching import suggest_receipt_matches

            values = ctx.get("values") or {}
            if _on(values.get("receipt_auto_match_enabled", "1")):
                try:
                    window = int(values.get("receipt_match_window_minutes") or 120)
                except Exception:
                    window = 120
                rid_scope = None if is_platform_admin(staff) else shop_owner_id(staff)
                matches: dict[int, list] = {}
                for p in payments:
                    if p.status != "pending" or not p.receipt_file_id:
                        continue
                    try:
                        # A savepoint: a failed suggestion must not expire the rows the page still renders.
                        async with session.begin_nested():
                            matches[int(p.id)] = await suggest_receipt_matches(
                                session,
                                payment=p,
                                window_minutes=window,
                                reseller_id=rid_scope,
                            )
                    except Exception:  # noqa: BLE001 - suggestions are optional; the page shows the payment without them
                        logger.warning("receipt match suggestion failed payment=%s", p.id, exc_info=True)
                        continue
                ctx["receipt_matches"] = matches

        elif tab == "delivery" and can_orders:
            from app.services.db_safe import rollback_quiet
            from app.services.delivery_failures import list_open_delivery_failures, list_stuck_paid_orders

            rid = None if is_platform_admin(staff) else shop_owner_id(staff)
            if not is_platform_admin(staff) and not rid:
                ctx["flash_err"] = ctx["flash_err"] or "محدوده فروشگاه مشخص نیست"
                return render(request, "finance.html", ctx)
            try:
                from app.services.payment_review_diag import diagnose_order_deliveries

                failures = await list_open_delivery_failures(session, reseller_id=rid)
                stuck = await list_stuck_paid_orders(session, reseller_id=rid, limit=100)
                failure_oids = {int(f.order_id) for f in failures}
                order_ids = list(failure_oids | {int(o.id) for o in stuck})
                orders_by_id: dict[int, Order] = {}
                if order_ids:
                    for o in (
                        await session.execute(
                            select(Order)
                            .options(selectinload(Order.user), selectinload(Order.plan))
                            .where(Order.id.in_(order_ids))
                        )
                    ).scalars().all():
                        orders_by_id[int(o.id)] = o
                for o in stuck:
                    orders_by_id.setdefault(int(o.id), o)

                payments_by_order: dict[int, Payment] = {}
                if order_ids:
                    for p in (
                        await session.execute(
                            select(Payment)
                            .where(Payment.order_id.in_(order_ids))
                            .order_by(Payment.id.desc())
                        )
                    ).scalars().all():
                        oid = int(p.order_id) if p.order_id else 0
                        if oid and oid not in payments_by_order:
                            payments_by_order[oid] = p

                diag_by_order = await diagnose_order_deliveries(
                    session, orders_by_id.values(), payments_by_order
                )

                ctx["delivery_failures"] = failures
                ctx["stuck_paid_orders"] = stuck
                ctx["stuck_order_ids"] = {int(o.id) for o in stuck}
                ctx["orders_by_id"] = orders_by_id
                ctx["stuck_only_order_ids"] = sorted(
                    {int(o.id) for o in stuck} - failure_oids, reverse=True
                )
                ctx["delivery_diag_by_order"] = diag_by_order
                ctx["delivery_payments_by_order"] = payments_by_order
                ctx["stuck_reasons"] = await describe_stuck_orders(session, stuck)
                ctx["renewal_services"] = await renewal_service_labels(session, list(orders_by_id.values()))
            except Exception:
                logger.exception("delivery failures tab failed")
                await rollback_quiet(session)
                ctx["delivery_failures"] = []
                ctx["stuck_paid_orders"] = []
                ctx["stuck_order_ids"] = set()
                ctx["stuck_only_order_ids"] = []
                ctx["orders_by_id"] = {}
                ctx["delivery_diag_by_order"] = {}
                ctx["delivery_payments_by_order"] = {}
                ctx["stuck_reasons"] = {}

        elif tab == "cancellations" and can_orders:
            from app.services.cancellation_snapshot import facts_by_request
            from app.services.service_cancellations import (
                STATUS_LABELS,
                list_cancellation_requests,
            )
            from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id

            try:
                scope = resolve_shop_scope_id(staff)
            except ShopScopeError:
                ctx["flash_err"] = ctx["flash_err"] or "محدوده فروشگاه مشخص نیست"
                return render(request, "finance.html", ctx)
            before_raw = (request.query_params.get("before") or "").strip()
            before = int(before_raw) if before_raw.isdigit() else None
            rows, next_before = await list_cancellation_requests(
                session, scope, before=before, limit=50
            )
            ctx["cancel_requests"] = rows
            ctx["cancel_facts"] = facts_by_request(row for row, _username in rows)
            ctx["cancel_next_before"] = next_before
            ctx["cancel_labels"] = STATUS_LABELS
            ctx["can_approve_cancel"] = can_payments

        elif tab == "automation" and can_orders:
            from app.services.automation_review import (
                STATE_LABELS,
                list_review_queue,
                shops_without_bot_token,
            )
            from app.services.service_automation import LABELS
            from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id

            try:
                scope = resolve_shop_scope_id(staff)
            except ShopScopeError:
                ctx["flash_err"] = ctx["flash_err"] or "محدوده فروشگاه مشخص نیست"
                return render(request, "finance.html", ctx)
            after_raw = (request.query_params.get("after") or "").strip()
            items, next_cursor = await list_review_queue(
                session, shop_id=scope, after_service_id=int(after_raw) if after_raw.isdigit() else 0
            )
            ctx["automation_items"] = items
            ctx["automation_next"] = next_cursor
            ctx["automation_labels"] = STATE_LABELS
            ctx["automation_actions"] = LABELS
            if scope is None:
                ctx["automation_missing_bots"] = await shops_without_bot_token(session)

        return render(request, "finance.html", ctx)

    def _legacy_finance_redirect(tab: str):
        async def _redir(request: Request):
            params = {"tab": tab}
            for k in ("q", "ok", "err", "saved", "settings"):
                v = request.query_params.get(k)
                if v:
                    params[k] = v
            return RedirectResponse(f"/finance?{urlencode(params)}", status_code=303)

        return _redir

    app.add_api_route("/orders", _legacy_finance_redirect("orders"), methods=["GET"], response_class=HTMLResponse)
    app.add_api_route("/payments", _legacy_finance_redirect("payments"), methods=["GET"], response_class=HTMLResponse)

    @app.get("/payments/{payment_id}/receipt")
    async def payment_receipt(
        payment_id: int,
        n: int = Query(0, ge=0, le=MAX_EXTRA_RECEIPTS),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        """The payment's receipt photo ``n`` (0 the first, then the extra ones in the order sent)."""
        authz = authz_from_staff(staff)
        if not can_shop(authz, "payments"):
            return RedirectResponse("/home", status_code=303)
        payment = await session.get(Payment, int(payment_id))
        if not payment:
            return Response(status_code=404, content="رسید یافت نشد")
        first = (payment.receipt_file_id or "").strip()
        if not first or first.startswith("stars:"):
            return Response(status_code=404, content="رسید تصویری نیست")

        scoped = await _authorize_receipt_access(session, staff, payment)
        if scoped is None:
            return Response(status_code=403, content="دسترسی ندارید")
        order, payer_reseller_id = scoped
        file_id = (await receipt_file_id(session, payment, n) or "").strip()
        if not file_id:
            return Response(status_code=404, content="رسید یافت نشد")

        token = await payment_bot_token(
            session,
            payment,
            order=order,
            payer_reseller_id=payer_reseller_id,
        )
        if not token:
            return Response(status_code=503, content="توکن ربات تنظیم نشده")
        try:
            fetched = await fetch_telegram_file(token, file_id)
        except Exception:
            logger.exception("receipt getFile failed payment_id=%s", payment_id)
            fetched = None
        if not fetched:
            return Response(status_code=502, content="دریافت رسید از تلگرام ناموفق بود")
        body, ctype = fetched
        return Response(
            content=body,
            media_type=ctype,
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'inline; filename="receipt-{payment_id}-{n + 1}"',
                "X-Content-Type-Options": "nosniff",
            },
        )
