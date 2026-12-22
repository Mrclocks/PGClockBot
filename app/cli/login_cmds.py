"""Recover a panel login whose second step cannot be passed any more (lost phone and recovery codes)."""

from __future__ import annotations

import asyncio

from app.cli.context import CliContext
from app.cli.output import CliError, header, info, ok


async def _turn_off(username: str) -> tuple[str, bool]:
    from app.db.session import SessionLocal
    from app.services.two_factor import turn_off
    from app.services.web_sessions import account_by_username

    async with SessionLocal() as session:
        account = "admin" if not username else await account_by_username(session, username)
        if account is None:
            raise CliError(f"No web login named {username!r}")
        return account, await turn_off(session, account)


def cmd_two_factor_off(ctx: CliContext, *, username: str) -> int:
    header("two-step login")
    account, was_on = asyncio.run(_turn_off(username.strip()))
    if was_on:
        ok(f"turned off for {account}; the password alone signs in now")
    else:
        info(f"it is not on for {account}")
    return 0
