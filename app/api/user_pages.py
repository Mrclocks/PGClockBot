"""Bot-user management pages (platform admin)."""

from __future__ import annotations

import html
import secrets
from collections.abc import Mapping
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import true
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Plan
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.action_reasons import ReasonRequired, log_reasoned_action, reason_from_form
from app.services.adjust_mode import signed_adjustment
from app.services.authz import authz_from_staff, can_shop
from app.services.bot_user_admin import (
    CUSTOMER_SERVICES_PERMISSION,
    customer_service_actions,
    may_manage_customer_services,
)
from app.services.customer_marks import marks_for_staff, may_edit_private_marks
from app.services.customer_trust import trust_for_staff
from app.services.account_hold_actions import customer_hold_form_context
from app.services.service_hold_access import may_hold_services
from app.services.service_holds import staff_hold_rows
from app.services.shop_customer_block import shop_block_form_context
from app.services.shop_points_adjust import shop_points_form_context
from app.services.shop_wallet_adjust import shop_wallet_form_context
from app.services.demo_users import DEMO_USERS_PERMISSION, set_demo_user
from app.services.pg_access import staff_user_actions
from app.services.quick_links import service_renew_links
from app.services.person_tags import tags_of
from app.services.platform_identity import is_explicit_owner_staff
from app.services.service_import_assign import may_assign_existing_services
from app.services.resellers import list_active_reseller_plans
from app.services.shop_payg_prices import plans_by_price
from app.services.shop_membership import assert_customer_in_staff_scope
from app.services.shop_scope import (
    ShopScopeError,
    resolve_shop_scope_id,
)
from app.services.user_card import (
    DEFAULT_CARD_PAGE,
    USER_CARD_PAGES,
    USER_CARD_PERMISSION,
    build_user_card,
    user_card_page,
    user_card_rights,
)
from app.services.customer_row import person_marks
from app.services.table_bulk import redirect_bulk, sanitize_return_to
from app.services.user_photo import cached_photo, photo_bot, user_photo
from app.services.telegram_target import find_target_user, parse_telegram_target

EXISTING_USER_OPENED = "این کاربر از قبل در ربات هست؛ پروفایلش باز شد."


def _q(msg: str) -> str:
    return quote(str(msg), safe="")


def _op_err(exc: BaseException, *, prefix: str) -> str:
    """Staff-facing error with PasarGuard detail when available."""
    from app.services.redact import operator_error

    return operator_error(exc, prefix=prefix)


def _redirect_user(user_id: int, *, ok: str | None = None, err: str | None = None):
    """After modal edits, return to users list and reopen the edit modal."""
    qs = [f"edit={int(user_id)}"]
    if err:
        qs.append(f"err={_q(err)}")
    elif ok:
        qs.append(f"ok={_q(ok)}")
    return RedirectResponse(f"/users?{'&'.join(qs)}", status_code=303)


def redirect_to_opener(form: Mapping[str, object], default: str, *, ok: str | None = None, err: str | None = None) -> RedirectResponse:
    """Back to the list a card's action was sent from, with its filter and page (``return_to``), else ``default``."""
    return redirect_bulk(sanitize_return_to(str(form.get("return_to") or ""), default=default), ok=ok, err=err)


def user_card_actions(staff: dict, user: BotUser, *, shop_scope: int | None, opened_from: str | None) -> dict:
    """Which actions the user card offers, and where «ویرایش» leads.

    - Resellers list: the platform owner edits a reseller in that page's reseller edit modal.
    - Any other table (users, payments, tickets, …): the customer edit window, opened over the card on the same page.
    Customer edit is offered to anyone working in a shop; each change inside it checks its own permission.
    ``opened_from`` only ever selects one of the known pages.
    """
    page = user_card_page(opened_from)
    in_shop = is_explicit_owner_staff(staff) or shop_scope is not None
    if page == "resellers":
        edit = "reseller" if user.role == "reseller" and is_explicit_owner_staff(staff) else None
    else:
        edit = "user" if in_shop else None
    return {"edit_target": edit, "can_message": not user.is_blocked}


def _list_return_from_form(form) -> tuple[str, str | None]:
    from app.services.users_ops import normalize_users_filter

    fk = normalize_users_filter(str(form.get("return_filter") or form.get("filter") or "all"))
    q = str(form.get("return_q") or form.get("q") or "").strip() or None
    return fk, q


def _renewed_text(plan_name: str, username: str | None) -> str:
    """The plan of the renewed service and, on a line of its own, which account it is: several may have one plan."""
    done = f"سرویس {plan_name} تمدید شد" if plan_name and plan_name != username else "سرویس تمدید شد"
    return f"{done}\n{username}" if username else done


def _redirect_list_form(
    form,
    *,
    ok: str | None = None,
    err: str | None = None,
    uid: int | None = None,
):
    from app.services.users_ops import users_list_href

    if form.get("return_to"):
        return redirect_to_opener(form, USER_CARD_PAGES[DEFAULT_CARD_PAGE], ok=ok, err=err)
    return_page = str(form.get("return_page") or "")
    if return_page in USER_CARD_PAGES and return_page != DEFAULT_CARD_PAGE:
        href = USER_CARD_PAGES[return_page]
    else:
        fk, q = _list_return_from_form(form)
        href = users_list_href(filter_key=fk, uid=uid, q=q)
    bits = []
    if err:
        bits.append(f"err={_q(err)}")
    elif ok:
        bits.append(f"ok={_q(ok)}")
    if bits:
        href += ("&" if "?" in href else "?") + "&".join(bits)
    return RedirectResponse(href, status_code=303)


async def _require_scoped_user(
    session: AsyncSession,
    staff: dict,
    user_id: int,
    *,
    fragment: bool = False,
) -> BotUser | RedirectResponse | HTMLResponse:
    user = await session.get(BotUser, int(user_id))
    if not user:
        if fragment:
            return HTMLResponse(
                '<div class="flash err">کاربر یافت نشد</div>', status_code=404
            )
        return RedirectResponse(f"/users?err={_q('کاربر یافت نشد')}", status_code=303)
    try:
        await assert_customer_in_staff_scope(session, staff, user)
    except ShopScopeError as e:
        if fragment:
            return HTMLResponse(
                f'<div class="flash err">{html.escape(e.message)}</div>',
                status_code=403,
            )
        return RedirectResponse(f"/users?err={_q(e.message)}", status_code=303)
    return user


def register_user_pages(app, *, render, require_admin, get_db, require_perm=None) -> None:
    require_ops = require_perm("dashboard") if require_perm else require_admin
    require_card = require_perm(USER_CARD_PERMISSION) if require_perm else require_admin
    require_service_ops = (
        require_perm(CUSTOMER_SERVICES_PERMISSION) if require_perm else require_admin
    )

    @app.post("/users/{user_id}/demo")
    async def user_demo(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ) -> RedirectResponse:
        form = await request.form()
        state = form.get("is_demo")
        if state not in {"0", "1"}:
            return _redirect_user(user_id, err="وضعیت کاربر دمو نامعتبر است")
        try:
            await set_demo_user(session, staff, user_id, is_demo=state == "1")
        except (PermissionError, ValueError, ShopScopeError) as exc:
            return _redirect_user(user_id, err=str(exc))
        return _redirect_user(user_id, ok="وضعیت کاربر دمو ذخیره شد")

    async def _open_existing_by_username(
        session: AsyncSession, form: object, raw: str, *, owner: bool, scope: int | None
    ) -> RedirectResponse:
        from app.services.users_ops import users_list_href

        clause = true() if owner else BotUser.reseller_id == int(scope or 0)
        try:
            user = await find_target_user(session, raw, scope=clause)
        except ValueError as exc:
            return _redirect_list_form(form, err=str(exc))
        fk, q = _list_return_from_form(form)
        href = users_list_href(filter_key=fk, uid=int(user.id), q=q)
        return RedirectResponse(
            href + ("&" if "?" in href else "?") + f"ok={_q(EXISTING_USER_OPENED)}&edit={int(user.id)}", status_code=303
        )

    @app.post("/users/create")
    async def user_create(
        request: Request,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ):
        """Owner or shop-scoped reseller may create BotUser in their own shop only."""
        from app.services.bot_user_admin import admin_create_bot_user
        from app.services.platform_identity import is_explicit_owner_staff
        from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
        from app.services.users_ops import users_list_href

        try:
            scope = resolve_shop_scope_id(staff)
        except ShopScopeError as e:
            return RedirectResponse(f"/users?err={_q(e.message)}", status_code=303)
        # Defense-in-depth: never let reseller create platform (NULL) users.
        if not is_explicit_owner_staff(staff):
            if not scope:
                return RedirectResponse(
                    f"/users?err={_q('محدوده فروشگاه مشخص نیست')}", status_code=303
                )

        form = await request.form()
        raw_tid = str(form.get("telegram_id") or "").strip()
        username = str(form.get("username") or "").strip() or None
        full_name = str(form.get("full_name") or "").strip() or None
        color_tag = str(form.get("color_tag") or "").strip() or None
        try:
            target = parse_telegram_target(raw_tid)
        except ValueError as exc:
            return _redirect_list_form(form, err=str(exc))
        if target.telegram_id is None:
            # A username cannot create anyone (Telegram never gives its id); it can only open who is already here.
            return await _open_existing_by_username(session, form, raw_tid, owner=is_explicit_owner_staff(staff), scope=scope)
        telegram_id = target.telegram_id

        try:
            user = await admin_create_bot_user(
                session,
                telegram_id=telegram_id,
                username=username,
                full_name=full_name,
                # Owner → None (platform shop); reseller → forced own scope id.
                reseller_id=None if is_explicit_owner_staff(staff) else int(scope),
                staff=staff,
                color_tag=color_tag,
            )
        except ValueError as e:
            return _redirect_list_form(form, err=str(e), uid=None)
        except Exception:
            return _redirect_list_form(form, err="ساخت کاربر ناموفق بود")

        fk, q = _list_return_from_form(form)
        href = users_list_href(filter_key=fk, uid=int(user.id), q=q)
        href += ("&" if "?" in href else "?") + f"ok={_q('کاربر جدید ساخته شد')}&edit={int(user.id)}"
        return RedirectResponse(href, status_code=303)

    @app.post("/users/{user_id}/services")
    async def user_provision_service(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ):
        """Owner/reseller assign plan — scoped user + owned catalog plan + provision gate."""
        from app.services.bot_user_admin import admin_provision_service
        from app.services.notifications import actor_label_from_staff
        from app.services.plans_catalog import get_owned_plan

        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded
        user = loaded

        form = await request.form()
        plan_raw = str(form.get("plan_id") or "").strip()
        if not plan_raw.isdigit():
            return _redirect_user(user_id, err="پلن را انتخاب کنید")
        plan = await get_owned_plan(session, int(plan_raw), staff)
        if plan is None:
            return _redirect_user(user_id, err="پلن یافت نشد")

        try:
            svc = await admin_provision_service(
                session,
                user,
                plan,
                shop_id=resolve_shop_scope_id(staff),
                staff=staff,
                actor=actor_label_from_staff(staff),
            )
        except ValueError as e:
            return _redirect_user(user_id, err=_op_err(e, prefix="اختصاص پلن ناموفق"))
        except Exception as e:
            return _redirect_user(user_id, err=_op_err(e, prefix="اختصاص پلن ناموفق"))
        label = plan.name or f"#{svc.id}"
        return _redirect_user(user_id, ok=f"پلن «{label}» اختصاص داده شد (سرویس #{svc.id})")

    @app.get("/users/{user_id}/edit", response_class=HTMLResponse)
    async def user_edit_page(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.bot_user_admin import list_service_snapshots, list_wallet_txs
        from app.services.formatting import format_toman
        from app.services.plans_catalog import list_catalog_plans
        from app.services.platform_identity import is_explicit_owner_staff

        as_fragment = request.query_params.get("fragment") == "1"
        loaded = await _require_scoped_user(
            session, staff, user_id, fragment=as_fragment
        )
        if isinstance(loaded, (RedirectResponse, HTMLResponse)):
            return loaded
        user = loaded

        from app.services.loyalty import points_balance
        from app.services.shop_scope import resolve_shop_scope_id
        from app.services.wallet import get_wallet_balance

        try:
            shop_scope = resolve_shop_scope_id(staff)
        except ShopScopeError:
            shop_scope = None
        # Display the purse for this staff's shop only (no cross-tenant leak).
        display_wallet = await get_wallet_balance(
            session, user, shop_id=shop_scope
        )
        display_points = await points_balance(session, user, shop_scope)

        can_view_services = may_manage_customer_services(staff)
        snaps = (
            await list_service_snapshots(session, int(user_id), shop_id=shop_scope)
            if can_view_services
            else []
        )
        # Same shop scope as display_wallet — never mix other purses' ledger rows.
        service_holds = await staff_hold_rows(session, staff, [int(snap.service.id) for snap in snaps])
        wallet_txs = await list_wallet_txs(
            session, int(user_id), limit=20, shop_id=shop_scope
        )
        plans = await list_catalog_plans(session, staff, include_trial=False)
        reseller_plans = await list_active_reseller_plans(session) if is_explicit_owner_staff(staff) else []
        pg_acts = customer_service_actions(staff)
        can_pg_create = bool(pg_acts.get("create"))
        can_pg_update = bool(pg_acts.get("update"))
        can_pg_delete = bool(pg_acts.get("delete"))
        from app.services.color_tags import color_tag_meta, color_tags_for_ui

        # Each shop reads only its own note and tag (the platform its own); the customer is
        # already checked to be in this staff member's scope.
        ctx = {
            "staff": staff,
            "user": user,
            "person_tags": (await tags_of(session, staff, [user])).get(int(user.id)),
            "marks": await marks_for_staff(session, staff, user),
            "show_private_marks": True,
            "can_edit_private_marks": await may_edit_private_marks(session, staff, user),
            "display_wallet": display_wallet,
            "display_points": display_points,
            "trust": (await trust_for_staff(session, staff, shop_scope, [user.id])).get(int(user.id)),
            "services": snaps,
            "renew_links": await service_renew_links(session, [snap.service for snap in snaps]),
            "can_view_services": can_view_services,
            "service_holds": service_holds,
            "can_hold_services": may_hold_services(staff),
            "wallet_txs": wallet_txs,
            "wallet_nonce": secrets.token_hex(8),
            "points_nonce": secrets.token_hex(8),
            **shop_wallet_form_context(staff),
            **shop_points_form_context(staff),
            **(await shop_block_form_context(session, staff, user)),
            **(await customer_hold_form_context(session, staff, user)),
            "plans": plans,
            "reseller_plans": reseller_plans,
            "own_price_plans": plans_by_price(reseller_plans),
            "format_toman": format_toman,
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
            # CRM identity ops stay Owner-only (not PG ACL).
            "can_manage_users": is_explicit_owner_staff(staff),
            "can_manage_demo_users": can_shop(authz_from_staff(staff), DEMO_USERS_PERMISSION),
            # Plan assign / service mutate follow PasarGuard users.* ACL.
            "can_provision_users": can_pg_create,
            "can_pg_create": can_pg_create,
            "can_pg_update": can_pg_update,
            "can_pg_delete": can_pg_delete,
            "can_assign_existing_services": may_assign_existing_services(staff),
            "color_tags": color_tags_for_ui(),
            "color_tag_meta": color_tag_meta,
        }
        if as_fragment:
            return render(request, "_user_edit_body.html", ctx)
        return render(request, "user_edit.html", ctx)

    @app.get("/users/{user_id}/card", response_class=HTMLResponse)
    async def user_card(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_card),
        session: AsyncSession = Depends(get_db),
    ):
        """One customer's card (modal fragment): the same from every page; only the viewer's rights change it."""
        loaded = await _require_scoped_user(session, staff, user_id, fragment=True)
        if isinstance(loaded, (RedirectResponse, HTMLResponse)):
            return loaded
        try:
            shop_scope = resolve_shop_scope_id(staff)
        except ShopScopeError as exc:
            return HTMLResponse(
                f'<div class="flash err">{html.escape(exc.message)}</div>', status_code=403
            )
        card = await build_user_card(
            session,
            loaded,
            shop_id=shop_scope,
            show_private_marks=True,
        )
        trust_row = (await trust_for_staff(session, staff, shop_scope, [loaded.id])).get(int(loaded.id))
        rights = await user_card_rights(session, staff, loaded)
        photos = await photo_bot(session, shop_id=shop_scope)
        return render(
            request,
            "_user_card_body.html",
            {
                "card": card,
                "trust": trust_row,
                "rights": rights,
                "marks": person_marks(loaded, tag=card.risk_tag, trust=trust_row, is_held=rights.hold is not None),
                "has_photo": await cached_photo(photos, bot_user_id=int(loaded.id)) if photos else False,
                "can_open_orders": can_shop(authz_from_staff(staff), "orders"),
                **user_card_actions(staff, loaded, shop_scope=shop_scope, opened_from=request.query_params.get("from")),
            },
        )

    @app.get("/users/{user_id}/photo")
    async def user_card_photo(
        user_id: int,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ):
        """The customer's Telegram photo as the viewer's own bot sees it; 404 shows the initial."""
        loaded = await _require_scoped_user(session, staff, user_id, fragment=True)
        if isinstance(loaded, (RedirectResponse, HTMLResponse)):
            return Response(status_code=loaded.status_code)
        try:
            bot = await photo_bot(session, shop_id=resolve_shop_scope_id(staff))
        except ShopScopeError:
            return Response(status_code=403)
        bot_user_id, telegram_id = int(loaded.id), int(loaded.telegram_id)
        # End the read transaction: a cache miss waits on Telegram.
        await session.rollback()
        data = await user_photo(bot, bot_user_id=bot_user_id, telegram_id=telegram_id) if bot else None
        if not data:
            return Response(status_code=404, headers={"Cache-Control": "private, max-age=600"})
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )

    @app.post("/users/{user_id}/wallet-credit")
    async def user_wallet_credit(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.bot_user_admin import (
            admin_adjust_user_wallet,
            parse_admin_wallet_amount,
            parse_admin_wallet_mode,
        )
        from app.services.notifications import actor_label_from_staff
        from app.services.reseller_wallet import adjust_reseller_wallet, load_reseller_profile, schedule_followups

        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded
        user = loaded
        form = await request.form()

        raw = str(form.get("amount") or "").strip()
        from app.services.shop_manual_adjust import ManualAdjustError, parse_reason

        try:
            amount = parse_admin_wallet_amount(raw)
            mode = parse_admin_wallet_mode(str(form.get("mode") or ""))
            note = parse_reason(form.get("note"))
        except ManualAdjustError as e:
            return _redirect_user(user_id, err=str(e))
        except (TypeError, ValueError) as e:
            return _redirect_user(user_id, err=str(e) or "مبلغ نامعتبر است")
        try:
            if await load_reseller_profile(session, int(user.id)) is not None:
                # A reseller's wallet is also their PAYG shop wallet: same path as the reseller page.
                nonce = str(form.get("nonce") or "").strip()
                key = f"user-page:{mode}:{user_id}:{amount}:{nonce}" if len(nonce) >= 8 else None
                change = await adjust_reseller_wallet(
                    session, user, amount, mode=mode, actor=actor_label_from_staff(staff),
                    note=note, idempotency_key=key,
                )
                schedule_followups(change)
            else:
                from app.services.shop_manual_adjust import parse_request_key

                try:
                    request_key = parse_request_key(form.get("nonce"))
                except ManualAdjustError as e:
                    return _redirect_user(user_id, err=str(e))
                change = await admin_adjust_user_wallet(
                    session,
                    user,
                    amount,
                    mode=mode,
                    actor=actor_label_from_staff(staff),
                    note=note,
                    request_key=request_key,
                )
                from app.services.manual_adjust_notices import schedule_wallet_notice

                schedule_wallet_notice(
                    user_id=int(user.id),
                    mode=mode,
                    amount=amount,
                    balance=change.balance_after,
                    shop_id=None,
                    replayed=change.replayed,
                )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))
        if mode == "credit":
            ok = f"کیف پول {amount:,} تومان شارژ شد"
        else:
            ok = f"از کیف پول {amount:,} تومان کسر شد"
        return _redirect_user(user_id, ok=ok)

    @app.post("/users/{user_id}/points-adjust")
    async def user_points_adjust(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
    ):
        """Platform owner: adjust the customer's platform points purse (shop_id=None)."""
        from app.services.loyalty import admin_adjust_points
        from app.services.notifications import actor_label_from_staff
        from app.services.shop_manual_adjust import ManualAdjustError, parse_reason, parse_request_key

        if not is_explicit_owner_staff(staff):
            return RedirectResponse("/home", status_code=303)
        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded
        user = loaded
        form = await request.form()
        mode = str(form.get("mode") or "").strip()
        raw_points = str(form.get("points") or "").strip().replace(",", "").replace("٬", "")
        try:
            request_key = parse_request_key(form.get("nonce"))
            reason = parse_reason(form.get("reason"))
        except ManualAdjustError as exc:
            return _redirect_user(user_id, err=str(exc))
        if mode not in {"credit", "debit"}:
            return _redirect_user(user_id, err="نوع تغییر نامعتبر است")
        if not raw_points.isdigit() or len(raw_points) > 12:
            return _redirect_user(user_id, err="امتیاز نامعتبر است")
        points = int(raw_points)
        if points < 1:
            return _redirect_user(user_id, err="امتیاز باید مثبت باشد")
        delta = points if mode == "credit" else -points
        try:
            change = await admin_adjust_points(
                session,
                user,
                delta,
                reason=reason,
                admin_identity=str(actor_label_from_staff(staff) or "admin"),
                shop_id=None,
                request_key=request_key,
            )
        except ValueError as exc:
            return _redirect_user(user_id, err=str(exc))
        from app.services.manual_adjust_notices import schedule_points_notice

        balance = int(change.tx.balance_after)
        schedule_points_notice(
            user_id=int(user.id),
            mode=mode,
            points=points,
            balance=balance,
            shop_id=None,
            replayed=change.replayed,
        )
        verb = "افزوده شد" if mode == "credit" else "کسر شد"
        return _redirect_user(user_id, ok=f"{points:,} امتیاز {verb} · مانده: {balance:,}")

    @app.post("/users/{user_id}/shop-points")
    async def user_shop_points_adjust(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ):
        """Shop staff: adjust this customer's points in the staff member's own shop."""
        from app.services.shop_manual_adjust import ManualAdjustError
        from app.services.shop_points_adjust import (
            adjust_shop_points,
            parse_points_request,
            points_adjust_shop,
        )

        try:
            points_adjust_shop(staff)
        except PermissionError:
            return RedirectResponse("/home", status_code=303)
        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded
        form = await request.form()
        try:
            change = await adjust_shop_points(
                session,
                staff=staff,
                request=parse_points_request(
                    raw_customer_id=str(user_id),
                    raw_points=form.get("points"),
                    direction=form.get("mode"),
                    reason=form.get("reason"),
                    request_key=form.get("nonce"),
                ),
            )
        except ManualAdjustError as exc:
            return _redirect_user(user_id, err=str(exc))
        verb = "افزوده شد" if change.direction == "credit" else "کسر شد"
        return _redirect_user(
            user_id,
            ok=f"{change.points:,} امتیاز {verb} · مانده: {change.balance_after:,}",
        )

    @app.post("/users/{user_id}/message")
    async def user_staff_message(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from app.api.message_photo_form import form_size_ok, photo_of
        from app.services.notifications import actor_label_from_staff
        from app.services.message_buttons import form_inputs
        from app.services.staff_dm_photo import NOT_A_PHOTO
        from app.services.users_quick import send_staff_dm

        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded
        user = loaded
        if not form_size_ok(request):
            return _redirect_user(user_id, err=NOT_A_PHOTO)
        form = await request.form()
        body = str(form.get("body") or form.get("text") or "")
        try:
            await send_staff_dm(
                session,
                user,
                body,
                shop_id=resolve_shop_scope_id(staff),
                actor=actor_label_from_staff(staff),
                sender_tg=int(staff.get("telegram_id") or 0),
                buttons=form_inputs(form),
                photo=await photo_of(form),
            )
            await session.commit()
        except ValueError as e:
            return _redirect_list_form(form, err=str(e), uid=user_id)
        except Exception:
            return _redirect_list_form(form, err="ارسال پیام ناموفق بود", uid=user_id)
        return _redirect_list_form(form, ok="پیام ارسال شد", uid=user_id)

    @app.post("/users/{user_id}/quick-renew")
    async def user_quick_renew(
        user_id: int,
        request: Request,
        staff: dict = Depends(require_service_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.users_quick import quick_renew_user

        form = await request.form()
        if not staff_user_actions(staff).get("update"):
            return _redirect_list_form(
                form, err="نقش پاسارگارد شما اجازه تمدید ندارد", uid=user_id
            )

        try:
            reason = reason_from_form(form)
        except ReasonRequired as exc:
            return _redirect_list_form(form, err=str(exc), uid=user_id)
        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded
        user = loaded
        sid_raw = str(form.get("service_id") or "").strip()
        service_id = int(sid_raw) if sid_raw.isdigit() else None
        try:
            svc, label = await quick_renew_user(
                session, user, service_id=service_id, staff=staff, shop_id=resolve_shop_scope_id(staff)
            )
            await session.commit()
        except ValueError as e:
            return _redirect_list_form(form, err=str(e), uid=user_id)
        except Exception as e:
            return _redirect_list_form(form, err=_op_err(e, prefix="تمدید ناموفق"), uid=user_id)
        await log_reasoned_action(
            session, staff, action="service_renew", target_type="service", target_id=svc.id, reason=reason
        )
        await notify_customers(
            session,
            [NoticeTarget(int(user.id), int(user.telegram_id or 0), svc.shop_id, svc.pg_username or "")],
            action="service_renew",
            reason=reason,
        )
        return _redirect_list_form(form, ok=_renewed_text(label, svc.pg_username), uid=user_id)

    @app.post("/users/bulk-message")
    async def users_bulk_message(
        request: Request,
        staff: dict = Depends(require_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.notifications import actor_label_from_staff
        from app.services.platform_identity import is_explicit_owner_staff
        from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
        from app.services.users_ops import normalize_users_filter
        from app.services.users_page import bulk_message_targets
        from app.services.users_quick import MAX_BULK_RECIPIENTS, bulk_staff_dm

        # Bulk is Owner-only (cross-customer blast) or reseller shop-scoped.
        try:
            scope = resolve_shop_scope_id(staff)
        except ShopScopeError as e:
            return RedirectResponse(f"/users?err={_q(e.message)}", status_code=303)
        if scope is None and not is_explicit_owner_staff(staff):
            return RedirectResponse(
                f"/users?err={_q('دسترسی پیام گروهی ندارید')}", status_code=303
            )

        form = await request.form()
        fk = normalize_users_filter(str(form.get("return_filter") or form.get("filter") or "all"))
        if fk == "all":
            return _redirect_list_form(
                form, err="برای پیام گروهی یک فیلتر (مثلاً نزدیک انقضا) انتخاب کنید"
            )
        body = str(form.get("body") or form.get("text") or "")

        # Every customer of this shop in the filter, judged by this shop's own services.
        targets = await bulk_message_targets(
            session, shop_id=scope, filter_key=fk, limit=MAX_BULK_RECIPIENTS
        )
        if not targets:
            return _redirect_list_form(form, err="گیرنده‌ای در این فیلتر نیست")
        try:
            stats = await bulk_staff_dm(
                session,
                targets,
                body,
                shop_id=resolve_shop_scope_id(staff),
                actor=actor_label_from_staff(staff),
                sender_tg=int(staff.get("telegram_id") or 0),
            )
            await session.commit()
        except ValueError as e:
            return _redirect_list_form(form, err=str(e))
        except Exception:
            return _redirect_list_form(form, err="ارسال گروهی ناموفق بود")
        return _redirect_list_form(
            form,
            ok=f"پیام گروهی: {stats['ok']} موفق، {stats['fail']} ناموفق از {stats['total']}",
        )

    @app.post("/users/{user_id}/services/{service_id}/renew")
    async def user_service_renew(
        user_id: int,
        service_id: int,
        request: Request,
        staff: dict = Depends(require_service_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.bot_user_admin import admin_renew_service, get_owned_service

        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded

        form = await request.form()
        try:
            reason = reason_from_form(form)
        except ReasonRequired as exc:
            return _redirect_user(user_id, err=str(exc))
        try:
            svc = await get_owned_service(
                session, bot_user_id=user_id, service_id=service_id,
                shop_id=resolve_shop_scope_id(staff),
            )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))

        from app.services.plans_catalog import get_owned_plan

        plan = None
        plan_raw = str(form.get("plan_id") or "").strip()
        if plan_raw.isdigit():
            plan = await get_owned_plan(session, int(plan_raw), staff)
            if plan is None or not plan.is_active:
                return _redirect_user(user_id, err="پلن یافت نشد")
        if plan is None and svc.plan_id:
            plan = await session.get(Plan, int(svc.plan_id))
        if plan is None:
            return _redirect_user(user_id, err="پلن تمدید را انتخاب کنید")

        target = NoticeTarget(int(user_id), int(loaded.telegram_id or 0), svc.shop_id, svc.pg_username or "")
        try:
            await admin_renew_service(
                session,
                svc,
                days=None,
                data_limit_gb=None,
                plan=plan,
                staff=staff,
            )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))
        except Exception as e:
            return _redirect_user(user_id, err=_op_err(e, prefix="تمدید ناموفق"))
        await log_reasoned_action(
            session, staff, action="service_renew", target_type="service", target_id=service_id, reason=reason
        )
        await notify_customers(session, [target], action="service_renew", reason=reason)
        return _redirect_user(user_id, ok=_renewed_text("", svc.pg_username))

    @app.post("/users/{user_id}/services/{service_id}/extend")
    async def user_service_extend(
        user_id: int,
        service_id: int,
        request: Request,
        staff: dict = Depends(require_service_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.bot_user_admin import admin_extend_service, get_owned_service

        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded

        form = await request.form()
        try:
            reason = reason_from_form(form)
        except ReasonRequired as exc:
            return _redirect_user(user_id, err=str(exc))
        try:
            svc = await get_owned_service(
                session, bot_user_id=user_id, service_id=service_id,
                shop_id=resolve_shop_scope_id(staff),
            )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))
        days_raw = str(form.get("extra_days") or "0").strip() or "0"
        gb_raw = str(form.get("extra_gb") or "0").strip() or "0"
        try:
            from app.services.numbers import parse_float, parse_int

            extra_days = parse_int(days_raw)
            extra_gb = parse_float(gb_raw)
        except ValueError:
            return _redirect_user(user_id, err="مقادیر تغییر مانده نامعتبر است")
        try:
            extra_days, extra_gb = signed_adjustment(
                str(form.get("mode") or "").strip() or None, days=extra_days, gb=extra_gb
            )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))
        target = NoticeTarget(int(user_id), int(loaded.telegram_id or 0), svc.shop_id, svc.pg_username or "")
        try:
            await admin_extend_service(
                session,
                svc,
                extra_days=extra_days,
                extra_gb=extra_gb,
                staff=staff,
            )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))
        except Exception as e:
            return _redirect_user(user_id, err=_op_err(e, prefix="تغییر مانده ناموفق"))
        await log_reasoned_action(
            session, staff, action="service_extend", target_type="service", target_id=service_id, reason=reason
        )
        await notify_customers(session, [target], action="service_extend", reason=reason)
        return _redirect_user(user_id, ok=f"مانده سرویس #{service_id} به‌روز شد")

    @app.post("/users/{user_id}/services/{service_id}/delete")
    async def user_service_delete(
        request: Request,
        user_id: int,
        service_id: int,
        staff: dict = Depends(require_service_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from app.services.bot_user_admin import admin_delete_service, get_owned_service

        loaded = await _require_scoped_user(session, staff, user_id)
        if isinstance(loaded, RedirectResponse):
            return loaded

        form = await request.form()
        try:
            reason = reason_from_form(form)
        except ReasonRequired as exc:
            return _redirect_user(user_id, err=str(exc))
        try:
            svc = await get_owned_service(
                session, bot_user_id=user_id, service_id=service_id,
                shop_id=resolve_shop_scope_id(staff),
            )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))

        from app.services.service_import import admin_delete_pg_flag, is_external_service

        delete_pg = admin_delete_pg_flag(svc, explicit=form.get("delete_pg") == "1")
        target = NoticeTarget(int(user_id), int(loaded.telegram_id or 0), svc.shop_id, svc.pg_username or "")
        try:
            info = await admin_delete_service(
                session, svc, delete_pg=delete_pg, staff=staff
            )
        except ValueError as e:
            return _redirect_user(user_id, err=str(e))
        except Exception as e:
            return _redirect_user(user_id, err=_op_err(e, prefix="حذف سرویس ناموفق"))
        await log_reasoned_action(
            session, staff, action="service_delete", target_type="service", target_id=service_id, reason=reason
        )
        detached_only = is_external_service(svc) and not delete_pg
        await notify_customers(
            session, [target], action="service_detach" if detached_only else "service_delete", reason=reason
        )
        if is_external_service(svc) and not delete_pg:
            return _redirect_user(user_id, ok=f"سرویس #{service_id} از لیست مشتری جدا شد؛ حساب پاسارگارد حفظ شد")
        note = " (پاسارگارد حذف شد)" if info.get("pg_deleted") else (
            " (پاسارگارد غیرفعال شد)" if info.get("pg_disabled") else ""
        )
        return _redirect_user(user_id, ok=f"سرویس #{service_id} حذف شد{note}")

    @app.get("/users/{user_id}/services/{service_id}/link")
    async def user_service_link(
        user_id: int,
        service_id: int,
        staff: dict = Depends(require_service_ops),
        session: AsyncSession = Depends(get_db),
    ):
        from fastapi.responses import JSONResponse

        from app.services.bot_user_admin import get_owned_service, service_snapshot

        user = await session.get(BotUser, int(user_id))
        if not user:
            return JSONResponse({"ok": False, "error": "کاربر یافت نشد"}, status_code=404)
        try:
            await assert_customer_in_staff_scope(session, staff, user)
        except ShopScopeError as e:
            return JSONResponse({"ok": False, "error": e.message}, status_code=403)

        try:
            svc = await get_owned_service(
                session, bot_user_id=user_id, service_id=service_id,
                shop_id=resolve_shop_scope_id(staff),
            )
            snap = await service_snapshot(session, svc)
            await session.commit()
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=404)
        url = snap.subscription_url
        if not url:
            return JSONResponse({"ok": False, "error": "لینک موجود نیست"}, status_code=404)
        return JSONResponse(
            {
                "ok": True,
                "url": url,
                "service_id": service_id,
                "username": (snap.pg or {}).get("username") or svc.pg_username,
            }
        )
