"""The one line about «اشتراک من» on a representative's home page: days and volume left.

It is the headline of the subscription page itself (``subscription_card``), so the two never disagree. The live usage
comes from the PasarGuard limits the home page has already read; nothing is asked from the panel a second time.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.billing import is_payg
from app.services.db_safe import rollback_quiet
from app.services.hand_added import LiveLimits
from app.services.pg_admin_subscription import get_subscription
from app.services.representative_desk import own_share
from app.services.reseller_package import AdminUsage, PackageOverview, assert_buys_from_the_platform
from app.services.subscription_card import SubscriptionCard, package_card, share_card, volume_left

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class HomeSubscription:
    # As ``SubscriptionCard.tone``: ok, warn or err.
    tone: str
    status: str
    text: str


def _line(card: SubscriptionCard, *parts: str) -> HomeSubscription:
    return HomeSubscription(card.tone, card.status, " · ".join(part for part in parts if part))


def _usage(limits: Mapping[str, Any] | None) -> AdminUsage | None:
    traffic, users = (limits or {}).get("traffic"), (limits or {}).get("users")
    if not traffic or not users:
        return None
    return AdminUsage(
        users=int(users["used"]), used_bytes=int(traffic["used"]),
        limits=LiveLimits(int(traffic.get("limit") or 0), int(users.get("limit") or 0)),
    )


async def _package_line(
    session: AsyncSession, profile: ResellerProfile, limits: Mapping[str, Any] | None
) -> HomeSubscription | None:
    username = (profile.pg_admin_username or "").strip()
    if not username or is_payg(profile):
        return None
    await assert_buys_from_the_platform(session, profile)
    sub = await get_subscription(session, username)
    if sub is None:
        return None
    overview = PackageOverview(sub=sub, current=None, generation=0, choices=[], usage=_usage(limits))
    card = package_card(overview, datetime.now(timezone.utc))
    return _line(card, card.headline, volume_left(card))


async def load_home_subscription(
    session: AsyncSession, staff: Mapping[str, Any], profile: ResellerProfile | None, limits: Mapping[str, Any] | None
) -> HomeSubscription | None:
    """The line for the signed-in representative; None for their staff and when there is no package to speak of."""
    try:
        if (share := await own_share(session, staff)) is not None:
            card = share_card(share)
            return _line(card, f"{card.headline} {card.caption}" if share.card.share.gb else card.headline)
        if staff.get("role") != "reseller" or profile is None:
            return None
        return await _package_line(session, profile, limits)
    except ValueError:
        # The package is sold by someone else: the subscription page says so, the home page stays quiet.
        return None
    except Exception:
        logger.exception("home subscription line failed")
        await rollback_quiet(session)
        return None
