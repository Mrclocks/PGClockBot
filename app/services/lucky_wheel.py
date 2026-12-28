"""Lucky Wheel (چرخ شانس) — shared bot + web engine.

Security invariants:
- Server-side weighted RNG only (never trust client prize ids for wins)
- Tenant isolation by reseller_id (platform NULL vs shop)
- Idempotent spins via unique idempotency_key
- Gated by loyalty_enabled AND lucky_wheel_enabled (fail closed)
- Empty prize pool fails closed
"""

from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    LuckyWheelPrize,
    LuckyWheelSpin,
    LuckyWheelUserState,
)
from app.services.loyalty import (
    credit_points,
    debit_points,
    issue_discount_entitlement,
    loyalty_enabled,
    points_balance,
)
from app.config import get_settings
from app.services.db_safe import rollback_and_reload
from app.services.formatting import format_toman, format_uptime
from app.services.lucky_wheel_settings import (
    MAX_COOLDOWN,
    MAX_DAILY_LIMIT,
    MAX_FREE_SPINS_DAILY,
    MAX_INTERVAL_DAYS,
    MAX_MIN_WALLET,
    MAX_SPIN_COST,
    SETTING_COOLDOWN,
    SETTING_DAILY_LIMIT,
    SETTING_FREE_SPINS_DAILY,
    SETTING_INTERVAL_DAYS,
    SETTING_MIN_WALLET,
    SETTING_SPIN_COST,
    SETTING_WHEEL_ENABLED,
)
from app.services.gift_plans import givable_plan_ids
from app.services.prize_gifts import (
    PRIZE_SERVICE,
    PRIZE_SERVICE_LABEL,
    checked_prize_value,
    is_prize_gift,
    issue_prize_gift,
)
from app.services.reward_grants import SOURCE_WHEEL
from app.services.users import current_shop_reseller_id
from app.services.wallet import credit_wallet, get_wallet_balance

logger = logging.getLogger(__name__)

SETTING_SUBMENU_ORDER = "loyalty_submenu_order"
PRIZE_FREE_SPIN = "free_spin"
# Won bonus spins a customer can hold at once; more wins add nothing until some are spent.
MAX_BONUS_SPINS = 50

PRIZE_TYPE_LABELS: dict[str, str] = {
    "none": "بدون جایزه",
    "points": "امتیاز",
    "traffic_gb": "ترافیک (گیگ)",
    "time_days": "زمان (روز)",
    "wallet_credit": "اعتبار کیف پول",
    "discount_percent": "تخفیف درصدی",
    PRIZE_FREE_SPIN: "چرخش رایگان",
    PRIZE_SERVICE: PRIZE_SERVICE_LABEL,
}

DEFAULT_SUBMENU_ORDER = [
    "loy_referral",
    "loy_points",
    "loy_rewards",
    "loy_wheel",
    "loy_history",
]

MAX_WEIGHT = 10_000
MAX_PRIZE_VALUE = 1_000_000
SECONDS_PER_DAY = 86_400
MAX_LABEL_LEN = 128

RandomFn = Callable[[int], int]


@dataclass(frozen=True)
class SpinResult:
    spin: LuckyWheelSpin
    prize_type: str
    prize_value: int
    prize_label: str
    cost_points: int
    used_free_spin: bool
    replayed: bool = False
    discount_code: str | None = None
    gift_id: int | None = None  # a volume or days prize, waiting in «هدیه‌های من»
    prize_id: int | None = None  # the drawn prize, copied so it outlives the session


@dataclass(frozen=True)
class WheelStatus:
    enabled: bool
    spin_cost: int
    daily_limit: int
    cooldown_seconds: int
    interval_days: int
    free_spins_daily: int
    free_spins_left: int
    spins_today: int
    cooldown_remaining: int
    points_balance: int
    can_spin: bool
    block_reason: str | None
    min_wallet: int = 0
    wallet_balance: int = 0
    # Won on the wheel; included in ``free_spins_left`` and usable past the wait and the daily cap.
    bonus_spins_left: int = 0


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_day(now: datetime | None = None) -> str:
    return (now or _utc_now()).strftime("%Y-%m-%d")


def spin_wait_seconds(cfg: dict[str, Any]) -> int:
    """The gap required after a spin: the longer of the seconds cooldown and the day interval."""
    return max(int(cfg["cooldown_seconds"]), int(cfg["interval_days"]) * SECONDS_PER_DAY)


def spin_wait_remaining(cfg: dict[str, Any], last_spin_at: datetime | None, *, now: datetime) -> int:
    """Seconds this customer must still wait before the next spin (0 = may spin now)."""
    wait = spin_wait_seconds(cfg)
    if wait <= 0 or last_spin_at is None:
        return 0
    last = last_spin_at if last_spin_at.tzinfo else last_spin_at.replace(tzinfo=timezone.utc)
    return max(0, wait - int((now - last).total_seconds()))


def spin_wait_message(remaining_seconds: int) -> str:
    return f"تا چرخش بعدی {format_uptime(remaining_seconds)} مانده است"


def clamp_int(value: Any, *, lo: int, hi: int, default: int) -> int:
    try:
        n = int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def parse_submenu_order(raw: str | None, *, fill_missing: bool = True) -> list[str]:
    """Parse loyalty submenu CSV.

    ``fill_missing=True`` (default): append any missing catalog keys — used for
    legacy callers. ``fill_missing=False``: keep only listed keys so the panel
    can hide items (empty/invalid CSV falls back to the full default order).
    """
    allowed = set(DEFAULT_SUBMENU_ORDER)
    parts = [p.strip() for p in str(raw or "").split(",") if p.strip()]
    out: list[str] = []
    for p in parts:
        if p in allowed and p not in out:
            out.append(p)
    if not out:
        return list(DEFAULT_SUBMENU_ORDER)
    if fill_missing:
        for p in DEFAULT_SUBMENU_ORDER:
            if p not in out:
                out.append(p)
    return out


_WHEEL_SETTING_DEFAULTS = {
    SETTING_WHEEL_ENABLED: "0", SETTING_SPIN_COST: "10", SETTING_DAILY_LIMIT: "3", SETTING_COOLDOWN: "0",
    SETTING_INTERVAL_DAYS: "0", SETTING_FREE_SPINS_DAILY: "0", SETTING_MIN_WALLET: "0",
    SETTING_SUBMENU_ORDER: ",".join(DEFAULT_SUBMENU_ORDER),
}


async def get_wheel_settings(
    session: AsyncSession, *, reseller_id: int | None
) -> dict[str, Any]:
    from app.services.users import get_setting_values, on

    raw = await get_setting_values(session, _WHEEL_SETTING_DEFAULTS, reseller_id=reseller_id)

    def number(key: str, highest: int) -> int:
        return clamp_int(raw[key], lo=0, hi=highest, default=int(_WHEEL_SETTING_DEFAULTS[key]))

    return {
        "enabled": on(raw[SETTING_WHEEL_ENABLED]),
        "spin_cost": number(SETTING_SPIN_COST, MAX_SPIN_COST),
        "daily_limit": number(SETTING_DAILY_LIMIT, MAX_DAILY_LIMIT),
        "cooldown_seconds": number(SETTING_COOLDOWN, MAX_COOLDOWN),
        "interval_days": number(SETTING_INTERVAL_DAYS, MAX_INTERVAL_DAYS),
        "free_spins_daily": number(SETTING_FREE_SPINS_DAILY, MAX_FREE_SPINS_DAILY),
        "min_wallet": number(SETTING_MIN_WALLET, MAX_MIN_WALLET),
        "submenu_order": parse_submenu_order(raw[SETTING_SUBMENU_ORDER], fill_missing=False),
    }


async def wheel_feature_enabled(
    session: AsyncSession, *, reseller_id: int | None
) -> bool:
    if not await loyalty_enabled(session, reseller_id=reseller_id):
        return False
    cfg = await get_wheel_settings(session, reseller_id=reseller_id)
    return bool(cfg["enabled"])


def prize_in_scope(prize: LuckyWheelPrize, scope: int | None) -> bool:
    if scope is None:
        return prize.reseller_id is None
    return prize.reseller_id is not None and int(prize.reseller_id) == int(scope)


def shop_prize_scope(_user: BotUser | None = None) -> int | None:
    """Prizes, settings and spins belong to the shop of the bot in use, not the customer's attribution."""
    rid = current_shop_reseller_id()
    return int(rid) if rid else None


async def list_prizes(
    session: AsyncSession,
    *,
    reseller_id: int | None,
    include_archived: bool = False,
) -> list[LuckyWheelPrize]:
    q: Select = select(LuckyWheelPrize)
    if reseller_id is None:
        q = q.where(LuckyWheelPrize.reseller_id.is_(None))
    else:
        q = q.where(LuckyWheelPrize.reseller_id == int(reseller_id))
    if not include_archived:
        q = q.where(LuckyWheelPrize.archived.is_(False))
    q = q.order_by(LuckyWheelPrize.sort_order.asc(), LuckyWheelPrize.id.asc())
    return list((await session.execute(q)).scalars().all())


async def list_active_pool(
    session: AsyncSession, *, reseller_id: int | None
) -> list[LuckyWheelPrize]:
    rows = await list_prizes(session, reseller_id=reseller_id, include_archived=False)
    pool: list[LuckyWheelPrize] = []
    for p in rows:
        if not p.enabled or int(p.weight or 0) <= 0:
            continue
        if p.max_wins_global is not None and int(p.win_count or 0) >= int(p.max_wins_global):
            continue
        pool.append(p)
    return await _without_ungivable_services(session, reseller_id, pool)


async def _without_ungivable_services(
    session: AsyncSession, shop_id: int | None, pool: list[LuckyWheelPrize]
) -> list[LuckyWheelPrize]:
    """Leave out service prizes whose plan was disabled or removed since setup, so a spin never lands on one."""
    wanted = {int(p.prize_value or 0) for p in pool if p.prize_type == PRIZE_SERVICE}
    givable = await givable_plan_ids(session, shop_id, wanted)
    return [p for p in pool if p.prize_type != PRIZE_SERVICE or int(p.prize_value or 0) in givable]


def validate_prize_fields(
    *,
    label: str,
    prize_type: str,
    prize_value: int,
    weight: int,
) -> tuple[str, str, int, int]:
    if prize_type not in PRIZE_TYPE_LABELS:
        raise ValueError("نوع جایزه نامعتبر است")
    clean_label = (label or "").strip()[:MAX_LABEL_LEN] or "جایزه"
    w = clamp_int(weight, lo=1, hi=MAX_WEIGHT, default=1)
    val = clamp_int(prize_value, lo=0, hi=MAX_PRIZE_VALUE, default=0)
    if prize_type == "none":
        val = 0
    elif prize_type == "discount_percent":
        if val <= 0 or val > 100:
            raise ValueError("درصد تخفیف باید بین ۱ تا ۱۰۰ باشد")
    elif prize_type == PRIZE_FREE_SPIN:
        if val <= 0:
            val = 1
        val = min(val, MAX_FREE_SPINS_DAILY)
    elif prize_type in {"points", "traffic_gb", "time_days", "wallet_credit", PRIZE_SERVICE}:
        if val <= 0:
            raise ValueError("مقدار جایزه باید مثبت باشد")
    return clean_label, prize_type, val, w


async def upsert_prize(
    session: AsyncSession,
    *,
    reseller_id: int | None,
    prize_id: int | None = None,
    label: str,
    prize_type: str,
    prize_value: int,
    weight: int = 1,
    sort_order: int = 0,
    enabled: bool = True,
    max_wins_global: int | None = None,
    max_wins_per_user: int | None = None,
    min_purchase_toman: int = 0,
    max_discount_toman: int | None = None,
    expires_days: int | None = None,
    commit: bool = True,
) -> LuckyWheelPrize:
    clean_label, ptype, val, w = validate_prize_fields(
        label=label, prize_type=prize_type, prize_value=prize_value, weight=weight
    )
    val = await checked_prize_value(session, shop_id=reseller_id, prize_type=ptype, value=val)
    prize: LuckyWheelPrize | None = None
    if prize_id is not None:
        prize = await session.get(LuckyWheelPrize, int(prize_id))
        if not prize or not prize_in_scope(prize, reseller_id):
            raise ValueError("جایزه پیدا نشد")
        if prize.prize_type != ptype:
            raise ValueError("تغییر نوع جایزه مجاز نیست")
    else:
        prize = LuckyWheelPrize(reseller_id=reseller_id, prize_type=ptype)
        session.add(prize)

    prize.label = clean_label
    prize.prize_value = val
    prize.weight = w
    prize.sort_order = int(sort_order)
    prize.enabled = bool(enabled)
    prize.max_wins_global = max_wins_global
    prize.max_wins_per_user = max_wins_per_user
    if ptype == "discount_percent":
        prize.min_purchase_toman = max(0, int(min_purchase_toman or 0))
        prize.max_discount_toman = max_discount_toman
        prize.expires_days = expires_days
    else:
        prize.min_purchase_toman = 0
        prize.max_discount_toman = None
        prize.expires_days = None
    if commit:
        await session.commit()
        await session.refresh(prize)
    else:
        await session.flush()
    return prize


async def archive_prize(
    session: AsyncSession,
    prize_id: int,
    *,
    reseller_id: int | None,
) -> bool:
    prize = await session.get(LuckyWheelPrize, int(prize_id))
    if not prize or not prize_in_scope(prize, reseller_id):
        return False
    prize.archived = True
    prize.enabled = False
    await session.commit()
    return True


def weighted_draw(
    prizes: list[LuckyWheelPrize], *, random_fn: RandomFn | None = None
) -> LuckyWheelPrize:
    """Server-side weighted choice. random_fn(n) → [0, n)."""
    eligible = [p for p in prizes if int(p.weight or 0) > 0]
    if not eligible:
        raise ValueError("استخر جوایز خالی است")
    total = sum(int(p.weight) for p in eligible)
    if total <= 0:
        raise ValueError("استخر جوایز خالی است")
    pick = int(random_fn(total) if random_fn else secrets.randbelow(total))
    if pick < 0 or pick >= total:
        raise ValueError("نتیجه تصادفی نامعتبر")
    cursor = 0
    for p in eligible:
        cursor += int(p.weight)
        if pick < cursor:
            return p
    return eligible[-1]


async def _get_or_create_state(
    session: AsyncSession, user: BotUser, *, for_update: bool = False
) -> LuckyWheelUserState:
    scope = shop_prize_scope()
    scope_clause = (
        LuckyWheelUserState.reseller_id == scope if scope else LuckyWheelUserState.reseller_id.is_(None)
    )
    q = select(LuckyWheelUserState).where(LuckyWheelUserState.user_id == int(user.id), scope_clause)
    if for_update:
        try:
            q = q.with_for_update().execution_options(populate_existing=True)
        except Exception:
            logger.debug("_get_or_create_state: ignored failure", exc_info=True)
    state = (await session.execute(q)).scalar_one_or_none()
    if state:
        return state
    state = LuckyWheelUserState(
        user_id=int(user.id),
        reseller_id=scope,
        free_spins_balance=0,
        free_spins_granted=0,
        spins_today=0,
        spins_day=_utc_day(),
    )
    try:
        async with session.begin_nested():
            session.add(state)
            await session.flush()
    except IntegrityError:
        state = (
            await session.execute(
                select(LuckyWheelUserState).where(
                    LuckyWheelUserState.user_id == int(user.id), scope_clause
                )
            )
        ).scalar_one()
        if for_update:
            try:
                state = (
                    await session.execute(
                        select(LuckyWheelUserState)
                        .where(LuckyWheelUserState.user_id == int(user.id), scope_clause)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one()
            except Exception:
                logger.debug("_get_or_create_state: ignored failure", exc_info=True)
    return state


def _free_spins_after_grant(balance: int, granted_today: int, free_spins_daily: int) -> int:
    """The daily free spins to spend once today's allowance is in: the first grant of a day tops the balance up to the
    allowance (an unused one does not pile up), and an allowance raised during the day adds only what it was raised by."""
    if free_spins_daily <= granted_today:
        return balance
    return balance + free_spins_daily - granted_today if granted_today else max(balance, free_spins_daily)


@dataclass(frozen=True, slots=True)
class _DayCounters:
    spins_today: int = 0
    free_balance: int = 0
    free_granted: int = 0


def _counters_now(state: LuckyWheelUserState | None, *, free_spins_daily: int) -> _DayCounters:
    """The customer's counters as they stand now, with a new day started and today's allowance given in full."""
    same_day = state is not None and state.spins_day == _utc_day()
    granted = int(state.free_spins_granted or 0) if state is not None and same_day else 0
    balance = int(state.free_spins_balance or 0) if state is not None else 0
    return _DayCounters(
        spins_today=int(state.spins_today or 0) if state is not None and same_day else 0,
        free_balance=_free_spins_after_grant(balance, granted, free_spins_daily),
        free_granted=max(granted, free_spins_daily),
    )


async def _read_state(session: AsyncSession, user_id: int, scope: int | None) -> LuckyWheelUserState | None:
    """The customer's row in this shop, only to look at: a reader that wrote it could undo a spin made meanwhile."""
    scope_clause = (
        LuckyWheelUserState.reseller_id == int(scope) if scope else LuckyWheelUserState.reseller_id.is_(None)
    )
    return (
        await session.execute(
            select(LuckyWheelUserState).where(LuckyWheelUserState.user_id == int(user_id), scope_clause)
        )
    ).scalar_one_or_none()


def _refresh_day_counters(state: LuckyWheelUserState, *, free_spins_daily: int) -> None:
    """Start a new day's counters and give what is still missing of today's allowance.

    What was granted is kept on the row, so a customer seen for the first time, or an owner who turns the allowance on
    during the day, gets it at once, and nobody gets it twice.
    """
    now = _counters_now(state, free_spins_daily=free_spins_daily)
    state.spins_day = _utc_day()
    state.spins_today = now.spins_today
    state.free_spins_balance = now.free_balance
    state.free_spins_granted = now.free_granted


async def get_user_wheel_status(session: AsyncSession, user: BotUser) -> WheelStatus:
    scope = shop_prize_scope(user)
    if not await wheel_feature_enabled(session, reseller_id=scope):
        return WheelStatus(
            enabled=False,
            spin_cost=0,
            daily_limit=0,
            cooldown_seconds=0,
            interval_days=0,
            free_spins_daily=0,
            free_spins_left=0,
            spins_today=0,
            cooldown_remaining=0,
            points_balance=await points_balance(session, user, scope),
            can_spin=False,
            block_reason="چرخ شانس غیرفعال است",
        )
    cfg = await get_wheel_settings(session, reseller_id=scope)
    state = await _read_state(session, int(user.id), scope)
    counters = _counters_now(state, free_spins_daily=int(cfg["free_spins_daily"]))
    cooldown_remaining = spin_wait_remaining(cfg, state.last_spin_at if state else None, now=_utc_now())

    bonus_left = int(state.bonus_spins_balance or 0) if state else 0
    free_left = counters.free_balance + bonus_left
    spins_today = counters.spins_today
    daily_limit = int(cfg["daily_limit"])
    cost = int(cfg["spin_cost"])
    pts = await points_balance(session, user, scope)

    pool = await list_active_pool(session, reseller_id=scope)
    min_wallet = int(cfg["min_wallet"])
    wallet = await get_wallet_balance(session, user, shop_id=scope) if min_wallet > 0 else 0
    if bonus_left > 0:
        # A won bonus spin passes the wait, the daily cap and the wallet floor (see ``spin``).
        reason = None if any(p.prize_type != PRIZE_FREE_SPIN for p in pool) else "استخر جوایز خالی است"
    else:
        reason = _block_reason(
            has_pool=bool(pool),
            daily_full=daily_limit > 0 and spins_today >= daily_limit,
            cooldown_remaining=cooldown_remaining,
            short_of_points=free_left <= 0 and cost > 0 and pts < cost,
            wallet_short=wallet_floor_message(min_wallet) if min_wallet > 0 and wallet < min_wallet else None,
        )
    can = reason is None

    return WheelStatus(
        enabled=True,
        spin_cost=cost,
        daily_limit=daily_limit,
        cooldown_seconds=int(cfg["cooldown_seconds"]),
        interval_days=int(cfg["interval_days"]),
        free_spins_daily=int(cfg["free_spins_daily"]),
        free_spins_left=free_left,
        spins_today=spins_today,
        cooldown_remaining=cooldown_remaining,
        points_balance=pts,
        can_spin=can,
        block_reason=reason,
        min_wallet=min_wallet,
        wallet_balance=wallet,
        bonus_spins_left=bonus_left,
    )


def wheel_on_in(ui: dict[str, Any]) -> bool:
    """Whether the wheel is open, from settings already loaded (the club and the wheel both on)."""
    from app.services.users import on

    return on(ui.get("loyalty_enabled")) and on(ui.get(SETTING_WHEEL_ENABLED))


async def waiting_free_spins(
    session: AsyncSession, user_id: int, *, shop_id: int | None, free_spins_daily: int
) -> int:
    """Free and won spins the customer can use now, read without touching their row.

    For a badge on a hot path: one indexed read, and what today still owes is counted the way
    ``_refresh_day_counters`` will apply it on the next spin.
    """
    state = await _read_state(session, user_id, shop_id)
    counters = _counters_now(state, free_spins_daily=max(0, int(free_spins_daily)))
    return counters.free_balance + (int(state.bonus_spins_balance or 0) if state else 0)


def wallet_floor_message(min_wallet: int) -> str:
    return f"برای چرخش حداقل {format_toman(min_wallet, get_settings().currency)} موجودی کیف پول لازم است"


def _block_reason(
    *,
    has_pool: bool,
    daily_full: bool,
    cooldown_remaining: int,
    short_of_points: bool,
    wallet_short: str | None,
) -> str | None:
    """Why this customer cannot spin now, the first rule that stops them; None when they may."""
    if not has_pool:
        return "استخر جوایز خالی است"
    if daily_full:
        return "سقف چرخش روزانه پر شده"
    if cooldown_remaining > 0:
        return spin_wait_message(cooldown_remaining)
    if wallet_short:
        return wallet_short
    if short_of_points:
        return "امتیاز کافی نیست"
    return None


async def _assert_wallet_floor(session: AsyncSession, user: BotUser, cfg: dict[str, Any], scope: int | None) -> None:
    """The wallet balance a spin needs; nothing is debited, so a balance read is enough."""
    min_wallet = int(cfg["min_wallet"])
    if min_wallet > 0 and await get_wallet_balance(session, user, shop_id=scope) < min_wallet:
        raise ValueError(wallet_floor_message(min_wallet))


def _replayed(row: LuckyWheelSpin) -> SpinResult:
    return SpinResult(
        prize_id=int(row.prize_id) if row.prize_id is not None else None,
        spin=row,
        prize_type=row.prize_type,
        prize_value=int(row.prize_value or 0),
        prize_label=row.prize_label_snapshot or "",
        cost_points=int(row.cost_points or 0),
        used_free_spin=bool(row.used_free_spin),
        replayed=True,
        discount_code=row.discount_code,
        gift_id=_stored_gift_id(row),
    )


def _stored_gift_id(row: LuckyWheelSpin) -> int | None:
    try:
        gift_id = json.loads(row.meta_json or "{}").get("gift_id")
    except (ValueError, AttributeError):
        return None
    return gift_id if isinstance(gift_id, int) and not isinstance(gift_id, bool) else None


async def _stored_spin_row(session: AsyncSession, key: str) -> LuckyWheelSpin | None:
    return (
        await session.execute(select(LuckyWheelSpin).where(LuckyWheelSpin.idempotency_key == key))
    ).scalar_one_or_none()


async def _stored_spin(session: AsyncSession, user: BotUser, key: str, scope: int | None) -> SpinResult | None:
    """The spin already saved under ``key``, replayed; None when this key has not spun yet."""
    existing = await _stored_spin_row(session, key)
    if existing is None:
        return None
    # The slot key counts spins in every bot; a replay never shows another customer's or club's spin.
    if int(existing.user_id) != int(user.id) or (existing.reseller_id or None) != (scope or None):
        raise ValueError("چند لحظه بعد دوباره تلاش کنید")
    return _replayed(existing)


@dataclass(slots=True)
class _SpinPayment:
    """How one spin was paid for: a bonus spin won on the wheel, a daily free spin, or points."""

    bonus: bool = False
    used_free: bool = False
    cost: int = 0
    points_tx_id: int | None = None


async def _assert_regular_spin_allowed(
    session: AsyncSession, user: BotUser, cfg: dict[str, Any], state: LuckyWheelUserState, scope: int | None
) -> None:
    """The wait, daily cap and wallet floor that every spin except a won bonus spin must pass."""
    remaining = spin_wait_remaining(cfg, state.last_spin_at, now=_utc_now())
    if remaining > 0:
        raise ValueError(spin_wait_message(remaining))
    daily_limit = int(cfg["daily_limit"])
    if daily_limit > 0 and int(state.spins_today or 0) >= daily_limit:
        raise ValueError("سقف چرخش روزانه پر شده")
    await _assert_wallet_floor(session, user, cfg, scope)


async def _user_wins_by_prize(session: AsyncSession, user_id: int, prize_ids: list[int]) -> dict[int, int]:
    """The customer's completed wins of each prize, in one query."""
    if not prize_ids:
        return {}
    rows = await session.execute(
        select(LuckyWheelSpin.prize_id, func.count())
        .where(
            LuckyWheelSpin.user_id == int(user_id),
            LuckyWheelSpin.prize_id.in_(prize_ids),
            LuckyWheelSpin.status == "completed",
        )
        .group_by(LuckyWheelSpin.prize_id)
    )
    return {int(prize_id): int(count) for prize_id, count in rows.all()}


async def _eligible_prizes(
    session: AsyncSession, user: BotUser, scope: int | None, *, bonus_spin: bool
) -> list[LuckyWheelPrize]:
    """The pool this customer can land on now; a bonus spin cannot win another bonus spin."""
    pool = await list_active_pool(session, reseller_id=scope)
    if bonus_spin:
        pool = [p for p in pool if p.prize_type != PRIZE_FREE_SPIN]
    capped = [int(p.id) for p in pool if p.max_wins_per_user is not None]
    wins = await _user_wins_by_prize(session, int(user.id), capped)
    eligible = [
        p for p in pool if p.max_wins_per_user is None or wins.get(int(p.id), 0) < int(p.max_wins_per_user)
    ]
    if not eligible:
        raise ValueError("استخر جوایز خالی است")
    return eligible


async def _pay_for_spin(
    session: AsyncSession, user: BotUser, state: LuckyWheelUserState, cfg: dict[str, Any], *, key: str,
    scope: int | None,
) -> _SpinPayment:
    """Spend a won bonus spin first, then a daily free spin, else debit the spin cost in points."""
    if int(state.bonus_spins_balance or 0) > 0:
        state.bonus_spins_balance = int(state.bonus_spins_balance) - 1
        return _SpinPayment(bonus=True, used_free=True)
    if int(state.free_spins_balance or 0) > 0:
        state.free_spins_balance = int(state.free_spins_balance) - 1
        return _SpinPayment(used_free=True)
    cost = int(cfg["spin_cost"])
    if cost <= 0:
        return _SpinPayment()
    pts_tx = await debit_points(
        session,
        user,
        cost,
        tx_type="spend",
        source="lucky_wheel",
        reference=key[:64],
        description="چرخش چرخ شانس",
        idempotency_key=f"wheel_pts:{key}",
        meta={"idempotency_key": key},
        commit=False,
        shop_id=scope,
    )
    return _SpinPayment(cost=cost, points_tx_id=pts_tx.id if pts_tx else None)


@dataclass(slots=True)
class _Award:
    discount_code: str | None = None
    gift_id: int | None = None


async def _award_prize(
    session: AsyncSession, user: BotUser, state: LuckyWheelUserState, prize: LuckyWheelPrize,
    spin_row: LuckyWheelSpin, *, key: str, scope: int | None, meta: dict[str, Any],
) -> _Award:
    """Give the drawn prize inside the spin's transaction; the caller commits or rolls back."""
    ptype = prize.prize_type
    pval = int(prize.prize_value or 0)
    award = _Award()
    if ptype == "points" and pval > 0:
        await credit_points(
            session,
            user,
            pval,
            tx_type="earn",
            source="lucky_wheel",
            reference=str(spin_row.id),
            description=f"جایزه چرخ شانس: {prize.label}",
            idempotency_key=f"wheel_win_pts:{key}",
            meta={"spin_id": spin_row.id},
            commit=False,
            shop_id=scope,
        )
    elif ptype == "wallet_credit" and pval > 0:
        await credit_wallet(
            session,
            user,
            pval,
            f"lucky_wheel:{spin_row.id}:{key}",
            shop_id=int(scope) if scope is not None else None,
            commit=False,
        )
    elif is_prize_gift(ptype) and pval > 0:
        # A gift the customer puts on a service of their choice; no panel call inside this transaction.
        gift = await issue_prize_gift(
            session, shop_id=scope, user_id=int(user.id), source=SOURCE_WHEEL, key=key, prize_type=ptype,
            amount=pval,
        )
        award.gift_id = int(gift.id)
        meta["gift_id"] = award.gift_id
    elif ptype == "discount_percent" and pval > 0:
        ent = await issue_discount_entitlement(
            session,
            user,
            percent=pval,
            min_purchase_toman=int(prize.min_purchase_toman or 0),
            max_discount_toman=int(prize.max_discount_toman) if prize.max_discount_toman is not None else None,
            expires_days=int(prize.expires_days) if prize.expires_days is not None else None,
            wheel_spin_id=int(spin_row.id),
            reseller_id=int(scope) if scope is not None else None,
        )
        award.discount_code = ent.code
        spin_row.discount_code = ent.code
        meta["discount_code"] = ent.code
    elif ptype == PRIZE_FREE_SPIN:
        meta["free_spins_granted"] = grant_bonus_spins(state, pval)
    return award


async def _claim_win(session: AsyncSession, prize: LuckyWheelPrize) -> bool:
    """Count one win in the database unless the prize's total cap is reached; undone by a rollback."""
    claimed = await session.execute(
        update(LuckyWheelPrize)
        .where(
            LuckyWheelPrize.id == int(prize.id),
            or_(LuckyWheelPrize.max_wins_global.is_(None), LuckyWheelPrize.win_count < LuckyWheelPrize.max_wins_global),
        )
        .values(win_count=LuckyWheelPrize.win_count + 1)
        .execution_options(synchronize_session=False)
    )
    return claimed.rowcount == 1


async def _draw_available_prize(
    session: AsyncSession, eligible: list[LuckyWheelPrize], *, random_fn: RandomFn | None
) -> LuckyWheelPrize:
    """Draw until a prize can still be won: a customer who took the last one a moment ago removes it."""
    pool = list(eligible)
    while pool:
        prize = weighted_draw(pool, random_fn=random_fn)
        if await _claim_win(session, prize):
            return prize
        pool.remove(prize)
    raise ValueError("سقف جایزه‌ها پر شده؛ بعداً دوباره تلاش کنید")


def grant_bonus_spins(state: LuckyWheelUserState, won: int) -> int:
    """Add won spins to the customer's bonus spins, up to the cap; returns how many were added."""
    before = int(state.bonus_spins_balance or 0)
    state.bonus_spins_balance = min(MAX_BONUS_SPINS, before + max(1, int(won or 0)))
    return int(state.bonus_spins_balance) - before


async def spin(
    session: AsyncSession,
    user: BotUser,
    *,
    idempotency_key: str,
    random_fn: RandomFn | None = None,
) -> SpinResult:
    """Execute one spin. Idempotent on idempotency_key. Fail closed.

    A bonus spin won on the wheel is spent first and skips the wait, the daily cap and the wallet
    floor: the customer already earned it with a spin that passed them. It neither counts toward
    the daily cap nor restarts the wait, and it cannot land on another bonus spin.
    """
    key = (idempotency_key or "").strip()[:128]
    if not key:
        raise ValueError("کلید یکتایی نامعتبر است")

    scope = shop_prize_scope(user)
    replay = await _stored_spin(session, user, key, scope)
    if replay:
        return replay

    if not await wheel_feature_enabled(session, reseller_id=scope):
        raise ValueError("چرخ شانس غیرفعال است")

    cfg = await get_wheel_settings(session, reseller_id=scope)
    state = await _get_or_create_state(session, user, for_update=True)
    _refresh_day_counters(state, free_spins_daily=int(cfg["free_spins_daily"]))

    bonus = int(state.bonus_spins_balance or 0) > 0
    if not bonus:
        await _assert_regular_spin_allowed(session, user, cfg, state, scope)
    eligible = await _eligible_prizes(session, user, scope, bonus_spin=bonus)
    payment = await _pay_for_spin(session, user, state, cfg, key=key, scope=scope)
    try:
        prize = await _draw_available_prize(session, eligible, random_fn=random_fn)
    except ValueError:
        await rollback_and_reload(session, user)  # the spin gives nothing, so it costs nothing
        raise

    spin_row = LuckyWheelSpin(
        user_id=int(user.id),
        reseller_id=scope,
        prize_id=int(prize.id),
        prize_type=prize.prize_type,
        prize_value=int(prize.prize_value or 0),
        prize_label_snapshot=(prize.label or "")[:MAX_LABEL_LEN],
        cost_points=payment.cost,
        used_free_spin=payment.used_free,
        status="completed",
        points_tx_id=payment.points_tx_id,
        idempotency_key=key,
    )
    session.add(spin_row)
    try:
        await session.flush()
    except IntegrityError:
        # A second tap computed the same key and lost the race: drop its debit and show the stored spin.
        await session.rollback()
        await session.refresh(user)
        return await spin(session, user, idempotency_key=key, random_fn=random_fn)

    meta: dict[str, Any] = {"prize_id": prize.id}
    if payment.bonus:
        meta["bonus_spin"] = True

    try:
        award = await _award_prize(session, user, state, prize, spin_row, key=key, scope=scope, meta=meta)
        if not payment.bonus:
            state.spins_today = int(state.spins_today or 0) + 1
            state.last_spin_at = _utc_now()
        spin_row.meta_json = json.dumps(meta, ensure_ascii=False)

        await session.commit()
        await session.refresh(spin_row)
        await session.refresh(user)
    except IntegrityError:
        await session.rollback()
        again = await _stored_spin_row(session, key)
        if again:
            return _replayed(again)
        raise
    except Exception:
        await session.rollback()
        raise

    return SpinResult(
        prize_id=int(prize.id),
        spin=spin_row,
        prize_type=spin_row.prize_type,
        prize_value=int(spin_row.prize_value or 0),
        prize_label=spin_row.prize_label_snapshot or "",
        cost_points=int(spin_row.cost_points or 0),
        used_free_spin=bool(spin_row.used_free_spin),
        replayed=False,
        discount_code=award.discount_code,
        gift_id=award.gift_id,
    )


async def next_spin_key(session: AsyncSession, user_id: int) -> str:
    """The slot key of the customer's next spin, as the bot builds it.

    Two requests that race (a double tap, or the bot and the Mini App at once) get the same key, so
    ``spin`` runs once and the other request replays its result.
    """
    done = await session.scalar(select(func.count(LuckyWheelSpin.id)).where(LuckyWheelSpin.user_id == int(user_id)))
    return f"tg:wheel:{int(user_id)}:{int(done or 0)}"


async def list_recent_spins(
    session: AsyncSession,
    *,
    reseller_id: int | None,
    limit: int = 50,
) -> list[LuckyWheelSpin]:
    q = (
        select(LuckyWheelSpin)
        .order_by(LuckyWheelSpin.id.desc())
        .limit(max(1, min(200, limit)))
    )
    if reseller_id is None:
        q = q.where(LuckyWheelSpin.reseller_id.is_(None))
    else:
        q = q.where(LuckyWheelSpin.reseller_id == int(reseller_id))
    return list((await session.execute(q)).scalars().all())


async def overview_wheel_metrics(
    session: AsyncSession, *, reseller_id: int | None
) -> dict[str, Any]:
    prizes = await list_prizes(session, reseller_id=reseller_id, include_archived=False)
    active = [p for p in prizes if p.enabled]
    spins_q = select(func.count()).select_from(LuckyWheelSpin).where(
        LuckyWheelSpin.status == "completed"
    )
    if reseller_id is None:
        spins_q = spins_q.where(LuckyWheelSpin.reseller_id.is_(None))
    else:
        spins_q = spins_q.where(LuckyWheelSpin.reseller_id == int(reseller_id))
    total_spins = int((await session.execute(spins_q)).scalar_one() or 0)
    cfg = await get_wheel_settings(session, reseller_id=reseller_id)
    return {
        "wheel_enabled": bool(cfg["enabled"]),
        "active_prizes": len(active),
        "total_spins": total_spins,
        "spin_cost": int(cfg["spin_cost"]),
    }
