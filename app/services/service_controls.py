"""Which self-service controls a customer's service offers: transfer, freeze, and adding a service bought elsewhere.

The rules live in ``service_transfer``, ``service_freeze`` and ``service_import``; this module only
reads them for one service (or one shop) and reports what the Mini App should offer, so a button is
never shown that the action would refuse for a reason known in advance.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.service_freeze import BUTTON_RESUME, freeze_button, open_freeze
from app.services.service_freeze_settings import STATUS_FROZEN, freeze_policy
from app.services.service_import import SETTING_KEY as IMPORT_KEY
from app.services.service_import_config import shows_in_services
from app.services.service_transfer import BUTTON_CANCEL, transfer_button
from app.services.service_transfer_settings import DEEPLINK_PREFIX, transfer_policy
from app.services.users import on


@dataclass(frozen=True, slots=True)
class FreezeState:
    """An open pause of the service: ``frozen`` while paused, else it is being paused or resumed."""

    frozen: bool
    resume_by: datetime | None


@dataclass(frozen=True, slots=True)
class ServiceControls:
    transfer: str | None  # ``start``, ``cancel`` or None (not offered)
    transfer_hours: int
    freeze: str | None  # ``pause``, ``resume`` or None
    freeze_days: tuple[int, ...]
    freeze_state: FreezeState | None

    def as_dict(self) -> dict[str, Any]:
        state = self.freeze_state
        return {
            "transfer": self.transfer,
            "transfer_hours": self.transfer_hours,
            "freeze": self.freeze,
            "freeze_days": list(self.freeze_days),
            "freeze_state": None if state is None else {
                "frozen": state.frozen,
                "resume_by": state.resume_by.isoformat() if state.resume_by else None,
            },
        }


async def service_controls(session: AsyncSession, service: UserService, ui: Mapping[str, Any]) -> ServiceControls:
    """The transfer and freeze controls of a service the caller already checked is the customer's."""
    # An open link can always be cancelled, even after the shop turned transfers off.
    transfer = await transfer_button(session, service, ui)
    policy = freeze_policy(ui)
    freeze = await freeze_button(session, service, ui)
    row = await open_freeze(session, int(service.id))
    state = None if row is None else FreezeState(frozen=row.status == STATUS_FROZEN, resume_by=row.resume_by)
    # A paused service cannot be handed on; the transfer would refuse it.
    if state is not None and transfer != BUTTON_CANCEL:
        transfer = None
    return ServiceControls(
        transfer=transfer,
        transfer_hours=transfer_policy(ui).link_hours,
        freeze=freeze,
        freeze_days=tuple(policy.day_choices()) if freeze and freeze != BUTTON_RESUME else (),
        freeze_state=state,
    )


def import_enabled(ui: Mapping[str, Any]) -> bool:
    """The shop accepts services bought outside the bot (the link itself is checked on import)."""
    return on(str(ui.get(IMPORT_KEY, "0")))


def import_offered(ui: Mapping[str, Any]) -> bool:
    """«سرویس‌های من» shows the add button: importing is on and placed there."""
    return import_enabled(ui) and shows_in_services(ui)


def transfer_link(bot_username: str, token: str) -> str:
    """The link the recipient opens in the same bot; acceptance happens there."""
    return f"https://t.me/{bot_username}?start={DEEPLINK_PREFIX}{token}"
