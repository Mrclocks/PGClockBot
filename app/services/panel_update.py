from __future__ import annotations

"""In-panel self-update with persisted progress for the web UI."""

import hashlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.config import DATA_DIR, ROOT_DIR
from app.services.connection_monitor_install_update import setup_updated_monitor_core
from app.services.update_channel import channel_branch, channel_label_fa, get_update_channel, set_deployed_channel
from app.services.update_database_guard import (
    UNSUPPORTED_DATABASE_MESSAGE,
    installed_database_url,
    is_supported_database_url,
)
from app.services.updates import check_github_update, clear_update_cache, is_newer, local_version

logger = logging.getLogger(__name__)

STATUS_FILE = DATA_DIR / "panel_update.json"
_LOCK = threading.RLock()
_THREAD: threading.Thread | None = None

# systemd often has a short PATH — resolve absolute binaries
from app.util_which import env_with_path, which as _which


def _repo_root() -> Path:
    """Prefer ROOT_DIR; walk up if .git lives in a parent (unusual installs)."""
    candidates = [ROOT_DIR, Path.cwd()]
    for base in candidates:
        try:
            cur = base.resolve()
        except Exception:
            cur = base
        for _ in range(6):
            if (cur / ".git").exists() and (cur / "requirements.txt").exists():
                return cur
            if (cur / ".git").exists() and (cur / "run.py").exists():
                return cur
            if cur.parent == cur:
                break
            cur = cur.parent
    return ROOT_DIR.resolve()


def _env_with_path() -> dict[str, str]:
    return env_with_path(
        DEBIAN_FRONTEND="noninteractive",
        GIT_TERMINAL_PROMPT="0",
    )

STEPS = [
    ("prepare", "آماده‌سازی", 5),
    ("backup", "پشتیبان‌گیری", 15),
    ("fetch", "ارتباط با گیت‌هاب", 35),
    ("deps", "نصب وابستگی‌ها", 55),
    ("pull", "اعمال کد", 80),
    ("restart", "راه‌اندازی مجدد سرویس", 95),
    ("done", "تمام شد", 100),
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_status() -> dict[str, Any]:
    return {
        "state": "idle",  # idle | running | done | error
        "percent": 0,
        "step": "",
        "step_key": "",
        "message": "آماده برای آپدیت",
        "log": [],
        "started_at": None,
        "finished_at": None,
        "from_version": local_version(),
        "to_version": None,
        "error": None,
        "awaiting_restart": False,
        "restart_required": False,
        "pre_boot_id": None,
    }


def _replace_status(data: dict[str, Any]) -> dict[str, Any]:
    """Overwrite status file entirely (does not merge with previous)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATUS_FILE)
        return data


def read_status() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not STATUS_FILE.exists():
        return _default_status()
    try:
        data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _default_status()
        base = _default_status()
        base.update(data)
        return base
    except Exception:
        return _default_status()


def write_status(patch: dict[str, Any]) -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        cur = read_status()
        cur.update(patch)
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATUS_FILE)
        return cur


def _append_log(line: str) -> None:
    with _LOCK:
        cur = read_status()
        log = list(cur.get("log") or [])
        log.append(f"{datetime.now().astimezone().strftime('%H:%M:%S')} {line}")
        cur["log"] = log[-100:]
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATUS_FILE)


def _set_step(key: str, message: str | None = None) -> None:
    meta = next((s for s in STEPS if s[0] == key), None)
    if not meta:
        return
    write_status(
        {
            "state": "running" if key != "done" else "done",
            "step_key": key,
            "step": meta[1],
            "percent": meta[2],
            "message": message or meta[1],
        }
    )
    _append_log(message or meta[1])


def _run(cmd: list[str], *, cwd: Path | None = None, timeout: int = 300) -> tuple[int, str]:
    try:
        # Resolve first token if it's a bare command name
        exe = cmd[0]
        if "/" not in exe and not Path(exe).exists():
            resolved = _which(exe)
            if not resolved:
                return 1, f"دستور «{exe}» روی سرور پیدا نشد (PATH ناقص است)"
            cmd = [resolved, *cmd[1:]]
        proc = subprocess.run(
            cmd,
            cwd=str(cwd or _repo_root()),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_env_with_path(),
        )
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return proc.returncode, out
    except FileNotFoundError as e:
        return 1, f"فایل/دستور پیدا نشد: {e.filename or e}"
    except subprocess.TimeoutExpired:
        return 1, "timeout"
    except Exception as e:
        return 1, str(e)


def _python_bin() -> str:
    root = _repo_root()
    venv_py = root / ".venv" / "bin" / "python"
    if venv_py.exists():
        return str(venv_py)
    return sys.executable


# pip's own defaults retry a blocked package index for many minutes; the panel fails in about one.
PIP_TIMEOUT_SEC = 600
PIP_NETWORK_ARGS = ("--timeout", "20", "--retries", "2")
PACKAGES_FAILED_MESSAGE = (
    "پکیج‌های پایتون نسخهٔ جدید نصب نشد و کد فعلی دست نخورد؛ پنل با همین نسخه کار می‌کند. "
    "اگر سرور از سرویس پنل به PyPI دسترسی ندارد، آپدیت را از ترمینال سرور با «pgclock update» بزنید. ({detail})"
)


def _requirements_digest(requirements: Path) -> str | None:
    try:
        return hashlib.sha256(requirements.read_bytes()).hexdigest()
    except OSError:
        return None


def _pip_install(requirements: Path) -> tuple[int, str]:
    """Install ``requirements`` into the panel's interpreter; skipped when the venv already has them."""
    if not requirements.is_file():
        return 0, "no requirements.txt"
    hash_file = _repo_root() / ".venv" / ".requirements.sha256"
    digest = _requirements_digest(requirements)
    try:
        if digest and hash_file.is_file() and hash_file.read_text(encoding="utf-8").strip() == digest:
            return 0, "requirements unchanged — skipped pip"
    except OSError:
        logger.debug("could not read the requirements hash", exc_info=True)
    command = [_python_bin(), "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-input",
               *PIP_NETWORK_ARGS, "-r", str(requirements)]
    code, out = _run(command, timeout=PIP_TIMEOUT_SEC)
    if code == 0 and digest:
        try:
            hash_file.parent.mkdir(parents=True, exist_ok=True)
            hash_file.write_text(digest + "\n", encoding="utf-8")
        except OSError:
            logger.debug("could not store the requirements hash", exc_info=True)
    return code, out


def _last_line(text: str | None, limit: int = 200) -> str:
    lines = (text or "").strip().splitlines()
    return lines[-1][:limit] if lines else ""


def _install_packages(requirements: Path) -> None:
    """Install the new version's packages while the current code is still on disk.

    A version whose packages are missing cannot start, so a failure here stops the update before
    any file changes and the running panel stays as it is.
    """
    _set_step("deps", "نصب پکیج‌های نسخهٔ جدید…")
    code, out = _pip_install(requirements)
    if code != 0:
        raise RuntimeError(PACKAGES_FAILED_MESSAGE.format(detail=_last_line(out)))
    _append_log(_last_line(out) or "پکیج‌های نسخهٔ جدید نصب شد")


def _restart_service() -> tuple[bool, str]:
    """Schedule an automatic restart using the freshest on-disk code possible."""
    note = ""

    # 1) Prefer a fresh interpreter process so we never use a stale imported module
    #    after git pull / archive overlay during in-panel update.
    try:
        script = ROOT_DIR / "scripts" / "panel_restart.py"
        py = sys.executable or "python3"
        if script.is_file():
            proc = subprocess.Popen(
                [py, str(script), "--delay", "3.5", "--reason", "panel update"],
                cwd=str(ROOT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
                env=_env_with_path(),
            )
            try:
                out_b, _ = proc.communicate(timeout=8)
                out = (out_b or b"").decode("utf-8", errors="replace").strip()
            except subprocess.TimeoutExpired:
                # Still running — restart was likely armed; do not kill it.
                out = "restart helper still running"
            if out:
                _append_log(out.splitlines()[-1][:240])
            if proc.poll() in (None, 0):
                return True, out.splitlines()[-1] if out else "ریستارت سرویس زمان‌بندی شد"
            note = out or f"panel_restart exit {proc.returncode}"
            _append_log(note[:240])
    except Exception as exc:
        logger.exception("panel_restart.py spawn failed")
        note = str(exc)
        _append_log(f"spawn restart script: {note[:200]}")

    # 2) Same-process helpers (reload from disk)
    try:
        import importlib

        from app.services import service_control as sc

        sc = importlib.reload(sc)
        helper_ok, helper_msg = sc.ensure_restart_helper()
        if helper_msg:
            _append_log(helper_msg)
        ok, note2 = sc.restart_panel_service(reason="panel update", delay_sec=3.5)
        if ok:
            return True, note2
        note = note2 or note
        _append_log(note or "ریستارت از service_control ناموفق")
    except Exception as exc:
        logger.exception("panel update restart failed")
        note = str(exc)
        _append_log(f"خطا در ریستارت: {note[:200]}")

    # 3) Hard fallback: under systemd Restart=always, exiting the process is enough.
    try:
        if os.environ.get("INVOCATION_ID") or os.environ.get("NOTIFY_SOCKET"):

            def _die() -> None:
                time.sleep(3.5)
                try:
                    os.kill(os.getpid(), signal.SIGTERM)
                except Exception:
                    logger.debug("_die: ignored failure", exc_info=True)
                os._exit(0)

            threading.Thread(target=_die, name="panel-update-die", daemon=False).start()
            return True, "ریستارت از طریق systemd زمان‌بندی شد"
    except Exception as exc:
        _append_log(f"fallback ریستارت ناموفق: {exc}")

    return False, note or (
        "ریستارت خودکار ممکن نشد — روی سرور: sudo systemctl restart pgclockbot"
    )


def _git_bin() -> str | None:
    return _which("git")


def _ensure_git() -> str | None:
    """Locate git; if missing and we are root, try apt install once."""
    git = _git_bin()
    if git:
        return git
    try:
        is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    except Exception:
        is_root = False
    if not is_root:
        return None
    apt = _which("apt-get")
    if not apt:
        return None
    _append_log("git پیدا نشد — تلاش برای نصب با apt…")
    code, out = _run([apt, "install", "-y", "git"], timeout=300)
    if code != 0:
        _append_log((out or "apt install git ناموفق")[:200])
        return None
    git = _git_bin()
    if git:
        _append_log(f"git نصب شد: {git}")
    return git


# The restart replaces the running process, so a new version that cannot even be imported would leave the
# panel down with nothing left to roll it back. This check runs in a child process before the restart.
STARTUP_CHECK_TIMEOUT_SEC = 180
_STARTUP_CHECK_SCRIPT = (
    "import os;"
    "os.environ.setdefault('DATABASE_URL', 'postgresql+asyncpg://pgclock:import-check@127.0.0.1:5432/pgclock');"
    "import app.main, app.bot, app.api.app"
)


def _current_head(git: str | None, root: Path) -> str | None:
    """The commit now checked out, kept to restore it when the new code does not start."""
    if not git or not (root / ".git").exists():
        return None
    code, out = _run([git, "rev-parse", "HEAD"], cwd=root, timeout=30)
    head = out.strip().splitlines()[-1] if out.strip() else ""
    return head if code == 0 and len(head) >= 7 else None


def _verify_new_code(root: Path, *, git: str | None, previous_head: str | None) -> None:
    """Refuse to restart into code that cannot be imported; put the previous commit back when it is known."""
    code, out = _run([_python_bin(), "-c", _STARTUP_CHECK_SCRIPT], cwd=root, timeout=STARTUP_CHECK_TIMEOUT_SEC)
    if code == 0:
        _append_log("بررسی راه‌اندازی کد جدید موفق بود")
        return
    detail = (out or "").strip().splitlines()[-1:] or ["بدون پیام"]
    _append_log(f"کد جدید بالا نمی‌آید: {detail[0][:200]}")
    restored = False
    if git and previous_head:
        reset_code, _ = _run([git, "reset", "--hard", previous_head], cwd=root, timeout=120)
        restored = reset_code == 0
    outcome = (
        "کد قبلی برگردانده شد و سرویس ریستارت نشد"
        if restored
        else "سرویس ریستارت نشد و فایل‌ها به حالت قبل برنگشتند؛ آپدیت را از ترمینال با «bash pgclock.sh update» بزنید"
    )
    raise RuntimeError(f"کد جدید روی این سرور بالا نمی‌آید؛ {outcome}. ({detail[0][:160]})")


def _archive_url(ref: str | None) -> tuple[str, str]:
    """The GitHub zip of a branch (default ``main``) or a release tag like ``v3.0.3``, and its label."""
    from app.version import GITHUB_REPO

    ref_name = (ref or "main").strip() or "main"
    if ref_name.startswith(("v", "V")) or _looks_like_version(ref_name):
        tag = ref_name if ref_name.startswith(("v", "V")) else f"v{ref_name.lstrip('vV')}"
        return f"https://github.com/{GITHUB_REPO}/archive/refs/tags/{tag}.zip", tag
    return f"https://github.com/{GITHUB_REPO}/archive/refs/heads/{ref_name}.zip", ref_name


def _download_archive(ref: str | None, workdir: Path) -> Path:
    """Download and unpack the new version into ``workdir``; the install directory is not touched."""
    url, label = _archive_url(ref)
    _append_log(f"دانلود آرشیو گیت‌هاب ({label})…")
    req = Request(url, headers={"User-Agent": "PGClockBot-Panel-Update"})
    try:
        with urlopen(req, timeout=120) as resp:
            data = resp.read()
    except (URLError, HTTPError, TimeoutError, OSError) as e:
        raise RuntimeError(f"دانلود آرشیو ناموفق: {e}") from e
    if not data or len(data) < 1000:
        raise RuntimeError("آرشیو دانلودشده خالی یا ناقص است")
    if len(data) > 200 * 1024 * 1024:
        raise RuntimeError("آرشیو آپدیت بیش از حد بزرگ است")
    zpath = workdir / "src.zip"
    zpath.write_bytes(data)
    unpacked = workdir / "src"
    with zipfile.ZipFile(zpath, "r") as zf:
        # Reject zip-slip / oversized archives before extraction
        max_uncompressed = 512 * 1024 * 1024
        total = 0
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise RuntimeError("آرشیو آپدیت مسیر ناامن دارد")
            total += max(0, int(info.file_size or 0))
            if total > max_uncompressed:
                raise RuntimeError("حجم آرشیو آپدیت بیش از حد مجاز است")
        zf.extractall(unpacked)
    extracted = [p for p in unpacked.iterdir() if p.is_dir() and p.name != "__MACOSX"]
    if not extracted:
        raise RuntimeError("محتوای آرشیو پیدا نشد")
    return extracted[0]


def _overlay_archive(src: Path, root: Path) -> None:
    """Copy the unpacked version over the install directory, keeping settings, data and the venv."""
    preserve_top = {".env", "data", ".venv", ".git"}
    copied = 0
    for path in src.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(src)
        if rel.parts and rel.parts[0] in preserve_top:
            continue
        if rel.parts and str(rel.parts[0]).startswith(".env.bak"):
            continue
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        copied += 1
    _append_log(f"تعداد فایل به‌روز شده: {copied}")


def _looks_like_version(value: str | None) -> bool:
    from app.services.updates import normalize_version_tag

    return bool(normalize_version_tag(value))


def _read_local_version_file(root: Path) -> str | None:
    ver_file = root / "VERSION"
    if not ver_file.exists():
        return None
    try:
        return ver_file.read_text(encoding="utf-8").strip().splitlines()[0].strip() or None
    except Exception:
        return None


def _finish_ok(message: str, *, awaiting_restart: bool = False, restart_required: bool = False) -> None:
    pre_boot = None
    if awaiting_restart:
        try:
            from app.runtime import BOOT_ID

            pre_boot = BOOT_ID
        except Exception:
            pre_boot = None
    write_status(
        {
            "state": "error" if restart_required else "done",
            "percent": 100,
            "step_key": "done" if not awaiting_restart else "restart",
            "step": "تمام شد" if not awaiting_restart else "راه‌اندازی مجدد سرویس",
            "message": message,
            "finished_at": _now(),
            "error": message if restart_required else None,
            "awaiting_restart": bool(awaiting_restart),
            "restart_required": bool(restart_required),
            "pre_boot_id": pre_boot,
        }
    )
    _append_log(message)
    clear_update_cache()


def _finish_error(err: Exception | str) -> None:
    msg = str(err)
    if isinstance(err, Exception):
        logger.exception("panel update failed: %s", msg)
    else:
        logger.error("panel update failed: %s", msg)
    write_status(
        {
            "state": "error",
            "message": msg,
            "error": msg,
            "finished_at": _now(),
            "awaiting_restart": False,
        }
    )
    _append_log(f"خطا: {msg}")


def _begin_status(target_version: str | None) -> None:
    write_status(
        {
            "state": "running",
            "percent": 0,
            "error": None,
            "finished_at": None,
            "started_at": _now(),
            "from_version": local_version(),
            "to_version": target_version,
            "log": [],
            "awaiting_restart": False,
            "restart_required": False,
            "pre_boot_id": None,
            "step": "",
            "step_key": "",
            "message": "شروع آپدیت…",
        }
    )


def _backup_env(root: Path) -> None:
    _set_step("backup", "پشتیبان .env")
    env_path = root / ".env"
    if env_path.exists():
        bak = root / f".env.bak.{datetime.now().astimezone().strftime('%Y%m%d%H%M%S')}"
        shutil.copy2(env_path, bak)
        _append_log(f"پشتیبان env: {bak.name}")


def _remember_channel_refspec(git: str, root: Path, refspec: str) -> None:
    """Make every later fetch fill ``origin/<branch>``, including fetches by older updaters.

    ``get.sh`` clones with ``--single-branch``, so ``remote.origin.fetch`` maps only ``main``.
    Updaters up to 0.9.2 run a bare ``git fetch origin dev``; with the mapping stored here
    that fetch creates ``origin/dev`` as well, so a later bug of that kind cannot block an update.
    """
    code, out = _run([git, "config", "--get-all", "remote.origin.fetch"], cwd=root, timeout=30)
    if code == 0 and refspec in out.splitlines():
        return
    code, out = _run([git, "config", "--add", "remote.origin.fetch", refspec], cwd=root, timeout=30)
    if code != 0:
        _append_log(f"ثبت refspec کانال ناموفق: {_last_line(out)}")


def _git_ref_commit(git: str, root: Path, ref: str) -> bool:
    code, _ = _run([git, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=root, timeout=30)
    return code == 0


def _git_fetch(git: str, root: Path, branch: str) -> str | None:
    """``origin/<branch>`` once fetched, or None to fall back to the GitHub archive.

    The refspec is explicit because ``get.sh`` clones with ``--single-branch``: a bare
    ``git fetch origin dev`` then only fills FETCH_HEAD and ``origin/dev`` never exists.
    """
    _set_step("fetch", f"git fetch origin {branch}…")
    refspec = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
    _remember_channel_refspec(git, root, refspec)
    code, out = _run([git, "fetch", "--no-tags", "--prune", "origin", refspec], cwd=root, timeout=120)
    if out:
        _append_log(_last_line(out))
    if code != 0:
        _append_log(f"git fetch ناموفق — سوییچ به zip: {(out or '')[:160]}")
        return None
    remote_ref = f"origin/{branch}"
    if not _git_ref_commit(git, root, remote_ref):
        _append_log(f"{remote_ref} بعد از fetch پیدا نشد — سوییچ به zip")
        return None
    return remote_ref


def _git_target_requirements(git: str, root: Path, remote_ref: str, workdir: Path) -> Path | None:
    """The new version's requirements.txt, read from the fetched commit; None to fall back to the archive."""
    code, out = _run([git, "show", f"{remote_ref}:requirements.txt"], cwd=root, timeout=60)
    if code != 0:
        _append_log(f"خواندن requirements از {remote_ref} ناموفق — سوییچ به zip: {_last_line(out)}")
        return None
    requirements = workdir / "requirements.txt"
    requirements.write_text(out + "\n", encoding="utf-8")
    return requirements


def _git_switch(git: str, root: Path, branch: str, remote_ref: str) -> bool:
    """Check out the configured channel's tip; False to fall back to the GitHub archive."""
    _set_step("pull", f"دریافت کد ({remote_ref})…")
    code, out = _run([git, "checkout", "-f", "-B", branch, remote_ref], cwd=root, timeout=120)
    if code != 0:
        _append_log(f"checkout {branch} ناموفق — سوییچ به zip: {(out or '')[:160]}")
        return False
    code, out = _run([git, "reset", "--hard", remote_ref], cwd=root, timeout=120)
    if code != 0:
        _append_log(f"reset ناموفق — سوییچ به zip: {(out or '')[:160]}")
        return False
    _run(
        [git, "clean", "-fd", "--exclude=.env", "--exclude=data", "--exclude=.venv", "--exclude=.env.bak.*"],
        cwd=root,
        timeout=60,
    )
    _append_log(f"کد با {remote_ref} همگام شد")
    if out:
        _append_log(_last_line(out))
    return True


def _apply_from_git(root: Path, *, git: str, branch: str, workdir: Path) -> bool:
    """Switch to the channel tip through git; False when any git step fails and the archive must be used.

    A package failure is not a git failure: it still stops the update with the current code in place.
    """
    remote_ref = _git_fetch(git, root, branch)
    if not remote_ref:
        return False
    requirements = _git_target_requirements(git, root, remote_ref, workdir)
    if requirements is None:
        return False
    _install_packages(requirements)
    return _git_switch(git, root, branch, remote_ref)


def _apply_new_code(root: Path, *, git: str | None, branch: str, workdir: Path) -> None:
    """Install the new version's packages, then put its code in place.

    The packages come first: when they cannot be installed the current code stays and the running
    panel keeps working, instead of leaving code on disk that cannot start.
    """
    if git and (root / ".git").exists() and _apply_from_git(root, git=git, branch=branch, workdir=workdir):
        return
    _set_step("fetch", "دانلود نسخه جدید…")
    src = _download_archive(branch, workdir)
    _install_packages(src / "requirements.txt")
    _set_step("pull", "اعمال فایل‌ها…")
    _overlay_archive(src, root)
    _append_log("کد از آرشیو گیت‌هاب اعمال شد")


def _restore_previous_code(git: str | None, root: Path, previous_head: str | None) -> bool:
    if not (git and previous_head):
        return False
    code, _ = _run([git, "reset", "--hard", previous_head], cwd=root, timeout=120)
    return code == 0


def _prepare_new_code(root: Path, *, git: str | None, previous_head: str | None) -> None:
    """Check the new code starts and set up its parts; the previous commit returns on any failure."""
    _set_step("deps", "بررسی راه‌اندازی کد جدید…")
    _verify_new_code(root, git=git, previous_head=previous_head)
    try:
        setup_updated_monitor_core(root, runner=_run, log=_append_log)
    except Exception as exc:
        restored = _restore_previous_code(git, root, previous_head)
        outcome = "کد قبلی برگردانده شد و سرویس ریستارت نشد" if restored else "سرویس ریستارت نشد"
        raise RuntimeError(f"آماده‌سازی نسخهٔ جدید ناموفق بود؛ {outcome}. ({str(exc)[:160]})") from exc


def _restart_into_new_code(target_version: str | None, root: Path) -> None:
    write_status({"to_version": _read_local_version_file(root) or target_version})
    _set_step("restart", "راه‌اندازی مجدد…")
    ok, note = _restart_service()
    _append_log(note)
    if not ok:
        _finish_ok(
            "کد آپدیت شد؛ ریستارت خودکار ممکن نشد. "
            "یک‌بار روی سرور: sudo systemctl restart pgclockbot",
            restart_required=True,
        )
        return
    time.sleep(0.4)
    _finish_ok(
        "آپدیت انجام شد — سرویس در حال راه‌اندازی مجدد است. "
        "ممکن است چند دقیقه طول بکشد؛ از صفحه خارج نشوید و رفرش نکنید. صفحه به‌صورت خودکار تازه می‌شود.",
        awaiting_restart=True,
    )


def _do_update(target_version: str | None) -> None:
    try:
        root = _repo_root()
        _begin_status(target_version)
        _set_step("prepare", "شروع آپدیت…")
        _append_log(f"root={root}")
        git = _ensure_git()
        _append_log(f"git={git}" if git else "git در دسترس نیست — از آرشیو zip استفاده می‌شود")
        _backup_env(root)
        channel = get_update_channel()
        branch = channel_branch(channel)
        _append_log(f"کانال آپدیت: {channel_label_fa(channel)} ({branch})")
        previous_head = _current_head(git, root)
        with tempfile.TemporaryDirectory(prefix="pgclock-upd-") as workdir:
            _apply_new_code(root, git=git, branch=branch, workdir=Path(workdir))
        _prepare_new_code(root, git=git, previous_head=previous_head)
        # Code tip is now this channel — badge follows DEPLOYED_CHANNEL after restart.
        set_deployed_channel(channel)
        _append_log(f"کانال نصب‌شده: {channel_label_fa(channel)}")
        _restart_into_new_code(target_version, root)
    except Exception as e:
        _finish_error(e)


def _parse_iso(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except Exception:
        return None


def _age_seconds(iso_ts: str | None) -> float | None:
    ts = _parse_iso(iso_ts)
    if ts is None:
        return None
    return max(0.0, datetime.now(timezone.utc).timestamp() - ts)


def _thread_alive() -> bool:
    t = _THREAD
    return bool(t is not None and t.is_alive())


def update_in_progress() -> bool:
    """An update is running or waiting for its restart; a manual restart would cut it."""
    status = resolve_stale_update_status()
    return _thread_alive() or status.get("state") == "running" or bool(status.get("awaiting_restart"))


def _start_update_thread(target_version: str | None) -> dict[str, Any]:
    global _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return {"ok": False, "error": "یک عملیات آپدیت در حال اجراست"}
        # Mark running immediately so /update/status never returns stale awaiting.
        seed = _default_status()
        seed.update(
            {
                "state": "running",
                "started_at": _now(),
                "message": "شروع عملیات…",
                "awaiting_restart": False,
                "restart_required": False,
                "pre_boot_id": None,
                "log": [],
                "to_version": target_version,
            }
        )
        _replace_status(seed)
        _THREAD = threading.Thread(target=_do_update, args=(target_version,), name="panel-update", daemon=True)
        _THREAD.start()
    return {"ok": True, "status": read_status()}


def clear_idle_status() -> dict[str, Any]:
    """Reset progress UI when nothing active remains."""
    st = read_status()
    if st.get("state") == "running" and _thread_alive():
        return st
    return _replace_status(_default_status())


# How long to wait for systemd restart before unlocking the UI for retry.
AWAITING_RESTART_TIMEOUT_SEC = 12 * 60
STALE_RUNNING_TIMEOUT_SEC = 20 * 60


def _update_already_landed(status: dict[str, Any]) -> bool:
    """The running process is the version the update was going to, so its unfinished or failed status is stale.

    An older updater could switch the code, fail on a later step and leave an error; once the service
    restarts into the new code, that error no longer describes the panel.
    """
    if status.get("state") not in ("running", "error") or _thread_alive():
        return False
    running = local_version()
    from_version = str(status.get("from_version") or "").strip()
    to_version = str(status.get("to_version") or "").strip()
    return bool(from_version and to_version) and is_newer(running, from_version) and not is_newer(to_version, running)


def resolve_stale_update_status() -> dict[str, Any]:
    """
    Recover stuck panel_update.json so the update UI stays usable.

    - Clear awaiting_restart only after a real process identity change, or timeout.
    - Unlock zombie "running" when the worker thread is gone.
    - Keep restart_required / error visible until cleared.
    """
    from app.services.updates import is_same_or_newer

    st = read_status()
    local = local_version()
    to_ver = str(st.get("to_version") or "").strip()
    if _update_already_landed(st):
        return clear_idle_status()

    # Zombie running (process restarted mid-update, thread gone).
    if st.get("state") == "running":
        if _thread_alive():
            return st
        age = _age_seconds(st.get("started_at")) or _age_seconds(st.get("finished_at"))
        if age is None or age >= 30:
            return write_status(
                {
                    "state": "error",
                    "awaiting_restart": False,
                    "restart_required": False,
                    "finished_at": _now(),
                    "message": "عملیات آپدیت ناتمام ماند. دوباره تلاش کنید.",
                    "error": "عملیات آپدیت ناتمام ماند. دوباره تلاش کنید.",
                    "step_key": "restart",
                }
            )
        return st

    if st.get("restart_required"):
        # Keep actionable manual-restart message visible.
        return st

    if st.get("state") == "error":
        return st

    awaiting = bool(st.get("awaiting_restart"))
    if awaiting:
        try:
            from app.runtime import BOOT_ID

            cur_boot = BOOT_ID
        except Exception:
            cur_boot = None
        pre_boot = st.get("pre_boot_id")

        restarted = bool(pre_boot and cur_boot and str(pre_boot) != str(cur_boot))
        version_ok = is_same_or_newer(local, to_ver) if to_ver else restarted

        if restarted and version_ok:
            return clear_idle_status()

        # Legacy status without pre_boot_id: if already on/after target, clear.
        if not pre_boot and to_ver and is_same_or_newer(local, to_ver):
            age = _age_seconds(st.get("finished_at"))
            if age is not None and age >= 20:
                return clear_idle_status()

        age = _age_seconds(st.get("finished_at")) or _age_seconds(st.get("started_at"))
        if age is not None and age >= AWAITING_RESTART_TIMEOUT_SEC:
            return write_status(
                {
                    "state": "error",
                    "awaiting_restart": False,
                    "restart_required": True,
                    "finished_at": _now(),
                    "step_key": "restart",
                    "step": "راه‌اندازی مجدد سرویس",
                    "message": (
                        "ری‌استارت بیش از حد طول کشید. اگر نسخه عوض نشده، روی سرور اجرا کنید: "
                        "sudo systemctl restart pgclockbot — سپس دوباره بررسی کنید."
                    ),
                    "error": (
                        "ری‌استارت بیش از حد طول کشید. اگر لازم است: "
                        "sudo systemctl restart pgclockbot"
                    ),
                }
            )
        return st

    # Finished cleanly (no awaiting) — hide logs/steps.
    if st.get("state") == "done" or st.get("log") or st.get("step_key"):
        return clear_idle_status()
    return st


def start_update(target_version: str | None = None) -> dict[str, Any]:
    if not is_supported_database_url(installed_database_url()):
        # The new code could not start on this database; refuse before touching anything.
        return {"ok": False, "error": UNSUPPORTED_DATABASE_MESSAGE, "status": read_status()}
    # Allow retry even if a previous awaiting_restart was stuck.
    st = resolve_stale_update_status()
    if st.get("state") == "running" and _thread_alive():
        return {"ok": False, "error": "یک عملیات آپدیت در حال اجراست", "status": st}
    if st.get("awaiting_restart"):
        # Still genuinely waiting — don't start a second update.
        age = _age_seconds(st.get("finished_at")) or 0
        if age < AWAITING_RESTART_TIMEOUT_SEC:
            return {
                "ok": False,
                "error": "سرویس در حال راه‌اندازی مجدد است؛ چند دقیقه صبر کنید یا صفحه را تازه کنید.",
                "status": st,
            }
    return _start_update_thread(target_version)


def _degraded_update_page_context(*, error: str | None = None) -> dict[str, Any]:
    """Minimal update-tab context so /settings?tab=update never hard-500s."""
    from app.services.update_channel import badge_context, channel_context

    ch_ctx = channel_context()
    badge = badge_context()
    local = local_version()
    label = "بررسی آپدیت ناموفق — صفحه را تازه کنید یا بعداً دوباره تلاش کنید."
    info = {
        "version": local,
        "remote_version": None,
        "update_available": False,
        "label": label,
        "tone": "warn",
        "checked": False,
        "channel": ch_ctx["channel"],
        "channel_label": ch_ctx["channel_label"],
    }
    status = resolve_stale_update_status()
    return {
        "update_info": info,
        "update": info,
        "status": status,
        "local_version": local,
        "steps": [{"key": k, "label": lab, "percent": pct} for k, lab, pct in STEPS],
        "show_ops": bool(
            status.get("awaiting_restart")
            or status.get("restart_required")
            or status.get("state") in {"running", "error"}
        ),
        "changelog": {"title": "چنج‌لاگ", "blocks": [], "has_notes": False},
        "update_channel": ch_ctx["channel"],
        "update_channel_label": ch_ctx["channel_label"],
        "update_channels": ch_ctx["channels"],
        "deployed_channel": badge["deployed_channel"],
        "deployed_channel_label": badge["deployed_channel_label"],
        "migration_preflight": {
            "checked": False,
            "blocked": False,
            "tone": "warn",
            "label": "بررسی مایگریشن ناموفق",
            "message": (error or "").strip()
            or "بررسی مایگریشن کانال انجام نشد. بعداً دوباره تلاش کنید.",
            "channel": ch_ctx["channel"],
        },
        "can_start_update": False,
        "channel_check_message": label,
        "channel_check_tone": "warn",
    }


async def update_page_context(*, force_check: bool = False) -> dict[str, Any]:
    """Build update-tab context; never raises — soft-fails to a usable page."""
    try:
        return await _update_page_context_impl(force_check=force_check)
    except Exception as e:
        logger.exception("update_page_context failed: %s", e)
        return _degraded_update_page_context(error="بررسی آپدیت با خطا روبه‌رو شد.")


async def _update_page_context_impl(*, force_check: bool = False) -> dict[str, Any]:
    from app.services.release_notes import (
        changelog_for_update_page,
        fetch_remote_release_notes,
    )
    from app.services.update_channel import (
        badge_context,
        channel_context,
        get_update_channel,
        migration_preflight,
    )
    channel = get_update_channel()
    info = await check_github_update(force=force_check, channel=channel)
    status = resolve_stale_update_status()
    awaiting = bool(status.get("awaiting_restart"))
    show_ops = bool(
        awaiting
        or status.get("restart_required")
        or status.get("state") in {"running", "error"}
    )
    local = local_version()
    remote = info.get("remote_version") if isinstance(info, dict) else None
    remote_notes = None
    if remote and is_newer(str(remote), local):
        remote_notes = await fetch_remote_release_notes(
            force=force_check, channel=channel
        )
    preflight = await migration_preflight(channel, force=force_check)
    ch_ctx = channel_context(channel)
    badge = badge_context()
    can_start = bool(info.get("update_available")) and not bool(preflight.get("blocked"))
    changelog = changelog_for_update_page(
        local=local, remote=remote, remote_notes=remote_notes
    )
    ch_label = ch_ctx["channel_label"]
    # Keep update-status copy separate from migration_preflight — the update
    # page renders those in two flashes; duplicating the migration text made
    # the error appear twice after a channel switch.
    if info.get("update_available") and remote:
        check_message = (
            f"برای کانال {ch_label} آپدیت جدید هست: {local} → {remote}"
        )
        check_tone = "warn"
    elif info.get("checked"):
        check_message = (
            f"برای کانال {ch_label} آپدیت جدیدی نیست — روی آخرین نسخه هستید."
        )
        check_tone = "ok"
    else:
        check_message = str(info.get("label") or "بررسی آپدیت ناموفق")
        check_tone = "warn"
    if preflight.get("blocked"):
        check_tone = "err"
    return {
        "update_info": info,
        "update": info,  # sidebar badge on settings tab
        "status": status,
        "local_version": local,
        "steps": [{"key": k, "label": lab, "percent": pct} for k, lab, pct in STEPS],
        "show_ops": show_ops,
        "changelog": changelog,
        "update_channel": ch_ctx["channel"],
        "update_channel_label": ch_label,
        "update_channels": ch_ctx["channels"],
        "deployed_channel": badge["deployed_channel"],
        "deployed_channel_label": badge["deployed_channel_label"],
        "migration_preflight": preflight,
        "can_start_update": can_start,
        "channel_check_message": check_message,
        "channel_check_tone": check_tone,
    }
