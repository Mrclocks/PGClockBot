"""The bot form that starts the next period of a sub-representative with one of its parent's packages."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.form_wizard import BotContext, Choice, Step, Wizard, register_wizard
from app.bot.handlers.reseller_reps import EXPECTED_AMOUNT, PRICE_UNKNOWN, package_line, paid_note
from app.services import representative_desk as desk
from app.services.date_display import format_date
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.representative_shares import ShareError

logger = logging.getLogger(__name__)

# The renewal the form was opened for; a second «ثبت» of the same form renews nothing.
GENERATION = "_generation"


async def _family_card(session: AsyncSession, staff: Any, values: dict[str, Any]) -> tuple[Any, desk.ChildCard]:
    family = await desk.managed_family(session, staff, int(values["principal_id"]))
    return family, await desk.child_card(session, family)


async def _generation(session: AsyncSession, staff: Any, values: dict[str, Any]) -> dict[str, Any]:
    return {GENERATION: (await _family_card(session, staff, values))[1].generation}


async def _package_choices(session: AsyncSession, staff: Any, values: dict[str, Any]) -> list[Choice]:
    family, card = await _family_card(session, staff, values)
    listed = await desk.packages_for(session, family, card.package_id)
    return [Choice(str(package.id), f"{package.name} · {package_line(package)}") for package in listed]


async def _cost(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    """The cost below a PAYG representative; the same amount is sent back, so a changed price is refused."""
    values.pop(EXPECTED_AMOUNT, None)
    try:
        family, card = await _family_card(session, staff, values)
        offer = await desk.offer_for(session, staff, family)
        package = await desk.package_of_parent(session, family, int(values["package"]))
    except (ShareError, PrincipalLifecycleError):
        logger.info("price of a renewal is unknown", exc_info=True)
        return PRICE_UNKNOWN
    if offer is None:
        return ""
    values[EXPECTED_AMOUNT] = desk.renewal_price(offer, card, package)
    return paid_note(package.gb, values[EXPECTED_AMOUNT])


async def _renew(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    try:
        done = await desk.renew(
            session, staff, int(values["principal_id"]), package_id=int(values["package"]), generation=int(values[GENERATION]),
            expected_amount=values.get(EXPECTED_AMOUNT),
        )
    except PrincipalLifecycleError as exc:
        raise ValueError(exc.message) from exc
    end = f"پایان: {format_date(done.ends_at)}" if done.ends_at else "تا پایان اشتراک نمایندهٔ بالادست کار می‌کند."
    return f"تمدید شد؛ {end}" + ("" if done.applied else "\nپاسارگارد هنوز تأیید نکرده و خودکار تکرار می‌شود.")


def renewal_wizard(
    key: str, authorize: Callable[[AsyncSession, BotContext], Awaitable[Any]], back: Callable[[Any], str]
) -> Wizard:
    return register_wizard(Wizard(
        key=key, title="تمدید زیرمجموعه", intro=desk.RENEW_EFFECT,
        steps=(Step("package", "پلن", "با کدام پلن تمدید شود؟", load_choices=_package_choices),),
        authorize=authorize, submit=_renew, back=back, load_initial=_generation, load_summary=_cost,
    ))
