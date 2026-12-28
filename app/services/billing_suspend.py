"""PAYG empty-balance suspend / restore (cut PG admin + owned users)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import BigInteger, cast, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.billing import (
    get_low_balance_threshold,
    is_payg,
)
from app.services.account_hold_guard import defer_shop_reenable_to_hold
from app.services.after_commit import run_after_commit
from app.services.db_safe import rollback_quiet
from app.services.payg_cap_state import (
    BYTES_PER_GB,
    CUT_BY_CAP,
    caps_enabled,
    is_cap_reached,
    is_cut_by_cap,
)
from app.services.shop_access_cut import (
    PanelUsersUnreadable,
    bring_users_back,
    dump_id_list,
    parse_id_list,
    set_admin_status,
    switch_user,
    users_to_cut,
)
from app.services.staff_notice_buttons import shop_panel_markup

logger = logging.getLogger(__name__)

PENDING_LIMIT = 50
CAP_NOTICE = (
    "🚫 <b>سقف مصرف شما پر شد</b>\n\n"
    "ادمین پاسارگارد و سرویس‌های شما قطع شدند.\n"
    "برای وصل شدن، سقف را در «گزارش مصرف» عوض کنید یا بردارید؛ شارژ کیف پول این قطعی را برنمی‌دارد."
)


async def _set_admin_enabled(pg: Any, username: str, *, enabled: bool) -> bool:
    """Disable or enable the panel admin; False when the panel did not confirm it."""
    uname = (username or "").strip()
    return not uname or await set_admin_status(pg, uname, enabled=enabled)


async def _save(session: AsyncSession, *, commit: bool) -> None:
    if commit:
        await session.commit()
    else:
        await session.flush()


async def _cut_suspended(
    session: AsyncSession, pg: Any, profile: ResellerProfile, uname: str, stats: dict[str, int], *, commit: bool
) -> None:
    """Turn off a suspended shop on the panel; unfinished work keeps ``billing_access_pending``."""
    admin_done = await _set_admin_enabled(pg, uname, enabled=False)
    try:
        ids = await users_to_cut(session, pg, uname)
    except PanelUsersUnreadable:
        logger.warning("PAYG suspend: users of admin %s unreadable; will retry", uname, exc_info=True)
        stats["errors"] += 1
        return
    profile.billing_suspended_user_ids = dump_id_list([*parse_id_list(profile.billing_suspended_user_ids), *ids])
    await _save(session, commit=commit)
    failed = [uid for uid in ids if not await switch_user(pg, uid, enabled=False)]
    stats["users_cut"] += len(ids) - len(failed)
    stats["errors"] += len(failed) + int(not admin_done)
    if commit:
        await session.refresh(profile, ["billing_suspended_at"])
        if profile.billing_suspended_at is None:
            # Paid while this ran: list the users again, so the scheduler brings all of them back.
            profile.billing_suspended_user_ids = dump_id_list(ids)
            stats["errors"] += 1
    profile.billing_access_pending = bool(stats["errors"])
    await _save(session, commit=commit)


async def finish_pending_suspensions(session: AsyncSession) -> int:
    """Scheduler pass: repeat the panel steps a suspension or its end still waits for."""
    from app.services.pasarguard import get_pg

    ids = (await session.scalars(
        select(ResellerProfile.id).where(ResellerProfile.billing_access_pending.is_(True))
        .order_by(ResellerProfile.id).limit(PENDING_LIMIT)
    )).all()
    for profile_id in ids:
        profile = await session.get(ResellerProfile, int(profile_id), populate_existing=True)
        uname = (profile.pg_admin_username or "").strip()
        stats = {"users_cut": 0, "errors": 0}
        try:
            if profile.billing_suspended_at is not None and uname:
                await _cut_suspended(session, get_pg(), profile, uname, stats, commit=True)
            else:
                await _finish_return(session, get_pg(), profile, uname)
        except Exception:
            logger.exception("PAYG access retry failed profile=%s", profile_id)
            await rollback_quiet(session)
    return len(ids)


async def _finish_return(session: AsyncSession, pg: Any, profile: ResellerProfile, uname: str) -> None:
    admin_done = True
    if uname and not await defer_shop_reenable_to_hold(session, uname, include_shop=False):
        admin_done = await _set_admin_enabled(pg, uname, enabled=True)
    _back, failed, _kept = await bring_users_back(session, pg, parse_id_list(profile.billing_suspended_user_ids))
    profile.billing_suspended_user_ids = dump_id_list(failed) if failed else None
    profile.billing_access_pending = bool(failed) or not admin_done
    await session.commit()


def _record_return(session: AsyncSession, profile: ResellerProfile, *, notify: bool) -> None:
    """End the suspension in this transaction; ``billing_access_pending`` keeps the panel work for a retry."""
    profile.billing_suspended_at = None
    profile.billing_suspend_reason = None
    profile.billing_access_pending = True
    profile.billing_low_warned_at = None
    profile_id = int(profile.id)

    async def finish() -> None:
        await _return_after_commit(profile_id, notify=notify)

    run_after_commit(session, f"payg-return-{profile_id}", finish)


async def _return_after_commit(profile_id: int, *, notify: bool) -> None:
    """Bring a paid reseller back on the panel now instead of at the next scheduler pass."""
    # Local imports: the app session module builds the engine at import time; pasarguard as elsewhere here.
    from app.db.session import SessionLocal
    from app.services.pasarguard import get_pg

    async with SessionLocal() as session:
        profile = await session.get(ResellerProfile, profile_id)
        if profile is None or profile.billing_suspended_at is not None or not profile.billing_access_pending:
            return
        await _finish_return(session, get_pg(), profile, (profile.pg_admin_username or "").strip())
        if notify:
            await _notify_restored(session, profile)


async def suspend_payg_reseller(
    session: AsyncSession,
    profile: ResellerProfile,
    *,
    commit: bool = True,
) -> dict[str, int]:
    """Disable PG admin + cut all owned users when shop-wallet PAYG balance <= 0.

    Idempotent when already suspended. Returns counters.
    """
    stats = {"users_cut": 0, "already": 0, "errors": 0}
    if not is_payg(profile):
        return stats
    from app.services.billing import payg_available_balance

    bal = await payg_available_balance(session, profile)
    if bal > 0:
        return stats
    if profile.billing_suspended_at is not None:
        stats["already"] = 1
        return stats

    uname = (profile.pg_admin_username or "").strip()
    if not uname:
        profile.billing_suspended_at = datetime.now(timezone.utc)
        profile.billing_suspended_user_ids = "[]"
        if commit:
            await session.commit()
        await _notify_suspended(session, profile)
        return stats

    from app.services.pasarguard import get_pg

    # Saved before the panel is asked: a sale is refused from here on, and a retry knows what is left.
    profile.billing_suspended_at = datetime.now(timezone.utc)
    profile.billing_access_pending = True
    await _save(session, commit=commit)
    await _cut_suspended(session, get_pg(), profile, uname, stats, commit=commit)

    try:
        await _notify_suspended(session, profile)
    except Exception:
        logger.debug("suspend notify failed", exc_info=True)
    return stats


async def cut_shop_by_cap(session: AsyncSession, profile: ResellerProfile) -> bool:
    """Stop a shop that used up its own cap; False when it is already stopped or the cap changed meanwhile."""
    from app.services.pasarguard import get_pg

    claimed = await session.execute(
        update(ResellerProfile)
        .where(
            ResellerProfile.id == int(profile.id), ResellerProfile.billing_suspended_at.is_(None),
            ResellerProfile.usage_cap_used_bytes >= cast(ResellerProfile.usage_cap_gb, BigInteger) * BYTES_PER_GB,
        )
        .values(billing_suspended_at=datetime.now(timezone.utc), billing_suspend_reason=CUT_BY_CAP, billing_access_pending=True)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(profile)
    if claimed.rowcount != 1:
        return False
    stats = {"users_cut": 0, "errors": 0}
    await _cut_suspended(session, get_pg(), profile, (profile.pg_admin_username or "").strip(), stats, commit=True)
    await send_reseller_notice(session, int(profile.user_id), CAP_NOTICE)
    return True


async def return_from_cap(session: AsyncSession, profile: ResellerProfile, *, was_switched_off: bool = False) -> bool:
    """Bring back a shop only its cap had stopped; with an empty wallet it stays stopped for that."""
    from app.services.billing import payg_available_balance

    if not is_cut_by_cap(profile) or (is_cap_reached(profile) and not was_switched_off):
        return False
    if await payg_available_balance(session, profile) <= 0:
        profile.billing_suspend_reason = None
        await session.commit()
        await _notify_suspended(session, profile)
        return False
    _record_return(session, profile, notify=False)
    await session.commit()
    return True


async def _must_stay_cut(session: AsyncSession, profile: ResellerProfile) -> bool:
    """Whether a top-up is not enough: the wallet is still empty, or the shop's own cap is used up."""
    from app.services.billing import payg_available_balance

    if is_cut_by_cap(profile) or await payg_available_balance(session, profile) <= 0:
        return True
    if not is_cap_reached(profile) or not await caps_enabled(session):
        return False
    profile.billing_suspend_reason = CUT_BY_CAP
    shop_id = int(profile.user_id)

    async def tell() -> None:
        # Local import: the app session module builds the engine at import time.
        from app.db.session import SessionLocal

        async with SessionLocal() as own_session:
            await send_reseller_notice(own_session, shop_id, CAP_NOTICE)

    run_after_commit(session, f"cap-notice-{shop_id}", tell)
    return True


async def restore_payg_reseller(
    session: AsyncSession,
    profile: ResellerProfile,
    *,
    commit: bool = True,
    force: bool = False,
) -> dict[str, int]:
    """Re-enable PG admin + users previously cut by suspend.

    ``force`` lifts the suspension without a positive wallet balance, for a reseller
    leaving PAYG billing. It does not send the "top-up confirmed" notice.

    With ``commit=False`` the caller's transaction only records the return, and the panel is
    asked after that transaction commits: a rollback then leaves both sides suspended, and the
    rows the caller locked are not held while the panel answers.
    """
    stats = {"users_restored": 0, "skipped": 0, "errors": 0}
    if profile.billing_suspended_at is None:
        stats["skipped"] = 1
        return stats

    if not force and await _must_stay_cut(session, profile):
        await _save(session, commit=commit)
        stats["skipped"] = 1
        return stats

    if not commit:
        _record_return(session, profile, notify=not force)
        return stats

    uname = (profile.pg_admin_username or "").strip()
    from app.services.pasarguard import get_pg

    pg = get_pg()
    failed: list[int] = []
    admin_done = True
    if uname:
        # An owner's hold keeps the shop off; its release turns the admin back on.
        if not await defer_shop_reenable_to_hold(session, uname, include_shop=False):
            admin_done = await _set_admin_enabled(pg, uname, enabled=True)
        stats["users_restored"], failed, stats["skipped"] = await bring_users_back(
            session, pg, parse_id_list(profile.billing_suspended_user_ids)
        )
        stats["errors"] = len(failed) + int(not admin_done)

    profile.billing_suspended_at = None
    profile.billing_suspend_reason = None
    # Whoever the panel did not confirm stays listed; the scheduler asks again.
    profile.billing_suspended_user_ids = dump_id_list(failed) if failed else None
    profile.billing_access_pending = bool(stats["errors"])
    if profile.billing_low_warned_at is not None:
        profile.billing_low_warned_at = None
    await session.commit()

    if not force:
        try:
            await _notify_restored(session, profile)
        except Exception:
            logger.debug("restore notify failed", exc_info=True)
    return stats


async def min_topup_to_unsuspend(session: AsyncSession) -> int:
    """Minimum wallet credit required to clear PAYG suspension (= 2× warn threshold)."""
    thr = await get_low_balance_threshold(session)
    # Exactly 2× threshold (user asked); still ensure at least 1 toman when thr=0
    return max(1, 2 * max(0, int(thr)))


async def assert_topup_clears_suspend(
    session: AsyncSession,
    profile: ResellerProfile,
    amount: int,
) -> None:
    """When suspended, topup amount must be at least 2× warning threshold."""
    if profile.billing_suspended_at is None or is_cut_by_cap(profile):
        return
    need = await min_topup_to_unsuspend(session)
    if int(amount) < need:
        from app.services.billing import BillingError
        from app.services.formatting import format_toman

        raise BillingError(
            f"برای رفع مسدودی، حداقل {format_toman(need)} شارژ لازم است "
            f"(دو برابر آستانه هشدار)."
        )


async def maybe_restore_after_wallet_credit(
    session: AsyncSession,
    user_id: int,
    credit_amount: int,
    *,
    commit: bool = True,
) -> dict[str, int]:
    """Auto-unsuspend PAYG after a wallet credit iff amount ≥ 2× warn threshold.

    No-op when not PAYG, not suspended, or credit is below the minimum.
    """
    stats = {"restored": 0, "skipped": 0, "need": 0, "got": int(credit_amount or 0)}
    if int(credit_amount or 0) <= 0:
        stats["skipped"] = 1
        return stats

    from app.services.billing import ensure_payg_shop_wallet

    profile = (
        await session.execute(
            select(ResellerProfile).where(ResellerProfile.user_id == int(user_id))
        )
    ).scalar_one_or_none()
    if profile is None or not is_payg(profile):
        stats["skipped"] = 1
        return stats

    # Keep billing_balance mirrored to shop wallet after any credit
    try:
        _user, bal = await ensure_payg_shop_wallet(session, profile)
        profile.billing_balance = int(bal)
    except Exception:
        logger.debug("mirror billing after credit failed", exc_info=True)

    if profile.billing_suspended_at is None:
        if commit:
            await session.commit()
        stats["skipped"] = 1
        return stats

    need = await min_topup_to_unsuspend(session)
    stats["need"] = int(need)
    if int(credit_amount) < need:
        if commit:
            await session.commit()
        logger.info(
            "PAYG stay suspended reseller=%s credit=%s need=%s",
            user_id,
            credit_amount,
            need,
        )
        stats["skipped"] = 1
        return stats

    if commit:
        # Save the mirrored balance first, so its row lock is not held while the panel answers.
        await session.commit()
    result = await restore_payg_reseller(session, profile, commit=commit)
    if result.get("skipped"):
        stats["skipped"] = 1
    else:
        stats["restored"] = 1
    return stats


async def _notify_suspended(session: AsyncSession, profile: ResellerProfile) -> None:
    from app.db.models import BotUser
    from app.services.formatting import format_toman

    user = await session.get(BotUser, int(profile.user_id))
    if not user or not user.telegram_id:
        return
    need = await min_topup_to_unsuspend(session)
    from app.services.billing import payg_available_balance

    try:
        bal_now = await payg_available_balance(session, profile)
    except Exception:
        bal_now = int(user.wallet_balance or 0)
    text = (
        "🚫 <b>حساب نمایندگی شما مسدود شد</b>\n\n"
        "موجودی کیف پول شما برای پلن مصرفی صفر شده است.\n"
        "ادمین پاسارگارد و تمام سرویس‌های شما قطع شدند.\n\n"
        f"موجودی فعلی کیف پول: <b>{format_toman(bal_now)}</b>\n"
        f"برای رفع مسدودی، حداقل <b>{format_toman(need)}</b> شارژ کنید "
        "(دو برابر آستانه هشدار).\n"
        "پس از تأیید شارژ، حساب و سرویس‌ها بلافاصله فعال می‌شوند."
    )
    await _send_reseller_dm(session, int(profile.user_id), int(user.telegram_id), text)


async def _notify_restored(session: AsyncSession, profile: ResellerProfile) -> None:
    from app.db.models import BotUser
    from app.services.formatting import format_toman

    user = await session.get(BotUser, int(profile.user_id))
    if not user or not user.telegram_id:
        return
    bal = format_toman(int(user.wallet_balance or 0))
    text = (
        "✅ <b>مسدودی برداشته شد</b>\n\n"
        "شارژ تأیید شد — حساب و سرویس‌های شما دوباره فعال شدند.\n"
        f"موجودی کیف پول: <b>{bal}</b>"
    )
    await _send_reseller_dm(session, int(profile.user_id), int(user.telegram_id), text)


async def _send_reseller_dm(
    session: AsyncSession, reseller_user_id: int, telegram_id: int, text: str
) -> None:
    try:
        from app.bot import create_bot
        from app.services.reseller_bots import open_notify_bot_for_reseller

        shop_bot, owned = await open_notify_bot_for_reseller(session, int(reseller_user_id))
        bot = shop_bot
        close = owned
        if bot is None:
            bot = create_bot()
            close = True
        try:
            await bot.send_message(int(telegram_id), text, parse_mode="HTML", reply_markup=shop_panel_markup())
        finally:
            if close and bot is not None:
                await bot.session.close()
    except Exception:
        logger.debug("reseller DM failed", exc_info=True)


async def send_reseller_notice(session: AsyncSession, reseller_user_id: int, text: str) -> None:
    """Telegram notice to a reseller through their shop bot, else the main bot; best-effort."""
    from app.db.models import BotUser
    from app.services.platform_identity import deliverable_telegram_id

    user = await session.get(BotUser, int(reseller_user_id))
    telegram_id = deliverable_telegram_id(getattr(user, "telegram_id", None))
    if telegram_id is not None:
        await _send_reseller_dm(session, int(reseller_user_id), int(telegram_id), text)
