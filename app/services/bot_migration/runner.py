"""The migration as the setup wizard drives it: take a file, check it against the panel, import it.

Progress lives in one private file, so a closed page or a restarted service picks up where it was. The check
and the import run in the background of this process; a restart in the middle leaves nothing half done,
because the import is a single database transaction. The uploaded file and the old bot's token are deleted as
soon as the import is in.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Coroutine
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db.session import SessionLocal
from app.services.backup_env import write_private_file
from app.services.bot_migration.bundle import Bundle, BundleError, ExportInfo, read_bundle, read_shop_wallets
from app.services.bot_migration.old_bot import old_bot_listens
from app.services.bot_migration.panel_access import PanelAccessError, check_panel_access
from app.services.bot_migration.panel_snapshot import PanelReadError, PanelSnapshot, read_panel
from app.services.bot_migration.progress import (
    BUNDLE_FILE,
    CHECKING,
    DONE,
    EMPTY,
    FALLBACK,
    FOLDER,
    IDENTITY_FILE,
    IMPORTING,
    READY,
    REPORT_FILE,
    RUNNING,
    SHOP_WALLETS_FILE,
    STATE_FILE,
    UPLOADED,
    load_state,
    old_bot_token,
    panel_connected,
    write_state,
)
from app.services.bot_migration.planning import Choices, MigrationPlan, build_plan
from app.services.bot_migration.report import group_issues, issues_csv
from app.services.bot_migration.shop_files import add_shop_wallets, load_shop_wallets, missing_shops, save_shop_wallets
from app.services.bot_migration.source_data import MAX_MONEY, SourceData
from app.services.bot_migration.transfer import drop_code
from app.services.bot_migration.writer import MigrationRefused, assert_empty_install, migration_done, write_plan
from app.services.pasarguard import PasarGuardError, get_pg, reset_pg
from app.services.setup_wizard import ensure_web_secret

logger = logging.getLogger(__name__)

UNEXPECTED = "کار به خطا خورد و هیچ چیزی ذخیره نشد؛ جزئیات در لاگ سرویس است."
BUSY = "یک مرحله در حال اجراست؛ تا پایان آن صبر کنید."
TEST_EXPORT = "این خروجی آزمایشی است و ربات قبلی هنوز روشن بود. برای انتقال، گزینهٔ ۲ دستور را اجرا کنید و فایل تازه بدهید."
NOT_CONFIRMED = "تأیید کنید که ربات قبلی پیش از گرفتن این فایل خاموش شده بود."
STILL_ON = (
    "وب‌هوک ربات قبلی هنوز در تلگرام ثبت است. اگر ربات روشن است، خاموشش کنید و خروجی تازه بگیرید. "
    "اگر خاموش است، فقط وب‌هوکش را پاک کنید: در مرورگر api.telegram.org/bot<توکن>/deleteWebhook را باز کنید و دوباره امتحان کنید."
)
NO_PANEL = "اول اتصال پنل پاسارگارد را در مراحل راه‌اندازی کامل کنید."

_task: asyncio.Task[None] | None = None
# A file is replaced and a step is started one at a time, so a step always works on the file its page showed.
_changing = asyncio.Lock()


class MigrationBusy(ValueError):
    """A step cannot start now; the message is safe to show."""


async def current_state() -> dict[str, Any]:
    """``load_state``, corrected by the database: an import that was saved right before a restart is done."""
    state = await asyncio.to_thread(load_state)
    if state["phase"] in {EMPTY, DONE, *RUNNING}:
        return state
    try:
        async with SessionLocal() as session:
            done = await migration_done(session)
    except SQLAlchemyError:
        logger.warning("migration marker unreadable", exc_info=True)
        return state
    if done is None:
        return state
    state = {"phase": DONE, "result": done, "issues": state.get("issues", [])}
    await asyncio.to_thread(_finish_files, state)
    return state


def _source_summary(data: SourceData, export: ExportInfo) -> dict[str, Any]:
    owned = sum(user.balance for user in data.users.values())
    shops = sum(sum(rep.shop_balances.values()) for rep in data.representatives.values())
    return {
        "source": data.kind, "users": len(data.users), "balance_total": owned + shops,
        "services": sum(1 for service in data.services if not service.is_removed),
        "representatives": len(data.representatives), "plans": len(data.plans),
        "is_bot_stopped": export.is_bot_stopped,
        "missing_shops": missing_shops(data),
        "exported_at": export.exported_at.isoformat() if export.exported_at else "",
    }


def _accept(received: Path) -> dict[str, Any]:
    bundle = read_bundle(received)
    FOLDER.mkdir(parents=True, exist_ok=True)
    os.replace(received, BUNDLE_FILE)
    BUNDLE_FILE.chmod(0o600)
    SHOP_WALLETS_FILE.unlink(missing_ok=True)
    write_private_file(IDENTITY_FILE, json.dumps({
        "token": bundle.identity.token, "username": bundle.identity.username, "admin_ids": bundle.identity.admin_ids,
    }))
    state = {
        "phase": UPLOADED, "summary": _source_summary(bundle.data, bundle.export), "has_identity": bool(bundle.identity.token),
        "received_at": datetime.now(timezone.utc).isoformat(),
    }
    write_state(state)
    drop_code()
    return state


async def accept_file(received: Path) -> None:
    """Read a received export and keep it; ``BundleError`` when it cannot be used. ``received`` is consumed."""
    try:
        async with _changing:
            if is_running():
                raise MigrationBusy(BUSY)
            if (await current_state())["phase"] == DONE:
                raise MigrationBusy("مهاجرت قبلاً انجام شده است.")
            await asyncio.to_thread(_accept, received)
    finally:
        await asyncio.to_thread(received.unlink, missing_ok=True)


def _accept_shop(received: Path, representative: int, state: dict[str, Any]) -> None:
    summary = state.get("summary") or {}
    waiting = summary.get("missing_shops") or []
    if all(shop["id"] != representative for shop in waiting):
        raise BundleError("نماینده را از فهرست انتخاب کنید.")
    wallets = read_shop_wallets(received)
    save_shop_wallets(representative, wallets)
    left = [shop for shop in waiting if shop["id"] != representative]
    total = int(summary.get("balance_total") or 0) + sum(wallets.values())
    # What an earlier check showed no longer holds.
    write_state({**state, "phase": UPLOADED, "error": "", "summary": {**summary, "missing_shops": left, "balance_total": total}})


async def accept_shop_file(received: Path, representative: int) -> None:
    """Add the wallets of one representative's bot, which came as a file of its own."""
    async with _changing:
        if is_running():
            raise MigrationBusy(BUSY)
        state = await current_state()
        if state["phase"] not in {UPLOADED, READY}:
            raise MigrationBusy("اول فایل ربات قبلی را بدهید.")
        await asyncio.to_thread(_accept_shop, received, representative, state)


def new_receive_path() -> Path:
    """A private place for a file that is still arriving."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    path = FOLDER / f"incoming-{time.time_ns()}.part"
    path.touch(mode=0o600, exist_ok=False)
    return path


def is_running() -> bool:
    return _task is not None and not _task.done()


def _launch(work: Coroutine[Any, Any, None]) -> None:
    global _task  # one migration per process; the reference also keeps the task alive
    _task = asyncio.create_task(work)


async def wait_until_idle() -> None:
    """For shutdown and tests: let the running step end."""
    if _task is not None:
        await asyncio.wait({_task})


def parse_choices(panel_codes: list[str], groups: list[str], gb_price: str, approve: str = "") -> Choices:
    """The check form's fields; ``ValueError`` with a safe message for a bad price."""
    text = (gb_price or "").strip().replace(",", "").replace("٬", "")
    if text and not text.isdecimal():
        raise ValueError("قیمت هر گیگ باید عدد صحیح باشد.")
    price = int(text or 0)
    if price > MAX_MONEY:
        raise ValueError("قیمت هر گیگ بیش از حد بزرگ است.")
    return Choices(
        panel_codes=frozenset(panel_codes) if panel_codes else None,
        group_ids=tuple(sorted({int(gid) for gid in groups if gid.isdecimal() and len(gid) < 10})), gb_price=price,
        approve_representatives=approve == "1",
    )


def _saved_choices(state: dict[str, Any]) -> Choices:
    saved = state.get("choices") or {}
    codes = saved.get("panel_codes")
    return Choices(
        panel_codes=frozenset(codes) if codes is not None else None, group_ids=tuple(saved.get("group_ids") or ()),
        gb_price=int(saved.get("gb_price") or 0), approve_representatives=saved.get("approve_representatives") is True,
    )


async def _prepare(choices: Choices) -> tuple[Bundle, PanelSnapshot, MigrationPlan]:
    bundle = await asyncio.to_thread(read_bundle, BUNDLE_FILE)
    add_shop_wallets(bundle.data, await asyncio.to_thread(load_shop_wallets))
    # The panel address was just typed into the wizard, so a client made before it must not be used.
    reset_pg()
    await check_panel_access(get_pg(), has_representatives=bool(bundle.data.representatives))
    panel = await read_panel(get_pg())
    url = get_settings().pg_base_url or ""
    plan = await asyncio.to_thread(build_plan, bundle.data, panel, choices, panel_url=url)
    return bundle, panel, plan


def _preview(plan: MigrationPlan, panel: PanelSnapshot, choices: Choices) -> dict[str, Any]:
    balances = plan.balances.values()
    needs_price = any(rep.gb_price <= 0 for rep in plan.representatives)
    return {
        "users": len(plan.users), "services": len(plan.services), "plans": len(plan.plans),
        "active_plans": sum(1 for planned in plan.plans if planned.is_active),
        "representatives": len(plan.data.representatives), "applications": len(plan.representatives),
        "orders": len(plan.orders), "topups": len(plan.topups),
        "credit_total": sum(amount for amount in balances if amount > 0),
        "debt_total": -sum(amount for amount in balances if amount < 0),
        "panels": [asdict(match) for match in plan.panels if match.is_supported],
        "groups": [{"id": gid, "name": name, "selected": gid in choices.group_ids} for gid, name in panel.groups.items()],
        "needs_groups": plan.needs_groups, "needs_price": needs_price, "gb_price": plan.gb_price,
        "approve_representatives": plan.approve_representatives,
        "blockers": plan.blockers,
    }


def _issue_rows(plan_issues: list[Any]) -> list[dict[str, Any]]:
    return [asdict(group) for group in group_issues(plan_issues)]


async def _run(phase: str, state: dict[str, Any], work: Coroutine[Any, Any, dict[str, Any]]) -> None:
    """Run one step and save how it ended; a failure returns to the page before it with a safe message."""
    try:
        finished = await work
    except (BundleError, PanelAccessError, PanelReadError, MigrationRefused, MigrationBusy) as exc:
        error = str(exc)
    except PasarGuardError as exc:
        logger.warning("migration step %s: panel error", phase, exc_info=True)
        error = exc.user_message(fallback="پنل پاسارگارد پاسخ نداد؛ دوباره امتحان کنید.")
    except Exception:  # noqa: BLE001 - background step of last resort: the page must learn that it ended
        logger.exception("migration step %s failed", phase)
        error = UNEXPECTED
    else:
        await asyncio.to_thread(write_state, finished)
        return
    await asyncio.to_thread(write_state, {**state, "phase": FALLBACK[phase], "error": error})


async def _check(state: dict[str, Any], choices: Choices) -> dict[str, Any]:
    async with SessionLocal() as session:
        await assert_empty_install(session)
    _bundle, panel, plan = await _prepare(choices)
    await asyncio.to_thread(write_private_file, REPORT_FILE, issues_csv(plan.issues))
    codes = [match.code for match in plan.panels if match.selected]
    return {
        **state, "phase": READY, "error": "", "preview": _preview(plan, panel, choices), "issues": _issue_rows(plan.issues),
        "choices": {"panel_codes": codes, "group_ids": list(choices.group_ids), "gb_price": choices.gb_price,
                    "approve_representatives": choices.approve_representatives},
    }


def _finish_files(state: dict[str, Any]) -> None:
    """The customer data and the token of the old bot do not stay on this server's disk."""
    write_state(state)
    for path in (BUNDLE_FILE, IDENTITY_FILE, SHOP_WALLETS_FILE):
        path.unlink(missing_ok=True)
    drop_code()


async def _import(state: dict[str, Any], choices: Choices) -> dict[str, Any]:
    _bundle, _panel, plan = await _prepare(choices)
    if await old_bot_listens(await asyncio.to_thread(old_bot_token)):
        raise MigrationBusy(STILL_ON)

    def progress(step: str) -> None:
        write_state({**state, "phase": IMPORTING, "step": step, "error": ""})

    async with SessionLocal() as session:
        result = await write_plan(session, plan, phone_secret=ensure_web_secret(), progress=progress)
    await asyncio.to_thread(write_private_file, REPORT_FILE, issues_csv(result.issues))
    finished = {"phase": DONE, "result": result.counts(), "issues": _issue_rows(result.issues), "approves_representatives": plan.approve_representatives}
    await asyncio.to_thread(_finish_files, finished)
    return finished


async def _start(phase: str, allowed: frozenset[str]) -> dict[str, Any]:
    if is_running():
        raise MigrationBusy(BUSY)
    state = await current_state()
    if state["phase"] not in allowed:
        raise MigrationBusy("اول فایل ربات قبلی را بدهید و بررسی را انجام دهید.")
    if not panel_connected():
        raise MigrationBusy(NO_PANEL)
    await asyncio.to_thread(write_state, {**state, "phase": phase, "step": "", "error": ""})
    return state


async def start_check(choices: Choices) -> None:
    async with _changing:
        state = await _start(CHECKING, frozenset({UPLOADED, READY}))
        _launch(_run(CHECKING, state, _check(state, choices)))


def _assert_final(state: dict[str, Any], *, is_confirmed_stopped: bool) -> None:
    """What the old bot sold after the export would be lost, so only an export of a stopped bot is imported."""
    was_stopped = (state.get("summary") or {}).get("is_bot_stopped")
    if was_stopped is False:
        raise MigrationBusy(TEST_EXPORT)
    if was_stopped is None and not is_confirmed_stopped:
        raise MigrationBusy(NOT_CONFIRMED)


async def start_import(*, is_confirmed_stopped: bool = False) -> None:
    """Import exactly what the last check showed the operator."""
    async with _changing:
        _assert_final(await current_state(), is_confirmed_stopped=is_confirmed_stopped)
        state = await _start(IMPORTING, frozenset({READY}))
        _launch(_run(IMPORTING, state, _import(state, _saved_choices(state))))


async def start_over() -> None:
    """Forget the file, for example to send a fresh export."""
    async with _changing:
        if is_running():
            raise MigrationBusy(BUSY)
        if (await current_state())["phase"] == DONE:
            raise MigrationBusy("مهاجرت انجام شده است.")
        for path in (BUNDLE_FILE, IDENTITY_FILE, SHOP_WALLETS_FILE, REPORT_FILE, STATE_FILE):
            await asyncio.to_thread(path.unlink, missing_ok=True)
