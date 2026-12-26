"""Explicit per-service wallet consent, shop isolation and durable purchase claims."""

from __future__ import annotations

import html
import logging
import math
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.panel_identity import for_service
from app.services.pasarguard import failure_text
from app.db.models import (
    BotUser,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Plan,
    ServiceAddonPack,
    ServiceAutomation,
    UserService,
)
from app.services import auto_renew_timing as timing
from app.services.auto_renew_settings import offered_actions
from app.services.catalog_pricing import annotate_prices, displayed_quote, sale_price
from app.services.renewal_category import is_other_category
from app.services.renewal_category_settings import allows_other_category
from app.services.service_renewals import current_plan_of, renewal_offer
from app.services.account_hold_guard import is_service_held
from app.services.service_freeze_guard import is_frozen
from app.services.service_reservation_guard import assert_no_open_reservation, has_open_reservation
from app.services.service_scope import service_shop_id
from app.services.notice_links import notice_open_data
from app.services.support_button import support_row
from app.services.switched_off import is_switched_off
from app.services.formatting import format_toman, parse_expire
from app.services.users import (
    current_shop_reseller_id,
    get_all_settings,
    on,
    reset_shop_reseller_id,
    set_shop_reseller_id,
)
from app.services.chat_records import keeps_sent

log = logging.getLogger(__name__)
TOPUP_CALLBACK = "nv:w:topup"
# The wallet's preset-amount callback; the handler validates the amount again.
TOPUP_AMOUNT_PREFIX = "nv:w:amt:"
ACTIONS = ("renew", "duration", "volume")
LABELS = {
    "renew": "تمدید خودکار",
    "duration": "افزایش خودکار زمان",
    "volume": "افزایش خودکار حجم",
}
CHOICE_FIELDS = {
    "renew": "renew_plan_id",
    "duration": "duration_pack_id",
    "volume": "volume_pack_id",
}
SHOP_OFF = "تمدید خودکار در این فروشگاه فعال نیست"
# Stored as the action's notice while the shop has it off, so the customer is told once per pause.
PAUSED_CODE = "shop_off"
PAUSED_TEXT = (
    "⏸ تمدید خودکار این سرویس فعلاً از طرف فروشگاه متوقف شده است و از کیف پول شما برداشتی انجام نمی‌شود. "
    "برای قطع نشدن سرویس، پیش از تمام شدن آن را دستی تمدید کنید."
)


@dataclass(frozen=True, slots=True)
class Switches:
    """The purchases that run for one service: the customer turned them on and the shop offers them."""

    renew_enabled: bool
    duration_enabled: bool
    volume_enabled: bool

    @classmethod
    def of(cls, row: ServiceAutomation, offered: frozenset[str]) -> Switches:
        return cls(
            renew_enabled=bool(row.renew_enabled) and "renew" in offered,
            duration_enabled=bool(row.duration_enabled) and "duration" in offered,
            volume_enabled=bool(row.volume_enabled) and "volume" in offered,
        )

    def any(self) -> bool:
        return self.renew_enabled or self.duration_enabled or self.volume_enabled


async def shop_offered_actions(session: AsyncSession, shop_id: int | None) -> frozenset[str]:
    """What the shop offers (``None`` is the platform bot)."""
    return offered_actions(await get_all_settings(session, reseller_id=int(shop_id or 0)))


async def owned_automation_service(
    session: AsyncSession,
    user: BotUser,
    service_id: int,
) -> UserService:
    service = await session.get(UserService, service_id)
    if not service or service.bot_user_id != user.id:
        raise ValueError("سرویس یافت نشد")
    if user.is_blocked:
        raise ValueError("حساب شما مسدود است")
    if service.is_cancelled or service.cancellation_pending:
        raise ValueError("این سرویس لغو شده یا لغو آن در حال بررسی است")
    if not service.pg_user_id or (service.remark or "").strip() == "linked":
        raise ValueError("تنظیمات خودکار برای این سرویس قابل استفاده نیست")
    if await service_shop_id(session, service) != current_shop_reseller_id():
        raise ValueError("تنظیمات این سرویس را از فروشگاه خودش تغییر دهید")
    return service


async def get_automation(
    session: AsyncSession, service: UserService
) -> ServiceAutomation:
    row = await session.get(ServiceAutomation, service.id)
    if row:
        return row
    row = ServiceAutomation(
        service_id=service.id, shop_id=await service_shop_id(session, service)
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        row = await session.get(ServiceAutomation, service.id)
        if row is None:
            raise
    return row


async def automation_choices(session: AsyncSession, service: UserService | None = None) -> dict[str, list]:
    from app.services.orders import list_active_plans
    from app.services.service_addons import list_shop_packs

    plans = [p for p in await list_active_plans(session, include_trial=False) if p.price >= 0]
    if service is not None:
        plans = await _offered_renewals(session, service, plans, shop_id=current_shop_reseller_id())
    packs = await list_shop_packs(session)
    return {
        "renew": plans,
        "duration": [p for p in packs if p.kind == "duration" and valid_pack(p)],
        "volume": [p for p in packs if p.kind == "volume" and valid_pack(p)],
    }


async def _offered_renewals(
    session: AsyncSession, service: UserService, plans: list[Plan], *, shop_id: int | None
) -> list[Plan]:
    """The plans of ``plans`` the service may renew onto, by the same rule as renewing by hand.

    Each is marked when it is another category's: such a renewal carries nothing over.
    """
    ui = await get_all_settings(session, reseller_id=int(shop_id or 0))
    current = await current_plan_of(session, service)
    offered = renewal_offer(plans, current_plan=current, other_category=allows_other_category(ui))
    for plan in offered:
        setattr(plan, timing.OTHER_CATEGORY_MARK, is_other_category(current, plan))
    return offered


def leaves_category(action: str, choice: object) -> bool:
    """Whether an automatic renewal onto ``choice`` moves the service to another category."""
    return action == "renew" and bool(getattr(choice, timing.OTHER_CATEGORY_MARK, False))


async def automation_settings(
    session: AsyncSession, user: BotUser, service_id: int
) -> dict:
    service = await owned_automation_service(session, user, service_id)
    offered = await shop_offered_actions(session, current_shop_reseller_id())
    if not offered:
        raise ValueError(SHOP_OFF)
    row = await get_automation(session, service)
    choices = await automation_choices(session, service)
    result = {
        "service_id": service_id,
        "needs_review": row.needs_review,
        "pending_order_id": row.pending_order_id,
        "actions": [],
    }
    for action in ACTIONS:
        enabled = getattr(row, f"{action}_enabled")
        choice_id = getattr(row, CHOICE_FIELDS[action])
        if action not in offered:
            continue
        if action != "renew" and not (
            choices[action] or enabled or choice_id or getattr(row, f"{action}_notice")
        ):
            continue
        result["actions"].append(
            {
                "action": action,
                "label": LABELS[action],
                "enabled": enabled,
                "choice_id": choice_id,
                "unavailable": bool(enabled or choice_id)
                and await selected_choice(session, row, action) is None,
                "choices": [
                    {"id": c.id, "name": c.name, "other_category": leaves_category(action, c), **displayed_quote(c).payload()}
                    for c in choices[action]
                ],
            }
        )
    await session.commit()
    return result


def valid_pack(pack: ServiceAddonPack) -> bool:
    return bool(
        pack.price >= 0
        and math.isfinite(pack.amount)
        and (
            int(pack.amount) >= 1
            if pack.kind == "duration"
            else int(pack.amount * 1024**3) >= 1
        )
    )


async def selected_choice(session: AsyncSession, row: ServiceAutomation, action: str):
    choice_id = getattr(row, CHOICE_FIELDS[action])
    if not choice_id:
        return None
    with session.no_autoflush:
        choice = await session.get(
            Plan if action == "renew" else ServiceAddonPack, choice_id
        )
    if not choice or not choice.is_active or choice.owner_reseller_id != row.shop_id:
        return None
    if action == "renew":
        if choice.is_trial or choice.price < 0:
            return None
        service = await session.get(UserService, row.service_id)
        offered = await _offered_renewals(session, service, [choice], shop_id=row.shop_id) if service else []
        return choice if offered else None
    return choice if choice.kind == action and valid_pack(choice) else None


async def claim_automation(session: AsyncSession, service_id: int) -> str | None:
    now = datetime.now(timezone.utc)
    token = secrets.token_hex(16)
    result = await session.execute(
        update(ServiceAutomation)
        .where(
            ServiceAutomation.service_id == service_id,
            or_(
                ServiceAutomation.locked_until.is_(None),
                ServiceAutomation.locked_until < now,
            ),
        )
        .values(lock_token=token, locked_until=now + timedelta(minutes=10))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return token if result.rowcount == 1 else None


async def release_automation(
    session: AsyncSession, service_id: int, token: str
) -> None:
    await session.execute(
        update(ServiceAutomation)
        .where(
            ServiceAutomation.service_id == service_id,
            ServiceAutomation.lock_token == token,
        )
        .values(lock_token=None, locked_until=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def configure_automation(
    session: AsyncSession,
    user: BotUser,
    service_id: int,
    action: str,
    *,
    enabled: bool,
    choice_id: int | None = None,
) -> ServiceAutomation:
    if action not in ACTIONS:
        raise ValueError("تنظیم نامعتبر است")
    service = await owned_automation_service(session, user, service_id)
    # Turning off stays possible, so a customer can drop a purchase the shop has paused.
    if (enabled or choice_id is not None) and action not in await shop_offered_actions(session, current_shop_reseller_id()):
        raise ValueError(SHOP_OFF)
    row = await get_automation(session, service)
    token = await claim_automation(session, service_id)
    if not token:
        raise ValueError("عملیات سرویس در حال اجراست؛ کمی بعد تلاش کنید")
    try:
        await session.refresh(row)
        if choice_id is not None:
            setattr(row, CHOICE_FIELDS[action], choice_id)
            if await selected_choice(session, row, action) is None:
                raise ValueError("پلن یا بسته در دسترس نیست؛ گزینه جدید انتخاب کنید")
        if enabled:
            ui = await get_all_settings(session)
            if not on(ui.get("pay_wallet_enabled", "1")):
                raise ValueError("پرداخت با کیف پول غیرفعال است")
            if row.needs_review or row.pending_order_id:
                raise ValueError("سفارش خودکار قبلی نیاز به بررسی دارد")
            # Checked under the automation lock, which a reservation also takes before it is paid.
            await assert_no_open_reservation(session, service_id)
            if await selected_choice(session, row, action) is None:
                raise ValueError("پلن یا بسته در دسترس نیست؛ گزینه جدید انتخاب کنید")
            if service.quota_synced_at is not None:
                if action == "duration" and service.quota_expire_at is None:
                    raise ValueError("این سرویس زمان نامحدود دارد")
                if action == "volume" and int(service.quota_data_limit_bytes or 0) <= 0:
                    raise ValueError("این سرویس حجم نامحدود دارد")
        setattr(row, f"{action}_enabled", enabled)
        setattr(row, f"{action}_notice", None)
        await session.commit()
        return row
    except Exception:
        await session.rollback()
        raise
    finally:
        await release_automation(session, service_id, token)


def exhausted_dimensions(info: dict, now: datetime) -> tuple[bool, bool]:
    """Only actual finite quotas trigger purchases; disabled/on-hold do not."""
    status = str(info.get("status") or "").lower()
    if status not in {"active", "expired", "limited"}:
        return False, False
    expire = parse_expire(info.get("expire") or info.get("expire_date"))
    time_done = expire is not None and expire <= now
    try:
        limit = float(info.get("data_limit") or 0)
        used = float(info.get("used_traffic") or 0)
        volume_done = (
            math.isfinite(limit) and math.isfinite(used) and limit > 0 and used >= limit
        )
    except (TypeError, ValueError):
        volume_done = False
    return time_done, volume_done


def actions_for_exhaustion(
    row: ServiceAutomation | Switches, time_done: bool, volume_done: bool
) -> list[str]:
    # A full renewal restores both dimensions: never also buy quota packs.
    if (time_done and not row.duration_enabled) or (
        volume_done and not row.volume_enabled
    ):
        if row.renew_enabled:
            return ["renew"]
    return [
        a
        for a, due in (("duration", time_done), ("volume", volume_done))
        if due and getattr(row, f"{a}_enabled")
    ]


@keeps_sent
async def notify_once(
    session: AsyncSession,
    row: ServiceAutomation,
    service: UserService,
    user: BotUser,
    bot,
    action: str,
    code: str,
    body: str,
    *,
    topup_amount: int | None = None,
    settings_button: bool = True,
) -> bool:
    if getattr(row, f"{action}_notice") == code:
        return True
    try:
        await bot.send_message(
            user.telegram_id,
            f"⚙️ <b>{LABELS[action]}</b> — {html.escape(service.pg_username)}\n\n{body}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    *_topup_rows(code, topup_amount),
                    *([[
                        InlineKeyboardButton(
                            text="🔂 تمدید خودکار سرویس",
                            callback_data=notice_open_data(f"svc:auto:{service.id}"),
                        ),
                    ]] if settings_button else []),
                    *([support_row()] if code == "review" else []),
                ]
            ),
        )
    except Exception:
        log.warning(
            "automation notification failed service=%s", service.id, exc_info=True
        )
        return False
    setattr(row, f"{action}_notice", code)
    await session.commit()
    return True


def _topup_rows(code: str, amount: int | None) -> list[list[InlineKeyboardButton]]:
    """A top-up of exactly ``amount`` when it is known, else the plain top-up on a short-wallet notice."""
    if amount:
        return [[InlineKeyboardButton(text=f"➕ شارژ {format_toman(amount)}", callback_data=f"{TOPUP_AMOUNT_PREFIX}{amount}")]]
    if code == "low_wallet":
        return [[InlineKeyboardButton(text="➕ شارژ کیف پول", callback_data=TOPUP_CALLBACK)]]
    return []


async def _clear_short_wallet_notices(session: AsyncSession, row: ServiceAutomation) -> None:
    """Forget a short-wallet notice once nothing is due, so the next period can send it again."""
    stale = [a for a in ACTIONS if getattr(row, f"{a}_notice") == "low_wallet"]
    for action in stale:
        setattr(row, f"{action}_notice", None)
    if stale:
        await session.commit()


async def _remind_short_wallet(
    session: AsyncSession, row: ServiceAutomation, service: UserService, user: BotUser, bot,
    *, switches: Switches, choices: dict, expire: datetime | None, now: datetime, schedule: timing.RenewTiming,
) -> None:
    """One reminder per stage before the expiry when the wallet cannot pay the time purchase."""
    # Deferred: wallet imports the order services that import this module.
    from app.services.wallet import get_wallet_balance

    action = timing.time_action(
        renew_enabled=switches.renew_enabled, duration_enabled=switches.duration_enabled, choices=choices
    )
    if action is None or expire is None or expire <= now:
        return
    stage = timing.reminder_stage(expire=expire, now=now, timing=schedule)
    if stage is None:
        return
    price = sale_price(choices[action])
    balance = await get_wallet_balance(session, user, shop_id=row.shop_id)
    if balance >= price:
        return
    body = timing.reminder_text(
        label=LABELS[action], hours_left=(expire - now).total_seconds() / 3600, price=price, balance=balance
    )
    await notify_once(
        session, row, service, user, bot, action, timing.reminder_code(stage, expire), body,
        topup_amount=timing.topup_amount(price=price, balance=balance),
    )


async def _due_dimensions(
    session: AsyncSession, row: ServiceAutomation, service: UserService, user: BotUser, bot,
    *, switches: Switches, choices: dict, info: dict, ui: dict,
) -> tuple[bool, bool]:
    """Which quotas are due now: run out, or time within the shop's renew-ahead window."""
    now = datetime.now(timezone.utc)
    time_done, volume_done = exhausted_dimensions(info, now)
    if time_done or not timing.is_active(info):
        return time_done, volume_done
    schedule = timing.renew_timing(ui)
    expire = parse_expire(info.get("expire") or info.get("expire_date"))
    action = timing.time_action(
        renew_enabled=switches.renew_enabled, duration_enabled=switches.duration_enabled, choices=choices
    )
    choice = choices.get(action) if action else None
    if timing.is_due_ahead(action=action, choice=choice, expire=expire, now=now, timing=schedule):
        return True, volume_done
    if not volume_done:
        await _clear_short_wallet_notices(session, row)
    await _remind_short_wallet(
        session, row, service, user, bot, switches=switches, choices=choices, expire=expire, now=now, schedule=schedule
    )
    return False, volume_done


async def _finish_order(session, row, service, user, bot, order) -> None:
    action = row.pending_action
    if not action or action not in ACTIONS:
        row.needs_review = True
        await session.commit()
        return
    if await notify_once(
        session,
        row,
        service,
        user,
        bot,
        action,
        f"ok:{order.id}",
        f"✅ با موفقیت انجام شد.\nسفارش #{order.id}\n"
        f"مبلغ پرداختی از کیف پول: <b>{format_toman(order.amount)}</b>",
    ):
        row.pending_order_id = None
        row.pending_action = None
        row.needs_review = False
        await session.commit()


async def _queue_failed_order(session: AsyncSession, order: Order, user: BotUser, bot, *, error: str) -> None:
    """List the paid order for the retry job (which refunds it if it never applies) and alert its staff."""
    from app.services.notifications import notify_approved_delivery_stuck
    from app.services.delivery_failures import note_delivery_send_failure

    payment = await session.scalar(
        select(Payment)
        .where(Payment.order_id == order.id, Payment.status == PaymentStatus.APPROVED.value)
        .order_by(Payment.id.desc())
        .limit(1)
    )
    await note_delivery_send_failure(session, order=order, payment=payment, error=error)
    if payment is None:
        return
    try:
        await notify_approved_delivery_stuck(bot, session, payment, user.telegram_id, error=error)
    except (TelegramAPIError, SQLAlchemyError, ValueError):
        # The order is listed under failed deliveries either way.
        log.warning("automation stuck notice failed order=%s", order.id, exc_info=True)


async def _note_paused_actions(
    session: AsyncSession, row: ServiceAutomation, service: UserService, user: BotUser, bot, offered: frozenset[str]
) -> None:
    """Tell the customer once that the shop paused their automatic purchases; forget it once resumed."""
    paused = [a for a in ACTIONS if getattr(row, f"{a}_enabled") and a not in offered]
    resumed = [a for a in ACTIONS if a in offered and getattr(row, f"{a}_notice") == PAUSED_CODE]
    for action in resumed:
        setattr(row, f"{action}_notice", None)
    if resumed:
        await session.commit()
    if not paused:
        return
    # One message for the service; the rest are marked so a later pass does not send another.
    if await notify_once(
        session, row, service, user, bot, paused[0], PAUSED_CODE, PAUSED_TEXT, settings_button=False
    ):
        for action in paused[1:]:
            setattr(row, f"{action}_notice", PAUSED_CODE)
        await session.commit()


async def _process_locked(session, row, service, user, bot) -> None:
    from app.services.orders import (
        _claim_payable_order,
        apply_renewal,
        renew_service_with_plan,
    )
    from app.services.service_addons import apply_service_addon, create_addon_order
    from app.services.wallet import debit_wallet, get_wallet_balance

    if row.pending_order_id:
        order = await session.get(Order, row.pending_order_id)
        if order and order.status == OrderStatus.DELIVERED.value:
            await _finish_order(session, row, service, user, bot, order)
        elif order and order.status == OrderStatus.CANCELLED.value:
            # Closed after a failed delivery (refunded or settled by staff, who told the
            # customer); the next due period may buy again.
            row.pending_order_id = None
            row.pending_action = None
            row.needs_review = False
            await session.commit()
        elif order:
            # A restart or network failure after debit is ambiguous. Never buy
            # again or repeat a remote mutation; the normal admin order flow
            # can reconcile/retry this paid order.
            row.needs_review = True
            await session.commit()
            await notify_once(
                session,
                row,
                service,
                user,
                bot,
                row.pending_action,
                "review",
                f"⚠️ سفارش خودکار #{order.id} نیاز به بررسی پشتیبانی دارد. "
                "تا تعیین وضعیت سفارش، اجرای خودکار متوقف است و مبلغ دوباره کسر نمی‌شود.",
            )
        else:
            row.needs_review = True
            await session.commit()
        return
    if row.needs_review:
        return
    # Wait for any already-paid manual mutation of this service to finish.
    outstanding = (
        await session.execute(
            select(Order.id)
            .where(
                Order.service_id == service.id,
                Order.status.in_(
                    [OrderStatus.PAID.value, OrderStatus.DELIVERING.value]
                ),
            )
            .limit(1)
        )
    ).first()
    if outstanding:
        return

    ui = await get_all_settings(session)
    offered = offered_actions(ui)
    await _note_paused_actions(session, row, service, user, bot, offered)
    switches = Switches.of(row, offered)
    # A reservation paid while the shop had this paused decides what comes next.
    if not switches.any() or await has_open_reservation(session, service.id):
        return
    choices = {}
    for action in ACTIONS:
        if not getattr(switches, f"{action}_enabled"):
            continue
        choice = await selected_choice(session, row, action)
        if choice is None:
            await notify_once(
                session,
                row,
                service,
                user,
                bot,
                action,
                "unavailable",
                "⚠️ پلن یا بسته انتخاب‌شده حذف یا غیرفعال شده است. "
                "از «تمدید خودکار» کارت سرویس، پلن یا بسته جدید انتخاب کنید؛ این گزینه تا آن زمان اجرا نمی‌شود.",
            )
        else:
            choices[action] = choice
    if not choices:
        return
    if not on(ui.get("pay_wallet_enabled", "1")):
        for action in choices:
            await notify_once(
                session,
                row,
                service,
                user,
                bot,
                action,
                "wallet_off",
                "پرداخت کیف پول فروشگاه غیرفعال است؛ اجرای خودکار متوقف شده است.",
            )
        return
    from app.services.pasarguard import get_pg, get_pg_for_reseller

    pg = for_service(await get_pg_for_reseller(session, row.shop_id) if row.shop_id else get_pg(), service)
    info = await pg.get_user_by_id(service.pg_user_id)
    if not isinstance(info, dict):
        return
    from app.services.bot_user_admin import sync_service_quota_cache

    sync_service_quota_cache(service, info)
    await session.commit()
    if is_switched_off(info):
        return
    await annotate_prices(session, list(choices.values()), shop_id=row.shop_id)
    time_done, volume_done = await _due_dimensions(
        session, row, service, user, bot, switches=switches, choices=choices, info=info, ui=ui
    )
    for action in actions_for_exhaustion(switches, time_done, volume_done):
        choice = choices.get(action)
        if choice is None:
            # Missing selected pack must not silently fall back to a full plan.
            continue
        await session.refresh(user)
        if user.is_blocked:
            return
        balance = await get_wallet_balance(session, user, shop_id=row.shop_id)
        if balance < sale_price(choice):
            await notify_once(
                session,
                row,
                service,
                user,
                bot,
                action,
                "low_wallet",
                f"موجودی کیف پول کافی نیست. هزینه فعلی: <b>{format_toman(sale_price(choice))}</b>. "
                "کیف پول همین فروشگاه را شارژ کنید؛ اجرای خودکار دوباره تلاش می‌کند.",
                topup_amount=timing.topup_amount(price=sale_price(choice), balance=balance),
            )
            continue
        # Revalidate immediately before taking money (catalog may change during PG read).
        await session.refresh(choice)
        if await selected_choice(session, row, action) is None:
            return
        if action == "renew":
            order = await renew_service_with_plan(
                session, user_id=user.id, service=service, plan=choice, commit=False
            )
            # Keep automatic renewal semantics on normal admin delivery recovery.
            order.note = f"renew:{service.id}:auto"
        else:
            # Every due pack is bought in this pass, so together they bring the service back.
            order = await create_addon_order(
                session, user_id=user.id, service=service, pack=choice, commit=False, check_reactivation=False
            )
        row.pending_order_id = order.id
        row.pending_action = action
        await session.flush()
        await _claim_payable_order(
            session, order, payment_method=PaymentMethod.WALLET.value
        )
        try:
            if order.amount > 0:
                await debit_wallet(
                    session,
                    user,
                    order.amount,
                    f"{LABELS[action]} #{order.id}",
                    shop_id=row.shop_id,
                    commit=False,
                )
            session.add(
                Payment(
                    order_id=order.id,
                    user_id=user.id,
                    amount=order.amount,
                    method=PaymentMethod.WALLET.value,
                    status=PaymentStatus.APPROVED.value,
                    wallet_shop_id=row.shop_id,
                )
            )
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        # Payment is durable before PG. Uncertain delivery keeps the order PAID
        # for review, avoiding a refund followed by another capacity purchase.
        try:
            if action == "renew":
                from app.services.renewal_carry import CARRY_VOLUME, plan_carries

                # Modern renewals freeze carry in renewal_snapshot and ignore
                # reset_traffic. Legacy auto orders without a snapshot still
                # honor the plan flag here.
                order = await apply_renewal(
                    session,
                    order,
                    service,
                    choice,
                    reset_traffic=not plan_carries(choice, CARRY_VOLUME),
                )
            else:
                order = await apply_service_addon(session, order)
        except Exception as exc:
            log.exception(
                "automatic delivery needs review service=%s order=%s",
                service.id,
                order.id,
            )
            delivery_error = failure_text(exc)
            await session.rollback()
            await session.refresh(row)
            await session.refresh(order)
            await session.refresh(service)
            await session.refresh(user)
            if order.status != OrderStatus.DELIVERED.value:
                row.needs_review = True
                await session.commit()
                await _queue_failed_order(session, order, user, bot, error=delivery_error)
                await notify_once(
                    session,
                    row,
                    service,
                    user,
                    bot,
                    action,
                    "review",
                    f"⚠️ اجرای سفارش خودکار #{order.id} نیاز به بررسی پشتیبانی دارد. تا تعیین وضعیت، خرید خودکار دیگری انجام نمی‌شود.",
                )
                return
        await _finish_order(session, row, service, user, bot, order)
        if row.pending_order_id:
            return


async def process_service_automation(
    session: AsyncSession, service_id: int, bot
) -> None:
    token = await claim_automation(session, service_id)
    if not token:
        return
    context_token = None
    try:
        row = await session.get(ServiceAutomation, service_id, populate_existing=True)
        service = await session.get(UserService, service_id)
        user = await session.get(BotUser, service.bot_user_id) if service else None
        if not row or not service or not user or user.is_blocked:
            return
        if not service.pg_user_id or (service.remark or "").strip() == "linked":
            return
        if await service_shop_id(session, service) != row.shop_id:
            return
        # A frozen service keeps its time in the freeze row; buying now would be overwritten on resume.
        if await is_frozen(session, service_id):
            return
        # A held account stays off until the owner releases it; nothing is bought meanwhile.
        if await is_service_held(session, service_id):
            return
        context_token = set_shop_reseller_id(row.shop_id)
        await _process_locked(session, row, service, user, bot)
    finally:
        if context_token is not None:
            reset_shop_reseller_id(context_token)
        await session.rollback()
        await release_automation(session, service_id, token)
