"""What a restore of one backup will do here, checked before anything changes.

The web panel, the setup wizard and the server script all show this report before the admin
confirms, so the conditions of a move (domain, .env, old server, login, versions) are known up
front instead of discovered after the restore. Nothing here writes or deletes anything.
"""

from __future__ import annotations

import ipaddress
import logging
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.services.backup import (
    BackupRestoreRefused,
    ensure_backup_not_newer,
    restore_paths,
    validate_backup_archive,
)
from app.services.backup_env import env_value
from app.services.backup_postgres import newest_restore_client
from app.services.backup_restore import RestoreRequest, disk_need, human_size
from app.services.numbers import to_fa_digits
from app.services.pg_client_tools import client_major_for
from app.services.ssl_precheck import resolve_host as _resolve

logger = logging.getLogger(__name__)

OK = "ok"
INFO = "info"
WARN = "warn"
BLOCK = "block"
WEB_LOGIN_MEMBER = "data/web_admin.json"
CERT_MEMBER = "data/certs/fullchain.pem"
ENV_MEMBER = "env/.env"
THIS_SERVER = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(slots=True)
class Check:
    level: str
    title: str
    detail: str = ""
    # Stable name and values of the check, for the server script's English wording.
    code: str = ""
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class BackupFacts:
    created_at: str
    app_version: str
    app_channel: str
    size: int
    include_env: bool
    public_host: str
    note: str


@dataclass(slots=True)
class Preflight:
    facts: BackupFacts | None
    checks: list[Check] = field(default_factory=list)
    # Set when the panel must be updated to this channel before the backup can be restored.
    update_channel: str | None = None

    @property
    def can_restore(self) -> bool:
        return self.facts is not None and not any(check.level == BLOCK for check in self.checks)

    def as_dict(self) -> dict[str, Any]:
        facts = self.facts
        return {
            "can_restore": self.can_restore,
            "update_channel": self.update_channel,
            "facts": None if facts is None else {
                "created_at": facts.created_at, "app_version": facts.app_version,
                "app_channel": facts.app_channel, "size": facts.size, "size_human": human_size(facts.size),
                "include_env": facts.include_env, "public_host": facts.public_host, "note": facts.note,
            },
            "checks": [
                {"level": c.level, "title": c.title, "detail": c.detail, "code": c.code, "params": c.params}
                for c in self.checks
            ],
        }


def _facts(zip_path: Path, manifest: dict[str, Any]) -> BackupFacts:
    host = (urlsplit(str(manifest.get("public_base_url") or "")).hostname or "").lower()
    channel = str(manifest.get("app_channel") or "").strip().lower()
    return BackupFacts(
        created_at=str(manifest.get("created_at") or ""), app_version=str(manifest.get("app_version") or "—"),
        app_channel=channel if channel in {"main", "dev"} else "", size=zip_path.stat().st_size,
        include_env=bool(manifest.get("include_env")), public_host=host, note=str(manifest.get("note") or "")[:200],
    )


def _members(zip_path: Path) -> set[str]:
    with zipfile.ZipFile(zip_path) as archive:
        return set(archive.namelist())


def _version_check(manifest: dict[str, Any], facts: BackupFacts) -> tuple[Check, str | None]:
    try:
        ensure_backup_not_newer(manifest)
    except BackupRestoreRefused as exc:
        channel = facts.app_channel or "main"
        return Check(BLOCK, "نسخهٔ پنل قدیمی‌تر از بکاپ است", str(exc), "version_newer",
                     {"backup_version": facts.app_version, "channel": channel}), channel
    return Check(OK, "نسخهٔ پنل با بکاپ سازگار است", f"بکاپ از نسخهٔ {facts.app_version}", "version_ok",
                 {"backup_version": facts.app_version}), None


def _tools_check(manifest: dict[str, Any]) -> Check:
    needed = client_major_for(manifest)
    installed = newest_restore_client()
    if installed is not None and installed >= needed:
        return Check(OK, "ابزار PostgreSQL آماده است", f"pg_restore نسخهٔ {to_fa_digits(installed)}",
                     "tools_ready", {"major": installed})
    return Check(
        INFO, "ابزار PostgreSQL خودکار نصب می‌شود",
        f"بکاپ با نسخهٔ {to_fa_digits(needed)} ساخته شده؛ هنگام ریستور فقط ابزار کلاینت همان نسخه نصب می‌شود "
        "و سرور دیتابیس دست نمی‌خورد. سرور باید به اینترنت دسترسی داشته باشد.",
        "tools_install", {"major": needed},
    )


def _disk_check(zip_path: Path, manifest: dict[str, Any]) -> Check:
    request = RestoreRequest(zip_path=zip_path, manifest=manifest, restore_env=True, actor="preflight")
    need, free = disk_need(request, restore_paths())
    detail = f"لازم: {human_size(need)} · آزاد: {human_size(free)}"
    space = {"need": need, "free": free}
    if free >= need:
        return Check(OK, "فضای دیسک کافی است", detail, "disk_ok", space)
    return Check(WARN, "فضای دیسک کم است",
                 detail + " · بکاپ‌های ایمنی قدیمی خودکار پاک می‌شوند؛ اگر کافی نباشد ریستور انجام نمی‌شود.",
                 "disk_low", space)


def _env_check(facts: BackupFacts, members: set[str]) -> Check:
    if facts.include_env:
        has_cert = CERT_MEMBER in members
        carried = "فایل .env و گواهی SSL" if has_cert else "فایل .env"
        return Check(OK, "تنظیمات و توکن ربات منتقل می‌شوند",
                     f"{carried} داخل بکاپ است؛ تنظیمات مخصوص این سرور (دیتابیس، پورت) دست نمی‌خورند.",
                     "env_included", {"with_cert": has_cert})
    return Check(
        WARN, "این بکاپ .env ندارد",
        "داده‌ها کامل منتقل می‌شوند، ولی توکن ربات، اتصال پاسارگارد و آدرس پنل همان تنظیمات فعلی این سرور می‌مانند. "
        "برای انتقال کامل به سرور جدید، از سرور قبلی بکاپ «شامل .env» بگیرید.",
        "env_missing",
    )


def _panel_host(zip_path: Path) -> str:
    """Host of the PasarGuard this backup's .env connects to; never the path, which may be a private one."""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            text = archive.read(ENV_MEMBER).decode("utf-8", errors="replace")
        return (urlsplit(env_value(text, "PG_BASE_URL") or "").hostname or "").lower()
    except (KeyError, OSError, ValueError, zipfile.BadZipFile):
        return ""


def _panel_check(facts: BackupFacts, panel_host: str) -> Check:
    """PasarGuard keeps its own data, so say what this backup lacks and which panel the bot talks to afterwards."""
    if not facts.include_env or not panel_host:
        after = "بعد از ریستور، ربات به همان پاسارگاردی وصل می‌ماند که الان در این سرور تنظیم شده است."
    elif panel_host in THIS_SERVER:
        after = "با تنظیمات این بکاپ (.env)، ربات به پاسارگارد روی همین سرور وصل می‌شود."
    else:
        after = f"با تنظیمات این بکاپ (.env)، ربات به پاسارگارد {panel_host} وصل می‌شود."
    return Check(
        WARN, "پاسارگارد در این بکاپ نیست",
        "کاربرها، گروه‌ها و نودهای پاسارگارد فقط در بکاپ خود پاسارگارد هستند. اگر پاسارگارد را هم از نو نصب "
        f"کرده‌اید، اول بکاپ خودش را در آن برگردانید و بعد این بکاپ را ریستور کنید. {after}",
        "panel_not_included", {"panel_host": panel_host if facts.include_env else ""},
    )


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _domain_check(facts: BackupFacts, members: set[str], server_ip: Callable[[], str]) -> Check | None:
    host = facts.public_host
    if not facts.include_env or not host or _is_ip(host):
        return None
    if CERT_MEMBER not in members:
        return Check(INFO, f"دامنهٔ {host} بدون گواهی منتقل می‌شود",
                     "پنل با آدرس فعلی این سرور باز می‌شود؛ بعد از ریستور از تنظیمات ← SSL برای دامنه گواهی بگیرید.",
                     "domain_no_cert", {"host": host})
    addresses = _resolve(host)
    ip = server_ip()
    where = {"host": host, "server_ip": ip}
    if ip and ip in addresses:
        return Check(OK, f"دامنهٔ {host} به این سرور اشاره می‌کند", f"IP این سرور: {ip}", "domain_ok", where)
    return Check(
        WARN, f"دامنهٔ {host} هنوز به این سرور اشاره نمی‌کند",
        f"IP این سرور {ip or 'نامشخص'} است. رکورد A دامنه را در DNS به این IP تغییر دهید؛ تا آن موقع پنل با "
        "https و IP همین سرور (با هشدار مرورگر) باز می‌شود و ربات از دامنه پیام نمی‌گیرد.",
        "domain_elsewhere", where,
    )


def _standing_checks(members: set[str]) -> list[Check]:
    checks = [
        Check(WARN, "ربات سرور قبلی را خاموش کنید",
              "اگر سرور قبلی با همین توکن روشن بماند، دو سرور هم‌زمان پیام‌ها و کارهای زمان‌بندی‌شده (یادآورها، "
              "تمدیدها) را اجرا می‌کنند. قبل از ریستور سرویس سرور قبلی را متوقف کنید.", "old_server"),
        Check(INFO, "بکاپ ایمنی گرفته می‌شود",
              "قبل از ریستور از وضعیت فعلی همین سرور بکاپ ایمنی ساخته می‌شود و اگر ریستور به هر دلیلی کامل نشود، "
              "همه‌چیز خودکار به حالت قبل برمی‌گردد.", "safety_backup"),
    ]
    if WEB_LOGIN_MEMBER in members:
        checks.insert(1, Check(INFO, "رمز ورود وب‌پنل عوض می‌شود",
                               "بعد از ریستور با نام کاربری و رمز وب‌پنل سرور قبلی وارد شوید.", "web_login"))
    return checks


def preflight(zip_path: Path, *, server_ip: Callable[[], str]) -> Preflight:
    """The report for ``zip_path``. Blocking (archive hashes, DNS, tool versions): run it in a thread."""
    ok, error, manifest = validate_backup_archive(zip_path)
    if not ok or manifest is None:
        return Preflight(None, [Check(BLOCK, "فایل بکاپ قابل ریستور نیست", error or "بکاپ نامعتبر", "invalid",
                                      {"error": error or ""})])
    facts = _facts(zip_path, manifest)
    members = _members(zip_path)
    version, update_channel = _version_check(manifest, facts)
    checks = [
        version, _tools_check(manifest), _disk_check(zip_path, manifest), _env_check(facts, members),
        _panel_check(facts, _panel_host(zip_path)),
    ]
    domain = _domain_check(facts, members, server_ip)
    if domain is not None:
        checks.append(domain)
    checks.extend(_standing_checks(members))
    return Preflight(facts, checks, update_channel)
