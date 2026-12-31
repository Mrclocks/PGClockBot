"""pgclock backup / restore — thin wrappers over app.services.backup."""

from __future__ import annotations

from pathlib import Path

from app.cli.context import CliContext
from app.cli.output import CliError, header, human_size, info, kv, ok, terminal_text, warn
from app.cli.restore_report import BLOCKED_EXIT, check_backup, print_report, require_typed_confirm


def _bind_paths(ctx: CliContext) -> None:
    """Point backup module at the resolved install data dir."""
    import app.config as config
    from app.services import backup as backup_mod

    config.get_settings.cache_clear()
    # Do not rewrite ROOT_DIR (templates/code); only data + backup paths.
    config.DATA_DIR = ctx.data_dir
    backup_mod.DATA_DIR = ctx.data_dir
    backup_mod.BACKUP_DIR = ctx.data_dir / "backups"
    backup_mod.ROOT_DIR = ctx.root
    backup_mod.RESTORE_STATUS_FILE = ctx.data_dir / "backup_restore.json"


def cmd_backup(ctx: CliContext, *, note: str = "", include_env: bool = False) -> int:
    header("backup")
    _bind_paths(ctx)
    from app.services.backup import create_backup

    result = create_backup(
        note=note or "cli",
        include_env=include_env,
        created_by="cli",
    )
    if not result.get("ok"):
        raise CliError("Backup failed")
    ok(f"created {result.get('filename')}")
    kv("id", result.get("id"))
    kv("path", result.get("path"))
    kv("engine", result.get("db_engine"))
    kv("size", human_size(result.get("size")))
    kv("sha256", (result.get("sha256") or "")[:16] + "…")
    return 0


def cmd_restore(
    ctx: CliContext,
    *,
    backup_id: str,
    yes: bool = False,
    restore_env: bool = False,
    restart: bool = True,
) -> int:
    header("restore")
    if not backup_id:
        raise CliError("Usage: pgclock restore <backup_id> [--yes] [--env] [--no-restart]")
    _bind_paths(ctx)
    from app.services.backup import get_backup_path, list_backups, restore_backup

    path = get_backup_path(backup_id)
    if path is None:
        # Show available
        items = list_backups()[:10]
        warn("Backup not found. Recent backups:")
        for it in items:
            info(f"{it.get('id')}  {human_size(it.get('size'))}  {it.get('created_at')}")
        raise CliError(f"Unknown backup id: {backup_id}")

    if not yes:
        # --yes is for scripts that ran restore-check first; a person sees the report and types the word.
        report = check_backup(path)
        print_report(report)
        if not report.get("can_restore"):
            raise CliError("This backup cannot be restored here yet.", code=BLOCKED_EXIT)
        require_typed_confirm()
    result = restore_backup(
        path,
        restore_env=restore_env,
        safety_backup=True,
        restart=restart,
        actor="cli",
    )
    if not result.get("ok"):
        detail = result.get("error")
        raise CliError(f"Restore failed: {terminal_text(detail)}" if detail else "Restore failed")
    # The service's own message is Persian (it is shown in the web panel too).
    ok("restore complete")
    kv("safety_id", result.get("safety_id"))
    kv("restart", result.get("restart_scheduled"))
    return 0


def cmd_backup_open(ctx: CliContext, *, name: str) -> int:
    """Open an encrypted backup in data/backups/ next to it, so it can be checked and restored."""
    import getpass

    header("open encrypted backup")
    _bind_paths(ctx)
    from app.services.backup_crypto import SUFFIX, BackupPassphraseError, decrypt_file

    sealed = ctx.data_dir / "backups" / Path(name).name
    if not name.endswith(SUFFIX) or not sealed.is_file():
        raise CliError(f"No encrypted backup named {name!r} in {sealed.parent}")
    opened = sealed.with_name(sealed.name.removesuffix(SUFFIX))
    if opened.exists():
        info(f"{opened.name} is already there; using it")
        return 0
    try:
        decrypt_file(sealed, opened, getpass.getpass("  Backup passphrase: "))
    except BackupPassphraseError:
        raise CliError("The passphrase is wrong, or the file is incomplete or was changed.") from None
    ok(f"opened {opened.name}")
    return 0


def cmd_backup_list(ctx: CliContext) -> int:
    header("backups")
    _bind_paths(ctx)
    from app.services.backup import list_backups

    items = list_backups()
    if not items:
        info("No backups in data/backups/")
        return 0
    for it in items:
        print(
            f"  {it.get('id')}  {human_size(it.get('size')):>8}  "
            f"engine={it.get('app_version')}  {it.get('created_at')}"
        )
    # Also print db_engine from sidecar when present
    return 0


def _resolve_backup(ctx: CliContext, name: str) -> Path:
    _bind_paths(ctx)
    from app.services.backup import get_backup_path

    path = get_backup_path(name)
    if path is None:
        raise CliError(f"No backup named {name!r} in {ctx.data_dir / 'backups'}")
    return path


def cmd_restore_check(ctx: CliContext, *, name: str) -> int:
    """Print the pre-restore report of one backup; exit 3 when it cannot be restored here."""
    header("restore check")
    path = _resolve_backup(ctx, name)
    kv("file", path.name)
    report = check_backup(path)
    print_report(report)
    if not report.get("can_restore"):
        warn("This backup cannot be restored here yet.")
        return BLOCKED_EXIT
    ok("Ready to restore.")
    return 0


async def _finish_review() -> None:
    from app.db.session import SessionLocal
    from app.services.restore_decisions import end_review

    async with SessionLocal() as session:
        await end_review(session)


def cmd_restore_review(ctx: CliContext, *, finish: bool) -> int:
    """Show whether sales wait for the review after a restore; ``finish`` starts them."""
    import asyncio

    header("review after restore")
    _bind_paths(ctx)
    from app.services.restore_review import read_review

    review = read_review()
    if review is None:
        ok("no restore waits for a review")
        return 0
    kv("panel answered", "no" if review.get("panel_down") else "yes")
    for item in review.get("questions") or []:
        if item["kind"] == "panel":
            kv("wrong panel", f"it knows {item['found']} of {item['services']} services; restore PasarGuard's own backup "
                              "or correct its address")
            continue
        if item["kind"] == "plans":
            kv("plans", f"{len(item['rows'])} plans use a group or template PasarGuard does not have; decide in the web panel")
            continue
        kv(item["kind"], item["name"] or f"{len(item['rows'])} open orders or tasks")
    if not finish:
        info("Answer them in the web panel (/restore-review), or start work now with --finish.")
        return 0
    asyncio.run(_finish_review())
    ok("sales and background work start again")
    return 0
