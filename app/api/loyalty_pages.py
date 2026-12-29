"""Web panel: the customer club, one page per part (``loyalty_sections``): overview, settings, rules, rewards,
wheel, tiers, referral texts and the points ledger."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    LoyaltyReward,
    LoyaltyTier,
    LuckyWheelPrize,
    PointsRule,
    PointsTransaction,
)
from app.services.db_safe import rollback_quiet
from app.services.formatting import customer_name
from app.services.loyalty_sections import (
    REFERRAL,
    REWARDS,
    RULES,
    SETTINGS,
    TIERS,
    WHEEL,
    WHEEL_SETTINGS,
    CLUB_PAGE_BY_TAB,
    club_page,
    can_edit_referral_text,
    legacy_club_href,
)
from app.services.loyalty import (
    EVENT_LABELS,
    REWARD_TYPE_LABELS,
    admin_adjust_points,
    ensure_loyalty_defaults,
    overview_metrics,
)
from app.services.lucky_wheel import (
    DEFAULT_SUBMENU_ORDER,
    PRIZE_TYPE_LABELS as WHEEL_PRIZE_TYPE_LABELS,
    SETTING_SUBMENU_ORDER,
    archive_prize,
    get_wheel_settings,
    list_active_pool,
    list_prizes,
    list_recent_spins,
    overview_wheel_metrics,
    parse_submenu_order,
    prize_in_scope,
    upsert_prize,
)
from app.services.loyalty_tier_counts import tier_counts, tier_medals
from app.services.lucky_wheel_config import (
    DEFAULT_GAP_UNIT,
    GAP_UNIT_LABELS,
    WheelSettingsForm,
    optional_cap,
    prize_chance_labels,
    spin_gap,
    wheel_segments,
    wheel_settings_values,
)
from app.services.lucky_wheel_positions import (
    end_sort_order,
    live_prizes_for_update,
    parse_position,
    place_prize,
    position_options,
    wheel_positions,
)
from app.services.lucky_wheel_settings import MAX_MIN_WALLET
from app.services.person_tags import tags_for_ids
from app.services.platform_identity import is_explicit_owner_staff
from app.services.prize_gifts import PRIZE_SERVICE, staff_prize_value
from app.services.gift_plans import gift_plan_choices
from app.services.shop_manual_adjust import ManualAdjustError, new_request_key, parse_request_key
from app.services.shop_membership import assert_customer_in_staff_scope
from app.services.shop_points_adjust import shop_points_form_context
from app.services.shop_scope import (
    ShopScopeError,
    resolve_shop_scope_id,
)
from app.services.users import get_setting_values, set_settings_bulk


def _shop_scope(staff: dict) -> int | None:
    """Platform admin → None (platform shop). Reseller → bot_user_id.

    Scopeless staff (pg_staff / broken reseller) raises — never platform fallthrough.
    """
    try:
        return resolve_shop_scope_id(staff)
    except ShopScopeError as e:
        raise ValueError(e.message) from e


def _rule_in_scope(rule: PointsRule, scope: int | None) -> bool:
    if scope is None:
        return rule.reseller_id is None
    return rule.reseller_id is not None and int(rule.reseller_id) == int(scope)


def _reward_in_scope(reward: LoyaltyReward, scope: int | None) -> bool:
    if scope is None:
        return reward.reseller_id is None
    return reward.reseller_id is not None and int(reward.reseller_id) == int(scope)


def _submenu_pool_context(order_csv: str) -> dict[str, object]:
    active = [p.strip() for p in str(order_csv or "").split(",") if p.strip()]
    # Keep only known keys, preserve order
    active = [k for k in active if k in DEFAULT_SUBMENU_ORDER]
    seen = set(active)
    pool = [k for k in DEFAULT_SUBMENU_ORDER if k not in seen]
    return {
        "loyalty_submenu_order": ",".join(active) if active else ",".join(DEFAULT_SUBMENU_ORDER),
        "loyalty_submenu_active": active or list(DEFAULT_SUBMENU_ORDER),
        "loyalty_submenu_pool": pool if active else [],
        "loyalty_submenu_default": DEFAULT_SUBMENU_ORDER,
    }


def _empty_wheel_context() -> dict:
    """Safe defaults when wheel tables/settings cannot be loaded."""
    order = ",".join(DEFAULT_SUBMENU_ORDER)
    ctx = {
        "wheel_metrics": {
            "wheel_enabled": False,
            "active_prizes": 0,
            "total_spins": 0,
            "spin_cost": 10,
        },
        "lucky_wheel_enabled": "0",
        "lucky_wheel_spin_cost_points": 10,
        "lucky_wheel_daily_limit": 3,
        "lucky_wheel_gap": spin_gap(0, 0),
        "wheel_gap_units": GAP_UNIT_LABELS,
        "lucky_wheel_free_spins_daily": 0,
        "lucky_wheel_min_wallet": 0,
        "lucky_wheel_max_min_wallet": MAX_MIN_WALLET,
        "wheel_prizes": [],
        "wheel_positions": {},
        "wheel_position_options": [],
        "wheel_new_position_options": [],
        "wheel_chances": {},
        "wheel_segments": [],
        "wheel_spins": [],
        "wheel_prize_type_labels": WHEEL_PRIZE_TYPE_LABELS,
    }
    ctx.update(_submenu_pool_context(order))
    return ctx


async def _wheel_panel_context(
    session: AsyncSession, *, reseller_id: int | None
) -> dict:
    """Context for loyalty.html + wheel modal. Fail-soft if migration pending."""
    import logging

    try:
        cfg = await get_wheel_settings(session, reseller_id=reseller_id)
        metrics = await overview_wheel_metrics(session, reseller_id=reseller_id)
        prizes = await list_prizes(
            session, reseller_id=reseller_id, include_archived=True
        )
        spin_rows = await list_recent_spins(session, reseller_id=reseller_id, limit=40)
        user_ids = {int(s.user_id) for s in spin_rows}
        users: dict[int, BotUser] = {}
        if user_ids:
            rows = (
                await session.execute(select(BotUser).where(BotUser.id.in_(user_ids)))
            ).scalars().all()
            users = {int(u.id): u for u in rows}
        spins = [
            {
                "id": s.id,
                "user_id": int(s.user_id),
                "user_label": customer_name(
                    users.get(int(s.user_id)), fallback_id=int(s.user_id)
                ),
                "prize_label_snapshot": s.prize_label_snapshot,
                "prize_type": s.prize_type,
                "cost_points": s.cost_points,
                "used_free_spin": bool(s.used_free_spin),
                "status": s.status,
            }
            for s in spin_rows
        ]
        pool = await list_active_pool(session, reseller_id=reseller_id)
        ctx = {
            "wheel_metrics": metrics,
            "lucky_wheel_enabled": "1" if cfg["enabled"] else "0",
            "lucky_wheel_spin_cost_points": int(cfg["spin_cost"]),
            "lucky_wheel_daily_limit": int(cfg["daily_limit"]),
            "lucky_wheel_gap": spin_gap(int(cfg["cooldown_seconds"]), int(cfg["interval_days"])),
            "wheel_gap_units": GAP_UNIT_LABELS,
            "lucky_wheel_free_spins_daily": int(cfg["free_spins_daily"]),
            "lucky_wheel_min_wallet": int(cfg["min_wallet"]),
            "lucky_wheel_max_min_wallet": MAX_MIN_WALLET,
            "wheel_prizes": prizes,
            "wheel_positions": wheel_positions(prizes),
            "wheel_position_options": position_options(prizes, for_new=False),
            "wheel_new_position_options": position_options(prizes, for_new=True),
            # What each weight means: the prize's share of the pool the wheel draws from now.
            "wheel_chances": prize_chance_labels(pool),
            "wheel_segments": wheel_segments(pool),
            "wheel_spins": spins,
            "wheel_prize_type_labels": WHEEL_PRIZE_TYPE_LABELS,
        }
        ctx.update(_submenu_pool_context(",".join(cfg["submenu_order"])))
        return ctx
    except Exception:
        logging.getLogger(__name__).exception(
            "loyalty wheel context failed (migration pending?)"
        )
        return _empty_wheel_context()


_FLASH_PARAMS = ("saved", "ok", "msg", "err")


def _with_flash(href: str, request: Request) -> str:
    """``href`` with the flash of the old link it replaces, so a save redirected through it still says so."""
    kept = [(k, request.query_params[k]) for k in _FLASH_PARAMS if request.query_params.get(k)]
    return href + "".join(f"&{k}={quote(v)}" for k, v in kept)


def _club_redirect(tab: str, *, err: str | None = None, saved: bool = False) -> RedirectResponse:
    """Back to one club page after a save, with its flash."""
    href = CLUB_PAGE_BY_TAB[tab].href
    if saved:
        href += "&saved=1"
    if err:
        href += f"&err={quote(err)}"
    return RedirectResponse(href, status_code=303)


def _wheel_redirect(err: str | None = None, *, saved: bool = False) -> RedirectResponse:
    return _club_redirect(WHEEL, err=err, saved=saved)


def register_loyalty_pages(app, *, render, require_perm, require_admin, get_db):
    require_loyalty = require_perm("loyalty")

    @app.get("/loyalty", response_class=HTMLResponse)
    async def loyalty_overview(
        request: Request,
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        tab: str = "overview",
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        await ensure_loyalty_defaults(session, reseller_id=scope)
        metrics = await overview_metrics(session, reseller_id=scope)
        if scope is None:
            rules_q = select(PointsRule).where(PointsRule.reseller_id.is_(None))
            rewards_q = select(LoyaltyReward).where(LoyaltyReward.reseller_id.is_(None))
        else:
            rules_q = select(PointsRule).where(PointsRule.reseller_id == int(scope))
            rewards_q = select(LoyaltyReward).where(LoyaltyReward.reseller_id == int(scope))
        rules = list(
            (
                await session.execute(
                    rules_q.order_by(PointsRule.sort_order.asc(), PointsRule.id.asc())
                )
            ).scalars().all()
        )
        rewards = list(
            (
                await session.execute(
                    rewards_q.order_by(LoyaltyReward.sort_order.asc(), LoyaltyReward.id.asc())
                )
            ).scalars().all()
        )
        tiers = list(
            (
                await session.execute(
                    select(LoyaltyTier).order_by(LoyaltyTier.sort_order.asc(), LoyaltyTier.id.asc())
                )
            ).scalars().all()
        )
        txs_q = (
            select(PointsTransaction, BotUser)
            .join(BotUser, BotUser.id == PointsTransaction.user_id)
            .order_by(PointsTransaction.id.desc())
            .limit(50)
        )
        # The entry's own purse decides the shop, not the customer's attribution.
        if scope is not None:
            txs_q = txs_q.where(PointsTransaction.reseller_id == int(scope))
        else:
            txs_q = txs_q.where(PointsTransaction.reseller_id.is_(None))
        txs = [
            {
                "id": tx.id,
                "user_id": tx.user_id,
                "user_label": customer_name(user, fallback_id=tx.user_id),
                "amount": tx.amount,
                "balance_after": tx.balance_after,
                "description": tx.description,
                "created_at": tx.created_at,
            }
            for tx, user in (await session.execute(txs_q)).all()
        ]
        club = await get_setting_values(
            session, {"loyalty_enabled": "1", "points_to_wallet_rate": "100"}, reseller_id=scope
        )
        legacy = legacy_club_href(request.query_params.get("settings"))
        if legacy is not None:
            return RedirectResponse(_with_flash(legacy, request), status_code=303)
        page = club_page(tab, staff)

        from app.services.users import SETTING_GROUPS, TAB_SETTING_GROUPS, get_all_settings

        values = await get_all_settings(session, reseller_id=scope)
        ref_names = (TAB_SETTING_GROUPS.get("loyalty") or []) if can_edit_referral_text(staff) else []
        next_referral = quote(CLUB_PAGE_BY_TAB[REFERRAL].href)
        if staff.get("role") == "admin":
            referral_text_action = f"/settings?tab=loyalty&next={next_referral}"
        elif ref_names:
            referral_text_action = f"/shop-settings?tab=loyalty&next={next_referral}"
        else:
            referral_text_action = ""

        flash_ok = None
        if request.query_params.get("saved"):
            flash_ok = request.query_params.get("msg") or "ذخیره شد."
        elif request.query_params.get("ok"):
            flash_ok = request.query_params.get("ok")

        wheel_ctx = await _wheel_panel_context(session, reseller_id=scope)

        shown = [*metrics.get("top_referrers", []), *txs, *wheel_ctx["wheel_spins"]]
        return render(
            request,
            "loyalty.html",
            {
                "staff": staff,
                "person_tags": await tags_for_ids(session, staff, [row["user_id"] for row in shown]),
                "tab": page.tab,
                "club_page": page,
                "metrics": metrics,
                "rules": rules,
                "rewards": rewards,
                "tiers": tiers,
                "tier_medals": tier_medals(tiers, await tier_counts(session, tiers, shop_id=scope)) if page.tab == "tiers" else [],
                "txs": txs,
                "event_labels": EVENT_LABELS,
                "reward_type_labels": REWARD_TYPE_LABELS,
                "service_prize_type": PRIZE_SERVICE,
                "gift_plans": await gift_plan_choices(session, scope),
                "loyalty_enabled": club["loyalty_enabled"],
                "wallet_rate": club["points_to_wallet_rate"],
                "is_platform_admin": staff.get("role") == "admin",
                "can_adjust_platform_points": is_explicit_owner_staff(staff),
                "owner_points_nonce": new_request_key(),
                **shop_points_form_context(staff),
                "flash_ok": flash_ok,
                "flash_err": request.query_params.get("err"),
                "flash_msg": request.query_params.get("msg"),
                "values": values,
                "referral_tab_groups": ref_names,
                "referral_groups": {
                    n: SETTING_GROUPS[n] for n in ref_names if n in SETTING_GROUPS
                },
                "referral_text_action": referral_text_action,
                **wheel_ctx,
            },
        )

    @app.post("/loyalty/settings")
    async def loyalty_settings_save(
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        loyalty_enabled: str = Form("0"),
        points_to_wallet_rate: str = Form("100"),
        loyalty_submenu_order: str | None = Form(None),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        enabled = "1" if str(loyalty_enabled) in {"1", "on", "true", "yes"} else "0"
        try:
            rate = int(str(points_to_wallet_rate).replace(",", "").strip() or "0")
            if rate < 0:
                raise ValueError("نرخ نامعتبر")
        except ValueError:
            return _club_redirect(SETTINGS, err="نرخ تبدیل نامعتبر است")
        values = {"loyalty_enabled": enabled, "points_to_wallet_rate": str(rate)}
        if loyalty_submenu_order is not None:
            # Respect intentional omissions from the list (no forced re-inject); a form without it keeps the order.
            values[SETTING_SUBMENU_ORDER] = ",".join(parse_submenu_order(loyalty_submenu_order, fill_missing=False))
        await set_settings_bulk(session, values, reseller_id=scope)
        return _club_redirect(SETTINGS, saved=True)

    @app.post("/loyalty/rules/{rule_id}/save")
    async def loyalty_rule_save(
        rule_id: int,
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        name: str = Form(...),
        amount: int = Form(0),
        amount_mode: str = Form("fixed"),
        enabled: str = Form("0"),
        first_time_only: str = Form("0"),
        min_purchase_toman: int = Form(0),
        min_purchase_gb: int = Form(0),
        max_reward: str = Form(""),
        cooldown_hours: int = Form(0),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        rule = await session.get(PointsRule, rule_id)
        if not rule or not _rule_in_scope(rule, scope):
            return _club_redirect(RULES, err="قانون پیدا نشد")
        rule.name = (name or rule.name).strip()[:128]
        rule.amount = max(0, int(amount))
        rule.amount_mode = amount_mode if amount_mode in {"fixed", "per_gb"} else "fixed"
        rule.enabled = str(enabled) in {"1", "on", "true", "yes"}
        rule.first_time_only = str(first_time_only) in {"1", "on", "true", "yes"}
        rule.min_purchase_toman = max(0, int(min_purchase_toman))
        rule.min_purchase_gb = max(0, int(min_purchase_gb))
        rule.cooldown_hours = max(0, int(cooldown_hours))
        mr = str(max_reward or "").strip()
        rule.max_reward = int(mr) if mr.isdigit() else None
        await session.commit()
        return _club_redirect(RULES, saved=True)

    @app.post("/loyalty/rules/{rule_id}/toggle")
    async def loyalty_rule_toggle(
        rule_id: int,
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        rule = await session.get(PointsRule, rule_id)
        if rule and _rule_in_scope(rule, scope):
            rule.enabled = not bool(rule.enabled)
            await session.commit()
        return _club_redirect(RULES, saved=True)

    @app.post("/loyalty/rewards/create")
    async def loyalty_reward_create(
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        name: str = Form(...),
        description: str = Form(""),
        reward_type: str = Form(...),
        reward_value: int = Form(0),
        points_cost: int = Form(...),
        sort_order: int = Form(100),
        min_purchase_toman: int = Form(0),
        max_discount_toman: str = Form(""),
        expires_days: str = Form(""),
        gift_plan_id: str = Form(""),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        if reward_type not in REWARD_TYPE_LABELS:
            return _club_redirect(REWARDS, err="نوع جایزه نامعتبر")
        try:
            reward_value = await staff_prize_value(
                session, shop_id=scope, prize_type=reward_type, value=int(reward_value), plan_field=gift_plan_id,
            )
        except ValueError as exc:
            return _club_redirect(REWARDS, err=str(exc))
        if int(reward_value) <= 0 or int(points_cost) <= 0:
            return _club_redirect(REWARDS, err="مقدار و هزینه باید مثبت باشند")
        if reward_type == "discount_percent" and int(reward_value) > 100:
            return _club_redirect(REWARDS, err="درصد تخفیف حداکثر ۱۰۰ است")
        mx = str(max_discount_toman or "").strip()
        ex = str(expires_days or "").strip()
        session.add(
            LoyaltyReward(
                name=(name or "").strip()[:128] or "جایزه",
                description=(description or "").strip() or None,
                reward_type=reward_type,
                reward_value=int(reward_value),
                points_cost=int(points_cost),
                enabled=True,
                archived=False,
                sort_order=int(sort_order),
                reseller_id=scope,
                min_purchase_toman=max(0, int(min_purchase_toman or 0))
                if reward_type == "discount_percent"
                else 0,
                max_discount_toman=int(mx) if mx.isdigit() and reward_type == "discount_percent" else None,
                expires_days=int(ex) if ex.isdigit() and reward_type == "discount_percent" else None,
            )
        )
        await session.commit()
        return _club_redirect(REWARDS, saved=True)

    @app.post("/loyalty/rewards/{reward_id}/save")
    async def loyalty_reward_save(
        reward_id: int,
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        name: str = Form(...),
        description: str = Form(""),
        reward_value: int = Form(...),
        points_cost: int = Form(...),
        sort_order: int = Form(100),
        enabled: str = Form("0"),
        max_redemptions_global: str = Form(""),
        max_redemptions_per_user: str = Form(""),
        min_purchase_toman: int = Form(0),
        max_discount_toman: str = Form(""),
        expires_days: str = Form(""),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        reward = await session.get(LoyaltyReward, reward_id)
        if not reward or not _reward_in_scope(reward, scope):
            return _club_redirect(REWARDS, err="جایزه پیدا نشد")
        try:
            reward_value = await staff_prize_value(
                session, shop_id=scope, prize_type=reward.reward_type, value=int(reward_value),
            )
        except ValueError as exc:
            return _club_redirect(REWARDS, err=str(exc))
        reward.name = (name or reward.name).strip()[:128]
        reward.description = (description or "").strip() or None
        reward.reward_value = max(1, int(reward_value))
        if reward.reward_type == "discount_percent":
            reward.reward_value = min(100, reward.reward_value)
        reward.points_cost = max(1, int(points_cost))
        reward.sort_order = int(sort_order)
        reward.enabled = str(enabled) in {"1", "on", "true", "yes"}
        g = str(max_redemptions_global or "").strip()
        u = str(max_redemptions_per_user or "").strip()
        reward.max_redemptions_global = int(g) if g.isdigit() else None
        reward.max_redemptions_per_user = int(u) if u.isdigit() else None
        if reward.reward_type == "discount_percent":
            reward.min_purchase_toman = max(0, int(min_purchase_toman or 0))
            mx = str(max_discount_toman or "").strip()
            ex = str(expires_days or "").strip()
            reward.max_discount_toman = int(mx) if mx.isdigit() else None
            reward.expires_days = int(ex) if ex.isdigit() else None
        await session.commit()
        return _club_redirect(REWARDS, saved=True)

    @app.post("/loyalty/rewards/{reward_id}/archive")
    async def loyalty_reward_archive(
        reward_id: int,
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        reward = await session.get(LoyaltyReward, reward_id)
        if reward and _reward_in_scope(reward, scope):
            reward.archived = True
            reward.enabled = False
            await session.commit()
        return _club_redirect(REWARDS, saved=True)

    @app.post("/loyalty/tiers/{tier_id}/save")
    async def loyalty_tier_save(
        tier_id: int,
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
        name: str = Form(...),
        min_points: int = Form(0),
        max_points: str = Form(""),
        multiplier_bps: int = Form(10000),
        enabled: str = Form("0"),
    ):
        # Tiers are platform-global — admin only (no reseller mutation).
        tier = await session.get(LoyaltyTier, tier_id)
        if not tier:
            return _club_redirect(TIERS, err="سطح پیدا نشد")
        tier.name = (name or tier.name).strip()[:64]
        tier.min_points = max(0, int(min_points))
        mx = str(max_points or "").strip()
        tier.max_points = int(mx) if mx.isdigit() else None
        tier.multiplier_bps = max(0, int(multiplier_bps))
        tier.enabled = str(enabled) in {"1", "on", "true", "yes"}
        await session.commit()
        return _club_redirect(TIERS, saved=True)

    @app.post("/loyalty/adjust")
    async def loyalty_adjust(
        staff: dict = Depends(require_admin),
        session: AsyncSession = Depends(get_db),
        user_id: int = Form(...),
        delta: int = Form(...),
        reason: str = Form(...),
        nonce: str = Form(""),
    ):
        try:
            request_key = parse_request_key(nonce)
        except ManualAdjustError as e:
            return RedirectResponse(f"/loyalty?tab=transactions&err={quote(str(e))}", status_code=303)
        user = await session.get(BotUser, int(user_id))
        if not user:
            return RedirectResponse(
                f"/loyalty?tab=transactions&err={quote('کاربر پیدا نشد')}", status_code=303
            )
        try:
            await assert_customer_in_staff_scope(session, staff, user)
        except ShopScopeError as e:
            return RedirectResponse(
                f"/loyalty?tab=transactions&err={quote(e.message)}", status_code=303
            )
        admin_id = str(staff.get("username") or staff.get("telegram_id") or staff.get("id") or "admin")
        shop_id = _shop_scope(staff)
        try:
            change = await admin_adjust_points(
                session,
                user,
                int(delta),
                reason=reason,
                admin_identity=admin_id,
                shop_id=shop_id,
                request_key=request_key,
            )
        except ValueError as e:
            return RedirectResponse(
                f"/loyalty?tab=transactions&err={quote(str(e)[:200])}", status_code=303
            )
        from app.services.manual_adjust_notices import schedule_points_notice

        schedule_points_notice(
            user_id=int(user.id),
            mode="credit" if int(delta) > 0 else "debit",
            points=abs(int(delta)),
            balance=int(change.tx.balance_after),
            shop_id=shop_id,
            replayed=change.replayed,
        )
        return RedirectResponse(
            f"/loyalty?tab=transactions&saved=1&msg={quote('تعدیل ثبت شد')}",
            status_code=303,
        )

    @app.post("/loyalty/wheel/settings")
    async def loyalty_wheel_settings_save(
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        lucky_wheel_enabled: str = Form("0"),
        lucky_wheel_spin_cost_points: str = Form("10"),
        lucky_wheel_daily_limit: str = Form("3"),
        lucky_wheel_gap_value: str = Form("0"),
        lucky_wheel_gap_unit: str = Form(DEFAULT_GAP_UNIT),
        lucky_wheel_free_spins_daily: str = Form("0"),
        lucky_wheel_min_wallet: str = Form("0"),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        form = WheelSettingsForm(
            enabled=lucky_wheel_enabled, spin_cost=lucky_wheel_spin_cost_points, daily_limit=lucky_wheel_daily_limit,
            gap_value=lucky_wheel_gap_value, gap_unit=lucky_wheel_gap_unit,
            free_spins_daily=lucky_wheel_free_spins_daily, min_wallet=lucky_wheel_min_wallet,
        )
        try:
            values = wheel_settings_values(form)
        except ValueError as exc:
            return _club_redirect(WHEEL_SETTINGS, err=str(exc)[:200])
        await set_settings_bulk(session, values, reseller_id=scope)
        return _club_redirect(WHEEL_SETTINGS, saved=True)

    @app.post("/loyalty/wheel/prizes/create")
    async def loyalty_wheel_prize_create(
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        label: str = Form(...),
        prize_type: str = Form(...),
        prize_value: int = Form(0),
        weight: int = Form(10),
        position: str = Form(""),
        min_purchase_toman: int = Form(0),
        max_discount_toman: str = Form(""),
        expires_days: str = Form(""),
        gift_plan_id: str = Form(""),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        mx = str(max_discount_toman or "").strip()
        ex = str(expires_days or "").strip()
        try:
            value = await staff_prize_value(
                session, shop_id=scope, prize_type=prize_type, value=int(prize_value), plan_field=gift_plan_id,
            )
            live = await live_prizes_for_update(session, reseller_id=scope)
            slot = parse_position(position, count=len(live) + 1)
            prize = await upsert_prize(
                session,
                reseller_id=scope,
                label=label,
                prize_type=prize_type,
                prize_value=value,
                weight=int(weight),
                sort_order=end_sort_order(live),
                enabled=True,
                min_purchase_toman=max(0, int(min_purchase_toman or 0)),
                max_discount_toman=int(mx) if mx.isdigit() else None,
                expires_days=int(ex) if ex.isdigit() else None,
                commit=False,
            )
            await place_prize(session, reseller_id=scope, prize_id=int(prize.id), position=slot)
            await session.commit()
        except ValueError as e:
            await rollback_quiet(session)
            return _wheel_redirect(str(e)[:200])
        return _wheel_redirect(saved=True)

    @app.post("/loyalty/wheel/prizes/{prize_id}/save")
    async def loyalty_wheel_prize_save(
        prize_id: int,
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
        label: str = Form(...),
        prize_value: int = Form(0),
        weight: int = Form(1),
        position: str = Form(""),
        enabled: str = Form("0"),
        max_wins_global: str = Form(""),
        max_wins_per_user: str = Form(""),
        min_purchase_toman: int = Form(0),
        max_discount_toman: str = Form(""),
        expires_days: str = Form(""),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        prize = await session.get(LuckyWheelPrize, int(prize_id))
        if not prize or not prize_in_scope(prize, scope):
            return _wheel_redirect("جایزه پیدا نشد")
        mx = str(max_discount_toman or "").strip()
        ex = str(expires_days or "").strip()
        try:
            global_cap = optional_cap(max_wins_global, label="سقف کل برد")
            user_cap = optional_cap(max_wins_per_user, label="سقف برد هر مشتری")
            live = await live_prizes_for_update(session, reseller_id=scope)
            slot = parse_position(position, count=len(live))
            await upsert_prize(
                session,
                reseller_id=scope,
                prize_id=int(prize_id),
                label=label,
                prize_type=prize.prize_type,
                prize_value=int(prize_value),
                weight=int(weight),
                sort_order=int(prize.sort_order or 0),
                enabled=str(enabled) in {"1", "on", "true", "yes"},
                max_wins_global=global_cap,
                max_wins_per_user=user_cap,
                min_purchase_toman=max(0, int(min_purchase_toman or 0)),
                max_discount_toman=int(mx) if mx.isdigit() else None,
                expires_days=int(ex) if ex.isdigit() else None,
                commit=False,
            )
            await place_prize(session, reseller_id=scope, prize_id=int(prize_id), position=slot)
            await session.commit()
        except ValueError as e:
            await rollback_quiet(session)
            return _wheel_redirect(str(e)[:200])
        return _wheel_redirect(saved=True)

    @app.post("/loyalty/wheel/prizes/{prize_id}/archive")
    async def loyalty_wheel_prize_archive(
        prize_id: int,
        staff: dict = Depends(require_loyalty),
        session: AsyncSession = Depends(get_db),
    ):
        try:
            scope = _shop_scope(staff)
        except ValueError:
            return RedirectResponse("/home", status_code=303)
        ok = await archive_prize(session, int(prize_id), reseller_id=scope)
        if not ok:
            return _wheel_redirect("جایزه پیدا نشد")
        return _wheel_redirect(saved=True)

