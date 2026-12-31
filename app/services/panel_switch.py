"""Check, before new PasarGuard connection fields are saved, that they lead to the panel the services live on.

Saving the address of a freshly installed panel would turn every sold service into a removed one and every
renewal into a refund. The fields are tried with their own client, so nothing changes until they are accepted.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.numbers import to_fa_digits
from app.services.panel_match import PanelUnreadable, match_panel
from app.services.pasarguard import PasarGuardClient
from app.services.pg_connection_form import (
    PgConnectionError,
    PgCredentials,
    connection_changed,
    is_checked,
    verify_pg_login,
)
from app.services.security_policy import assert_safe_pg_base_url

logger = logging.getLogger(__name__)

HOW_TO_GO_ON = "اگر با همین پنل ادامه می‌دهید، «با این پنل ادامه بده» را روشن کنید و دوباره ذخیره کنید."


class OtherPanel(PgConnectionError):
    """The login works, but the panel does not know the bot's services; saved only after the operator confirms it."""

    confirm = "other_panel"


@asynccontextmanager
async def _trial_client(credentials: PgCredentials, base_url: str) -> AsyncIterator[PasarGuardClient]:
    client = PasarGuardClient(
        username=credentials.username, password=credentials.password or None, api_key=credentials.api_key or None,
    )
    try:
        # Before any request: the saved address must not see the new credentials.
        await client.use_base(assert_safe_pg_base_url(base_url, resolve_dns=False))
        yield client
    finally:
        await client.close()


async def check_same_panel(
    session: AsyncSession, credentials: PgCredentials, *, base_url: str, allow_other_panel: object
) -> None:
    """Raise ``OtherPanel`` when the panel behind these fields is not known to hold the services."""
    if is_checked(allow_other_panel):
        return
    try:
        async with _trial_client(credentials, base_url) as client:
            match = await match_panel(session, client)
    except PanelUnreadable:
        logger.warning("the new panel connection could not be compared with the services", exc_info=True)
        raise OtherPanel(
            "ورود به پاسارگارد درست است، ولی کاربرهایش خوانده نشد و معلوم نیست همان پنل قبلی باشد. چیزی ذخیره نشد. "
            f"کمی بعد دوباره امتحان کنید. {HOW_TO_GO_ON}"
        ) from None
    if match.is_other_panel:
        raise OtherPanel(
            f"این پاسارگارد، پنل قبلی نیست: از {to_fa_digits(match.checked)} سرویس فعال ربات، "
            f"{to_fa_digits(match.found)} تا در آن پیدا شد. چیزی ذخیره نشد. اگر پاسارگارد را از نو نصب کرده‌اید، اول "
            "بکاپ خود پاسارگارد را در آن برگردانید. اگر پنل همان است، با ادمینی وارد شوید که همهٔ کاربرها را می‌بیند. "
            f"{HOW_TO_GO_ON}"
        )


async def checked_pg_username(
    session: AsyncSession, credentials: PgCredentials, *, base_url: str, saved: Mapping[str, str], allow_other_panel: object
) -> str:
    """The admin these fields sign in as; a changed connection must log in and lead to the same panel."""
    if credentials.username and not connection_changed(credentials, base_url, saved):
        return credentials.username
    # A login the panel refuses never replaces a working one; a key's admin is named by the panel.
    username = await verify_pg_login(credentials, base_url=base_url)
    await check_same_panel(session, credentials, base_url=base_url, allow_other_panel=allow_other_panel)
    return username
