"""The second stage of the panel update: put an unpacked new version in place, or leave the old one.

The panel starts this module from the new version's own files (``python -m app.services.update_runner``
with the unpacked version as working directory), so a fix to these steps takes effect in the same update
that ships it. It therefore imports only the standard library and stdlib-only ``app`` modules; it must
never import ``app.config`` or anything that reads settings, because the unpacked version has no
``.env`` and no ``data``.

The command line is a contract with every released first stage: keep ``--protocol 1`` and its
arguments working, and add a new protocol number rather than changing them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.connection_monitor_install_update import setup_updated_monitor_core
from app.services.update_boot_guard import BOOT_MARKER_NAME
from app.util_which import env_with_path, which

logger = logging.getLogger(__name__)

RUNNER_PROTOCOL = 1
EXIT_READY = 0
EXIT_FAILED = 1
EXIT_UNSUPPORTED = 2
STATUS_LOG_LIMIT = 100

STEPS = [
    ("prepare", "آماده‌سازی", 5),
    ("backup", "پشتیبان‌گیری", 15),
    ("fetch", "ارتباط با گیت‌هاب", 35),
    ("deps", "نصب وابستگی‌ها", 55),
    ("pull", "اعمال کد", 80),
    ("restart", "راه‌اندازی مجدد سرویس", 95),
    ("done", "تمام شد", 100),
]

# pip's own defaults retry a blocked package index for many minutes; the panel fails in about one.
PIP_TIMEOUT_SEC = 600
PIP_NETWORK_ARGS = ("--timeout", "20", "--retries", "2")
PACKAGES_FAILED_MESSAGE = (
    "پکیج‌های پایتون نسخهٔ جدید نصب نشد و کد فعلی دست نخورد؛ پنل با همین نسخه کار می‌کند. "
    "اگر سرور از سرویس پنل به PyPI دسترسی ندارد، آپدیت را از ترمینال سرور با «pgclock update» بزنید. ({detail})"
)
BACKUP_TIMEOUT_SEC = 20 * 60
SKIP_BACKUP_ENV = "PGCLOCK_SKIP_BACKUP"
BACKUP_FAILED_MESSAGE = (
    "بکاپ دیتابیس پیش از آپدیت ساخته نشد و کد فعلی دست نخورد؛ پنل با همین نسخه کار می‌کند. "
    "از تنظیمات ← بکاپ یک بکاپ دستی بسازید تا علت را ببینید، بعد دوباره آپدیت کنید. ({detail})"
)
# The restart replaces the running process, so a new version that cannot even be imported would leave the
# panel down. This check runs in a child process before the restart.
STARTUP_CHECK_TIMEOUT_SEC = 180
_STARTUP_CHECK_SCRIPT = (
    "import os;"
    "os.environ.setdefault('DATABASE_URL', 'postgresql+asyncpg://pgclock:import-check@127.0.0.1:5432/pgclock');"
    "import app.main, app.bot, app.api.app"
)
_KEEP_ON_OVERLAY = {".env", "data", ".venv", ".git"}
_BOOT_GUARD_FILE = Path("app") / "services" / "update_boot_guard.py"


class UpdateStepError(RuntimeError):
    """An expected failure; its text is shown to the admin as the update's error."""


class StatusFile:
    """``data/panel_update.json``, which the update page polls; shared by both stages and the panel."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def replace(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
            return data

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.read()
            current.update(patch)
            return self.replace(current)

    def log(self, line: str) -> None:
        with self._lock:
            current = self.read()
            entries = list(current.get("log") or [])
            entries.append(f"{datetime.now(timezone.utc).astimezone().strftime('%H:%M:%S')} {line}")
            current["log"] = entries[-STATUS_LOG_LIMIT:]
            self.replace(current)

    def step(self, key: str, message: str | None = None) -> None:
        meta = next((step for step in STEPS if step[0] == key), None)
        if not meta:
            return
        self.update({
            "state": "running" if key != "done" else "done",
            "step_key": key,
            "step": meta[1],
            "percent": meta[2],
            "message": message or meta[1],
        })
        self.log(message or meta[1])


def last_line(text: str | None, limit: int = 200) -> str:
    lines = (text or "").strip().splitlines()
    return lines[-1][:limit] if lines else ""


def run_command(cmd: list[str], *, cwd: Path, timeout: int = 300,
                extra_env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run a command with a PATH that finds system binaries under systemd; never raises."""
    exe = cmd[0]
    if "/" not in exe and not Path(exe).exists():
        resolved = which(exe)
        if not resolved:
            return 1, f"دستور «{exe}» روی سرور پیدا نشد (PATH ناقص است)"
        cmd = [resolved, *cmd[1:]]
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                              env=env_with_path(DEBIAN_FRONTEND="noninteractive", GIT_TERMINAL_PROMPT="0",
                                                **(extra_env or {})))
    except FileNotFoundError as exc:
        return 1, f"فایل/دستور پیدا نشد: {exc.filename or exc}"
    except subprocess.TimeoutExpired:
        return 1, "timeout"
    except OSError as exc:
        return 1, str(exc)
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def python_bin(root: Path) -> str:
    venv_python = root / ".venv" / "bin" / "python"
    return str(venv_python) if venv_python.exists() else sys.executable


@dataclass(slots=True)
class UpdateJob:
    root: Path
    source: Path
    git: str | None
    git_ref: str | None
    previous_head: str | None
    status: StatusFile
    code_switched: bool = False


def _requirements_digest(requirements: Path) -> str | None:
    try:
        return hashlib.sha256(requirements.read_bytes()).hexdigest()
    except OSError:
        return None


def pip_install(root: Path, requirements: Path) -> tuple[int, str]:
    """Install ``requirements`` into the panel's interpreter; skipped when the venv already has them."""
    if not requirements.is_file():
        return 0, "no requirements.txt"
    hash_file = root / ".venv" / ".requirements.sha256"
    digest = _requirements_digest(requirements)
    try:
        if digest and hash_file.is_file() and hash_file.read_text(encoding="utf-8").strip() == digest:
            return 0, "requirements unchanged — skipped pip"
    except OSError:
        logger.debug("could not read the requirements hash", exc_info=True)
    command = [python_bin(root), "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-input",
               *PIP_NETWORK_ARGS, "-r", str(requirements)]
    code, out = run_command(command, cwd=root, timeout=PIP_TIMEOUT_SEC)
    if code == 0 and digest:
        try:
            hash_file.parent.mkdir(parents=True, exist_ok=True)
            hash_file.write_text(digest + "\n", encoding="utf-8")
        except OSError:
            logger.debug("could not store the requirements hash", exc_info=True)
    return code, out


def install_packages(job: UpdateJob) -> None:
    """Install the new version's packages while the current code is still on disk.

    A version whose packages are missing cannot start, so a failure here stops the update before any
    file changes and the running panel stays as it is.
    """
    job.status.step("deps", "نصب پکیج‌های نسخهٔ جدید…")
    code, out = pip_install(job.root, job.source / "requirements.txt")
    if code != 0:
        raise UpdateStepError(PACKAGES_FAILED_MESSAGE.format(detail=last_line(out)))
    job.status.log(last_line(out) or "پکیج‌های نسخهٔ جدید نصب شد")


def backup_database(job: UpdateJob) -> None:
    """Back the database up with the installed version's own CLI, before anything changes.

    The new version migrates the database when it starts; without this copy there would be no way back.
    """
    if os.environ.get(SKIP_BACKUP_ENV) == "1":
        job.status.log("بکاپ دیتابیس به‌درخواست مدیر سرور رد شد")
        return
    job.status.step("backup", "بکاپ دیتابیس پیش از آپدیت…")
    command = [python_bin(job.root), "-m", "app.cli", "--root", str(job.root), "backup", "--note", "pre-update"]
    code, out = run_command(command, cwd=job.root, timeout=BACKUP_TIMEOUT_SEC,
                            extra_env={"PYTHONPATH": str(job.root)})
    if code != 0:
        raise UpdateStepError(BACKUP_FAILED_MESSAGE.format(detail=last_line(out)))
    job.status.log("بکاپ دیتابیس در data/backups ذخیره شد")


def git_switch(job: UpdateJob) -> bool:
    """Check out the fetched channel tip; False to copy the unpacked files instead."""
    if not (job.git and job.git_ref):
        return False
    branch = job.git_ref.split("/", 1)[-1]
    job.status.step("pull", f"دریافت کد ({job.git_ref})…")
    for command in (["checkout", "-f", "-B", branch, job.git_ref], ["reset", "--hard", job.git_ref]):
        code, out = run_command([job.git, *command], cwd=job.root, timeout=120)
        if code != 0:
            job.status.log(f"{command[0]} ناموفق — کپی فایل‌ها: {(out or '')[:160]}")
            return False
    run_command([job.git, "clean", "-fd", "--exclude=.env", "--exclude=data", "--exclude=.venv",
                 "--exclude=.env.bak.*"], cwd=job.root, timeout=60)
    job.status.log(f"کد با {job.git_ref} همگام شد")
    return True


def overlay_files(job: UpdateJob) -> None:
    """Copy the unpacked version over the install directory, keeping settings, data and the venv."""
    job.status.step("pull", "اعمال فایل‌ها…")
    copied = 0
    for path in job.source.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(job.source)
        top = rel.parts[0] if rel.parts else ""
        if top in _KEEP_ON_OVERLAY or top.startswith(".env.bak"):
            continue
        dest = job.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        copied += 1
    job.status.log(f"تعداد فایل به‌روز شده: {copied}")


def restore_previous_code(job: UpdateJob) -> bool:
    """Put the commit from before the update back; only possible on a git install."""
    if not (job.git and job.previous_head):
        return False
    code, _ = run_command([job.git, "reset", "--hard", job.previous_head], cwd=job.root, timeout=120)
    return code == 0


def verify_new_code(job: UpdateJob) -> None:
    """Refuse to restart into code that cannot be imported."""
    job.status.step("deps", "بررسی راه‌اندازی کد جدید…")
    code, out = run_command([python_bin(job.root), "-c", _STARTUP_CHECK_SCRIPT], cwd=job.root,
                            timeout=STARTUP_CHECK_TIMEOUT_SEC)
    if code == 0:
        job.status.log("بررسی راه‌اندازی کد جدید موفق بود")
        return
    detail = last_line(out, 160) or "بدون پیام"
    job.status.log(f"کد جدید بالا نمی‌آید: {detail}")
    raise UpdateStepError(f"کد جدید روی این سرور بالا نمی‌آید. ({detail})")


def _boot_marker(job: UpdateJob) -> Path:
    return job.root / "data" / BOOT_MARKER_NAME


def arm_boot_guard(job: UpdateJob) -> None:
    """Before the code changes: if the process dies halfway or the new code never starts, boot rolls back.

    Only a version that ships the guard reads the marker; an older one would leave it behind, and a later
    version would then take it for its own update.
    """
    if not (job.git and job.previous_head and (job.source / _BOOT_GUARD_FILE).is_file()):
        return
    marker = _boot_marker(job)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"previous_head": job.previous_head, "boots": 0}), encoding="utf-8")


def disarm_boot_guard(job: UpdateJob) -> None:
    _boot_marker(job).unlink(missing_ok=True)


def _failure_message(job: UpdateJob, exc: BaseException) -> str:
    if not job.code_switched:
        detail = str(exc) if isinstance(exc, UpdateStepError) else f"{type(exc).__name__}: {exc}"
        return detail if "کد فعلی دست نخورد" in detail else f"آپدیت ناموفق بود و کد فعلی دست نخورد. ({detail[:240]})"
    restored = restore_previous_code(job)
    if restored:
        disarm_boot_guard(job)
    outcome = "کد قبلی برگردانده شد و سرویس ریستارت نشد" if restored else (
        "سرویس ریستارت نشد و فایل‌ها به حالت قبل برنگشتند؛ آپدیت را از ترمینال با «bash pgclock.sh update» بزنید")
    detail = str(exc) if isinstance(exc, UpdateStepError) else f"{type(exc).__name__}: {exc}"
    return f"آپدیت ناموفق بود؛ {outcome}. ({detail[:240]})"


def apply_update(job: UpdateJob) -> None:
    """Backup and packages first, then the code, then the checks; a failure after the switch restores the old commit."""
    backup_database(job)
    install_packages(job)
    arm_boot_guard(job)
    job.code_switched = True
    if not git_switch(job):
        overlay_files(job)
    verify_new_code(job)
    try:
        setup_updated_monitor_core(job.root, runner=run_command, log=job.status.log)
    except Exception as exc:  # optional core: anything it raises is reported, never fatal to the old code
        raise UpdateStepError(f"آماده‌سازی نسخهٔ جدید ناموفق بود. ({str(exc)[:160]})") from exc


def run(job: UpdateJob) -> tuple[int, str]:
    """Apply the update and return the exit code and the message for the admin."""
    try:
        apply_update(job)
    except Exception as exc:  # the result file is the only report the first stage gets
        return EXIT_FAILED, _failure_message(job, exc)
    return EXIT_READY, "کد جدید آماده است"


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="update_runner")
    parser.add_argument("--protocol", type=int, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--git", default="")
    parser.add_argument("--git-ref", default="")
    parser.add_argument("--previous-head", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    result: dict[str, Any] = {"protocol": RUNNER_PROTOCOL}
    if args.protocol != RUNNER_PROTOCOL:
        code, message = EXIT_UNSUPPORTED, f"protocol {args.protocol} is not supported"
    else:
        # Written before anything changes, so the first stage can tell "never ran" from "stopped halfway".
        args.result.write_text(json.dumps({**result, "outcome": "started"}), encoding="utf-8")
        job = UpdateJob(root=args.root, source=args.source, git=args.git or None, git_ref=args.git_ref or None,
                        previous_head=args.previous_head or None,
                        status=StatusFile(args.root / "data" / "panel_update.json"))
        code, message = run(job)
    result.update(outcome={EXIT_READY: "ready", EXIT_FAILED: "failed"}.get(code, "unsupported"), message=message)
    args.result.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
