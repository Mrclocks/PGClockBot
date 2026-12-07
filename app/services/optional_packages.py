"""Packages kept out of requirements.txt, installed in the background after the service starts.

A panel update runs with the updater of the version being replaced, and that updater skips pip only
while requirements.txt is unchanged. Releases up to 0.9.1 run pip without a short timeout, so a server
that cannot reach the package index sat on the update for minutes and then reported a failure. New
packages therefore go into requirements-optional.txt: requirements.txt stays as earlier releases
installed it, the new code starts with the packages already there, and the missing ones are installed
here, with the features that need them off until then.
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib
import importlib.metadata
import json
import logging
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.config import DATA_DIR, ROOT_DIR

logger = logging.getLogger(__name__)

OPTIONAL_REQUIREMENTS = "requirements-optional.txt"
STATE_FILE = DATA_DIR / "optional_packages.json"
INSTALL_TIMEOUT_SEC = 300
# A server without the package index is not asked again on every restart.
RETRY_AFTER_SEC = 6 * 3600
PIP_NETWORK_ARGS = ("--timeout", "20", "--retries", "2")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

NOTHING_TO_INSTALL = "nothing_to_install"
INSTALLED = "installed"
FAILED = "failed"
WAITING_AFTER_FAILURE = "waiting_after_failure"
BUSY = "busy"


def requirement_names(requirements: Path) -> list[str]:
    """Distribution names in a requirements file, without versions, extras, options or comments."""
    names: list[str] = []
    for raw in requirements.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        match = _NAME.match(line) if line and not line.startswith("-") else None
        if match:
            names.append(match.group(0))
    return names


def _is_installed(name: str) -> bool:
    try:
        importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def missing_packages(requirements: Path) -> list[str]:
    if not requirements.is_file():
        return []
    return [name for name in requirement_names(requirements) if not _is_installed(name)]


def _run_pip(command: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=INSTALL_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return 1, "timeout"
    except OSError as exc:
        return 1, str(exc)
    return done.returncode, (done.stdout + done.stderr).strip()


def _read_state(state_file: Path) -> dict[str, object]:
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _failed_recently(state: dict[str, object], digest: str, now: float) -> bool:
    failed_at = state.get("failed_at")
    if state.get("digest") != digest or not isinstance(failed_at, (int, float)):
        return False
    return now - failed_at < RETRY_AFTER_SEC


def _write_state(state_file: Path, state: dict[str, object]) -> None:
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        logger.warning("could not store the optional package install state", exc_info=True)


def _install(requirements: Path, *, python: str, state_file: Path, now: float) -> str:
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    if _failed_recently(_read_state(state_file), digest, now):
        return WAITING_AFTER_FAILURE
    command = [python, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-input",
               *PIP_NETWORK_ARGS, "-r", str(requirements)]
    code, out = _run_pip(command)
    if code != 0:
        last_line = (out.splitlines() or [""])[-1][:200]
        logger.warning("Optional packages could not be installed; the features that need them stay off: %s",
                       last_line)
        _write_state(state_file, {"digest": digest, "failed_at": now})
        return FAILED
    importlib.invalidate_caches()
    _write_state(state_file, {})
    logger.info("Optional packages installed")
    return INSTALLED


def install_missing(*, root: Path = ROOT_DIR, python: str | None = None, state_file: Path = STATE_FILE,
                    now: float | None = None) -> str:
    """Install the optional packages that are missing; one attempt at a time, never raises."""
    requirements = root / OPTIONAL_REQUIREMENTS
    if not missing_packages(requirements):
        return NOTHING_TO_INSTALL
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        with open(state_file.with_suffix(".lock"), "w", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return BUSY
            return _install(requirements, python=python or sys.executable, state_file=state_file,
                            now=time.time() if now is None else now)
    except OSError:
        logger.warning("Optional packages could not be installed", exc_info=True)
        return FAILED


def start_background_install() -> threading.Thread | None:
    """Start installing missing optional packages without delaying startup; None when nothing is missing."""
    if not missing_packages(ROOT_DIR / OPTIONAL_REQUIREMENTS):
        return None
    thread = threading.Thread(target=install_missing, name="optional-packages", daemon=True)
    thread.start()
    return thread
