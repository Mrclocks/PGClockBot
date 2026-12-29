"""Referral validation and prompts for new bot registrations."""

from __future__ import annotations

import re

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.shop_membership import shop_member_clause


class ReferralRequired(ValueError):
    def __init__(self, ui: dict[str, str], *, invalid: bool = False):
        super().__init__("A valid referral is required to register")
        self.ui = ui
        self.invalid = invalid


REFERRAL_PREFIX = "ref_"
# Invite links people shared from the bot this shop was moved from: the referrer's Telegram id, which the move
# keeps as their referral code. Mirza and Faoxima send it bare; PasarguardBot adds a signature, which guards
# nothing here because the bare id is accepted as well.
_MOVED_LINK = re.compile(r"([1-9]\d{4,15})(?:-[0-9A-Fa-f]{12})?")


def referral_from_start_payload(payload: str | None) -> str | None:
    """The referral text of a ``/start`` payload; None when the payload is something else."""
    text = (payload or "").strip()
    if text.startswith(REFERRAL_PREFIX):
        return text[len(REFERRAL_PREFIX):].strip()
    return text if _MOVED_LINK.fullmatch(text) else None


def normalize_referral_code(raw: str | None) -> str:
    code = (raw or "").strip()
    if code.lower().startswith(REFERRAL_PREFIX):
        code = code[len(REFERRAL_PREFIX):]
    if moved := _MOVED_LINK.fullmatch(code):
        return moved.group(1)
    if not re.fullmatch(r"[A-Za-z0-9]{1,32}", code):
        return ""
    return code.upper()


async def find_registration_referrer(
    session: AsyncSession,
    raw_code: str | None,
    *,
    telegram_id: int,
    reseller_owner_id: int | None,
) -> BotUser | None:
    code = normalize_referral_code(raw_code)
    if not code:
        return None
    # A customer of this shop (attributed or a recorded member) or its owner; the club of
    # every bot the person uses shows them a link, so each link must work in its own bot.
    scope_filter = shop_member_clause(reseller_owner_id)
    if reseller_owner_id:
        scope_filter = or_(scope_filter, BotUser.id == reseller_owner_id)
    return await session.scalar(
        select(BotUser).where(
            BotUser.referral_code == code,
            BotUser.telegram_id != telegram_id,
            BotUser.is_blocked.is_(False),
            scope_filter,
        )
    )


def referral_required_outbound(ui: dict[str, str], *, invalid: bool = False) -> tuple[str, dict]:
    from app.services.rich_text import outbound_setting_text, rich_plain_text
    from app.services.users import DEFAULT_SETTINGS

    raw = ui.get("referral_required_text") or ""
    if not rich_plain_text(raw).strip():
        raw = DEFAULT_SETTINGS["referral_required_text"]
    append = "\n\nکد معرف معتبر نیست. کد معتبر همین فروشگاه را ارسال کنید." if invalid else ""
    return outbound_setting_text(raw, append=append)
