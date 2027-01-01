"""Block, message and «تست دوباره» actions on the customers listed as trial users.

Both actions only ever reach customers who took a trial from the acting shop. Blocking is
a flag on the person, so it also stops them in every other shop and stays with the
platform Owner; a shop can message its own trial takers through its own bot.
"""

from __future__ import annotations

from dataclasses import dataclass

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    CampaignRecipient,
    MarketingPreference,
    TargetedCampaign,
    TrialClaim,
)
from app.services.campaigns import clean_campaign_text
from app.services.message_buttons import shop_may_link
from app.services.platform_identity import is_explicit_owner_staff
from app.services.table_bulk import MAX_BULK, bulk_toggle_block, parse_bulk_ids
from app.services.staff_audit import actor_from_staff, add_staff_action
from app.services.trial_quota import reopen_trials, resettable_clause, trial_rules, trial_shop_key
from app.services.trial_state import is_buyer_clause
from app.services.trial_users import trial_orders_subquery
from app.services.users import get_all_settings

SELECTED_AUDIENCE = "selected"
ACTOR_LIMIT = 128


@dataclass(slots=True)
class RetrialResult:
    reset: int
    refused: int


@dataclass(slots=True)
class BlockResult:
    changed: int
    refused: int


async def trial_taker_ids(session: AsyncSession, *, shop_id: int | None, user_ids: list[int]) -> set[int]:
    """The requested ids that took a trial from this shop; every other id is dropped."""
    if not user_ids:
        return set()
    trials = trial_orders_subquery(shop_id)
    rows = await session.scalars(select(trials.c.user_id).where(trials.c.user_id.in_(user_ids)))
    return {int(uid) for uid in rows.all()}


def _actor_label(staff: dict) -> str:
    return str(staff.get("username") or staff.get("bot_user_id") or "operator")[:ACTOR_LIMIT]


async def block_trial_users(
    session: AsyncSession, *, staff: dict, shop_id: int | None, user_ids: list[int], block: bool
) -> BlockResult:
    """Block or unblock trial takers; only the platform Owner may, because the flag is global."""
    if not is_explicit_owner_staff(staff):
        raise ValueError("مسدود کردن فقط برای مالک پلتفرم مجاز است")
    wanted = parse_bulk_ids(user_ids)
    allowed = await trial_taker_ids(session, shop_id=shop_id, user_ids=wanted)
    ids = [uid for uid in wanted if uid in allowed]
    changed, refused = await bulk_toggle_block(session, staff, ids, block=block) if ids else (0, 0)
    return BlockResult(changed=changed, refused=refused + len(wanted) - len(ids))


async def _campaign_for_key(session: AsyncSession, shop_id: int | None, request_key: str) -> TargetedCampaign | None:
    shop_clause = TargetedCampaign.reseller_id.is_(None) if shop_id is None else TargetedCampaign.reseller_id == int(shop_id)
    return await session.scalar(select(TargetedCampaign).where(TargetedCampaign.request_key == request_key, shop_clause))


async def message_trial_users(
    session: AsyncSession, *, staff: dict, shop_id: int | None, user_ids: list[int], text: str,
    request_key: str | None = None,
) -> TargetedCampaign:
    """Queue one message to the chosen trial takers through the shop's own bot.

    Customers who blocked or opted out of marketing are left out of the snapshot; the
    sender checks both again at send time. A repeated ``request_key`` of the same shop returns
    the campaign it already created instead of queuing a second one.
    """
    if request_key and (existing := await _campaign_for_key(session, shop_id, request_key)):
        return existing
    body = clean_campaign_text(text, allow_links=await shop_may_link(session, shop_id))
    wanted = parse_bulk_ids(user_ids)
    allowed = await trial_taker_ids(session, shop_id=shop_id, user_ids=wanted)
    opted_out = select(MarketingPreference.user_id).where(
        MarketingPreference.shop_key == (shop_id or 0), MarketingPreference.enabled.is_(False)
    )
    recipients = list(
        (
            await session.scalars(
                select(BotUser.id)
                .where(
                    BotUser.id.in_(allowed or {0}),
                    BotUser.is_blocked.is_(False),
                    BotUser.id.not_in(opted_out),
                )
                .order_by(BotUser.id)
                .limit(MAX_BULK)
            )
        ).all()
    )
    if not recipients:
        raise ValueError("گیرنده‌ای که پیام بازاریابی بپذیرد پیدا نشد")
    campaign = TargetedCampaign(
        reseller_id=shop_id,
        audience=SELECTED_AUDIENCE,
        days=1,
        text=body,
        is_html=True,
        status="running",
        created_by=_actor_label(staff),
        request_key=request_key,
    )
    session.add(campaign)
    try:
        await session.flush()
    except IntegrityError:
        # A concurrent call with the same key won the unique index: hand back its campaign.
        await session.rollback()
        if request_key and (existing := await _campaign_for_key(session, shop_id, request_key)):
            return existing
        raise
    session.add_all([CampaignRecipient(campaign_id=campaign.id, user_id=uid) for uid in recipients])
    await session.commit()
    return campaign


async def reset_trials(session: AsyncSession, *, staff: dict, shop_id: int | None, user_ids: list[int]) -> RetrialResult:
    """Let the chosen trial takers of this shop take a trial now; their past orders and services stay.

    Only a customer who never bought here: a buyer is no longer a trial lead. Who is blocked, still on a
    trial, or free to take one anyway is refused too.
    """
    wanted = parse_bulk_ids(user_ids)
    reset = 0
    if wanted:
        now = datetime.now(timezone.utc)
        rules = trial_rules(await get_all_settings(session, reseller_id=shop_id))
        trials = trial_orders_subquery(shop_id)
        targets = (
            select(TrialClaim.id)
            .join(BotUser, BotUser.id == TrialClaim.user_id)
            .join(trials, trials.c.user_id == BotUser.id)
            .where(
                TrialClaim.shop_key == trial_shop_key(shop_id), BotUser.id.in_(wanted),
                ~is_buyer_clause(shop_id, BotUser.id),
                resettable_clause(shop_id, BotUser.id, rules, now),
            )
        )
        reset = await reopen_trials(session, targets.scalar_subquery(), rules, now)
    if reset:
        add_staff_action(session, actor_from_staff(staff, shop_id=shop_id), action="trial_reset",
                         target_type="customer", target_id=None, reason=f"{reset} کاربر")
    await session.commit()
    return RetrialResult(reset=reset, refused=len(wanted) - reset)
