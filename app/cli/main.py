"""pgclock — global CLI entrypoint."""

from __future__ import annotations

import argparse
import sys

from app.cli.context import CliContext
from app.cli.output import CliError, err

# Kept in step with ProxyRoute; listed here so building the parser does not import aiogram.
PROXY_ROUTES = ("telegram", "panel", "payment")
RESTORE_COMMANDS = frozenset({"restore", "restore-check", "restore-review"})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pgclock",
        description="PGClockBot global operations CLI",
    )
    p.add_argument(
        "--root",
        default="",
        help="Install directory (default: PGCLOCK_HOME or /usr/local/lib/pgclockbot/install_root)",
    )
    p.add_argument("--json", action="store_true", help="Reserved for machine output")

    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Install + service + health overview")
    sub.add_parser("start", help="Start systemd service")
    sub.add_parser("stop", help="Stop systemd service")
    sub.add_parser("restart", help="Restart systemd service")

    logs = sub.add_parser("logs", help="Show service logs")
    logs.add_argument("-f", "--follow", action="store_true", help="Follow journalctl")
    logs.add_argument("-n", "--lines", type=int, default=100, help="Number of lines")

    health = sub.add_parser("health", help="Probe local /health")
    health.add_argument("--detail", action="store_true", help="Hint for authenticated detail")

    bak = sub.add_parser("backup", help="Create a full backup archive")
    bak.add_argument("--note", default="cli", help="Backup note")
    bak.add_argument(
        "--with-env",
        action="store_true",
        help="Include .env (tokens/secrets) — opt-in; default excludes .env",
    )
    bak.add_argument(
        "--no-env",
        action="store_true",
        help="Deprecated alias: exclude .env (already the default)",
    )
    bak.add_argument("--list", action="store_true", help="List backups only")

    rst = sub.add_parser("restore", help="Restore from a backup id")
    rst.add_argument("backup_id", help="Backup id from data/backups/")
    rst.add_argument("-y", "--yes", action="store_true", help="Skip confirmation")
    rst.add_argument("--env", action="store_true", help="Also restore .env")
    rst.add_argument("--no-restart", action="store_true", help="Do not schedule service restart")

    chk = sub.add_parser("restore-check", help="Show what restoring a backup will do here")
    chk.add_argument("backup_id", help="Backup id or file name in data/backups/")

    rev_end = sub.add_parser("restore-review", help="After a restore: show what waits for the owner, or start work")
    rev_end.add_argument("--finish", action="store_true", help="Start sales and background work now")

    off = sub.add_parser("two-factor-off", help="Turn off the second login step (lost phone); default: the owner")
    off.add_argument("username", nargs="?", default="", help="Web username of a shop owner or staff member")
    opn = sub.add_parser("backup-open", help="Open an encrypted backup (.zip.enc) with its passphrase")
    opn.add_argument("name", help="File name in data/backups/")

    ssl = sub.add_parser("ssl", help="Panel certificate: status, check, issue, renew, ip, disable")
    ssl_sub = ssl.add_subparsers(dest="ssl_action", required=True)
    ssl_sub.add_parser("status", help="Certificate, expiry and the paths in .env")
    ssl_check = ssl_sub.add_parser("check", help="Check DNS and port 80 for a domain")
    ssl_check.add_argument("domain")
    ssl_issue = ssl_sub.add_parser("issue", help="Issue a Let's Encrypt certificate and turn HTTPS on")
    ssl_issue.add_argument("domain")
    ssl_issue.add_argument("--email", required=True)
    ssl_sub.add_parser("renew", help="Renew the Let's Encrypt certificate now")
    ssl_ip = ssl_sub.add_parser("ip", help="Temporary self-signed certificate for the server IP")
    ssl_ip.add_argument("--ip", default="", help="IPv4 address (default: detected)")
    ssl_sub.add_parser("disable", help="Turn HTTPS off")

    proxy = sub.add_parser("proxy", help="Outbound proxy for Telegram, the panel and payments")
    proxy_sub = proxy.add_subparsers(dest="proxy_action", required=True)
    proxy_sub.add_parser("status", help="How each route connects")
    proxy_set = proxy_sub.add_parser("set", help="Set a route's proxy; the address is read from stdin")
    proxy_set.add_argument("route", choices=PROXY_ROUTES)
    proxy_clear = proxy_sub.add_parser("clear", help="Connect a route directly again")
    proxy_clear.add_argument("route", choices=(*PROXY_ROUTES, "all"))

    sub.add_parser("migrate", help="Apply Alembic migrations")

    rev = sub.add_parser("shop-review", help="List or assign services whose selling shop is unknown")
    rev.add_argument("action", choices=("list", "assign"))
    rev.add_argument("--service", type=int, default=0, help="Service id (assign)")
    rev.add_argument("--shop", default="", help="Shop owner's user id, or 'platform' (assign)")

    doc = sub.add_parser("doctor", help="Run read-only diagnostics (OK/WARN/FAIL)")
    doc.add_argument(
        "--json",
        action="store_true",
        dest="doctor_json",
        help="Machine-readable JSON report",
    )
    return p


def _run_restore(ctx: CliContext, args: argparse.Namespace) -> int:
    from app.cli import backup_cmds  # deferred like every command: keeps `pgclock status` fast

    if args.command == "restore-check":
        return backup_cmds.cmd_restore_check(ctx, name=args.backup_id)
    if args.command == "restore-review":
        return backup_cmds.cmd_restore_review(ctx, finish=bool(args.finish))
    return backup_cmds.cmd_restore(
        ctx, backup_id=args.backup_id, yes=bool(args.yes), restore_env=bool(args.env), restart=not bool(args.no_restart),
    )


def _run_proxy(ctx: CliContext, args: argparse.Namespace) -> int:
    from app.cli import proxy_cmds  # deferred like every command: keeps `pgclock status` fast

    if args.proxy_action == "set":
        return proxy_cmds.cmd_proxy_set(ctx, route=args.route)
    if args.proxy_action == "clear":
        return proxy_cmds.cmd_proxy_clear(ctx, route=args.route)
    return proxy_cmds.cmd_proxy_status(ctx)


def _run_ssl(ctx: CliContext, args: argparse.Namespace) -> int:
    from app.cli import ssl_cmds  # deferred like every command: keeps `pgclock status` fast

    action = args.ssl_action
    if action == "check":
        return ssl_cmds.cmd_ssl_check(ctx, domain=args.domain)
    if action == "issue":
        return ssl_cmds.cmd_ssl_issue(ctx, domain=args.domain, email=args.email)
    if action == "ip":
        return ssl_cmds.cmd_ssl_ip(ctx, ip=args.ip)
    handlers = {"status": ssl_cmds.cmd_ssl_status, "renew": ssl_cmds.cmd_ssl_renew, "disable": ssl_cmds.cmd_ssl_disable}
    return handlers[action](ctx)


def main(argv: list[str] | None = None) -> int:
    import os

    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)

    # build_context chdirs into the install root; always restore caller cwd
    # (keeps pytest source-guard suites and nested CLI invocations sane).
    prev_cwd = os.getcwd()
    try:
        from app.cli.context import build_context

        ctx = build_context(root=args.root or None, json_mode=bool(args.json))

        cmd = args.command
        if cmd == "status":
            from app.cli.service_cmds import cmd_status

            return cmd_status(ctx)
        if cmd == "start":
            from app.cli.service_cmds import cmd_start

            return cmd_start(ctx)
        if cmd == "stop":
            from app.cli.service_cmds import cmd_stop

            return cmd_stop(ctx)
        if cmd == "restart":
            from app.cli.service_cmds import cmd_restart

            return cmd_restart(ctx)
        if cmd == "logs":
            from app.cli.service_cmds import cmd_logs

            return cmd_logs(ctx, follow=bool(args.follow), lines=int(args.lines))
        if cmd == "health":
            from app.cli.service_cmds import cmd_health

            return cmd_health(ctx, detail=bool(args.detail))
        if cmd == "backup":
            from app.cli.backup_cmds import cmd_backup, cmd_backup_list

            if args.list:
                return cmd_backup_list(ctx)
            return cmd_backup(
                ctx,
                note=args.note,
                include_env=bool(args.with_env) and not bool(args.no_env),
            )
        if cmd in RESTORE_COMMANDS:
            return _run_restore(ctx, args)
        if cmd == "two-factor-off":
            from app.cli.login_cmds import cmd_two_factor_off

            return cmd_two_factor_off(ctx, username=args.username)
        if cmd == "backup-open":
            from app.cli.backup_cmds import cmd_backup_open

            return cmd_backup_open(ctx, name=args.name)
        if cmd == "ssl":
            return _run_ssl(ctx, args)
        if cmd == "proxy":
            return _run_proxy(ctx, args)
        if cmd == "migrate":
            from app.cli.migrate_cmds import cmd_migrate

            return cmd_migrate(ctx)
        if cmd == "shop-review":
            from app.cli.shop_review_cmds import cmd_shop_review_assign, cmd_shop_review_list

            if args.action == "list":
                return cmd_shop_review_list(ctx)
            if not args.service or not args.shop:
                raise CliError("assign needs --service and --shop")
            return cmd_shop_review_assign(ctx, service_id=args.service, shop=args.shop)
        if cmd == "doctor":
            from app.cli.doctor_cmds import cmd_doctor

            if getattr(args, "doctor_json", False):
                ctx.json_mode = True
            return cmd_doctor(ctx)

        parser.error(f"unknown command: {cmd}")
        return 2
    except CliError as e:
        err(str(e))
        return int(e.code)
    except KeyboardInterrupt:
        err("Interrupted")
        return 130
    except Exception as e:
        err(f"Unexpected error: {e}")
        return 1
    finally:
        try:
            os.chdir(prev_cwd)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
