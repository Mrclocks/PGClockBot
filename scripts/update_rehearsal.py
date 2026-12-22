#!/usr/bin/env python3
"""Rehearse the in-panel update on a throwaway install before a release ships.

Every update runs with the updater of the version being replaced, so a broken updater is only found
once servers can no longer update past it. This rehearsal catches that in CI. It builds a local
upstream repository from a commit, clones it the way ``get.sh`` does (``--single-branch main``),
puts a newer commit on the update channel, and runs that install's own ``_do_update`` in a separate
process. Only the service restart and the optional Xray setup are replaced; git, pip, the startup
check and the status file are real. The rehearsal fails unless the install ends on the newer commit
through git, without the GitHub archive.

    python scripts/update_rehearsal.py                       # this checkout's updater, both channels
    python scripts/update_rehearsal.py --from origin/main    # the last stable updater, onto this checkout
    python scripts/update_rehearsal.py --break-installed-runner   # the new version's own runner does the work
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHANNELS = ("main", "dev")
REHEARSAL_VERSION = "999.0.0"
UPDATE_TIMEOUT_SEC = 900
INSTALLED_RUNNER = Path("app") / "services" / "update_runner.py"
# Nothing listens here, so any download fails at once; git reaches the local upstream by path.
UNREACHABLE_PROXY = "http://127.0.0.1:9"
# Runs inside the install, so it drives whichever updater that version ships.
_HARNESS = """
import sys
from app.services import panel_update

def _archive_used(*args, **kwargs):
    raise RuntimeError("REHEARSAL: the update fell back to the GitHub archive")

panel_update._restart_service = lambda: (True, "rehearsal: restart skipped")
panel_update._download_archive = _archive_used
if hasattr(panel_update, "setup_updated_monitor_core"):
    panel_update.setup_updated_monitor_core = lambda *args, **kwargs: None
panel_update._do_update(None)
"""


@dataclass(slots=True)
class Scenario:
    installed_ref: str
    target_ref: str
    channel: str
    break_installed_runner: bool = False


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=rehearsal", "-c", "user.email=rehearsal@example.invalid",
         "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _replace_tree(work: Path, ref: str) -> None:
    """Put the files of ``ref`` in ``work``; snapshots work on shallow CI checkouts, where history cannot be pushed."""
    for path in work.iterdir():
        if path.name != ".git":
            subprocess.run(["rm", "-rf", str(path)], check=True)
    archive = subprocess.run(["git", "archive", "--format=tar", ref], cwd=REPO_ROOT, check=True, capture_output=True)
    subprocess.run(["tar", "-x", "-C", str(work)], input=archive.stdout, check=True)


def _build_upstream(base: Path, scenario: Scenario) -> tuple[Path, str]:
    """A bare upstream where ``main`` is the installed version and the channel's tip is the target, one version up."""
    upstream = base / "upstream.git"
    _git(base, "init", "-q", "--bare", "-b", "main", str(upstream))
    work = base / "work"
    _git(base, "init", "-q", "-b", "main", str(work))
    _replace_tree(work, scenario.installed_ref)
    _commit_all(work, f"installed: {scenario.installed_ref}")
    _git(work, "push", "-q", str(upstream), "HEAD:refs/heads/main")
    _replace_tree(work, scenario.target_ref)
    (work / "VERSION").write_text(REHEARSAL_VERSION + "\n", encoding="utf-8")
    next_commit = _commit_all(work, f"next: {scenario.target_ref}")
    _git(work, "push", "-q", "-f", str(upstream), f"HEAD:refs/heads/{scenario.channel}")
    return upstream, next_commit


def _install_like_get_sh(base: Path, upstream: Path, channel: str) -> Path:
    install = base / "install"
    _git(base, "clone", "-q", "-b", "main", "--single-branch", str(upstream), str(install))
    (install / ".env").write_text(
        f"UPDATE_CHANNEL={channel}\nDATABASE_URL=postgresql+asyncpg://rehearsal:rehearsal@127.0.0.1:5432/rehearsal\n",
        encoding="utf-8",
    )
    return install


def _run_update(install: Path) -> subprocess.CompletedProcess[str]:
    """Run the install's updater with no network: older updaters download the GitHub archive inline."""
    dropped = {"PYTHONPATH", "DATABASE_URL", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"}
    env = {key: value for key, value in os.environ.items() if key not in dropped}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env[key] = UNREACHABLE_PROXY
    # The rehearsal has no database to back up.
    env.update(GIT_TERMINAL_PROMPT="0", PIP_NO_INDEX="1", PGCLOCK_SKIP_BACKUP="1")
    return subprocess.run([sys.executable, "-c", _HARNESS], cwd=install, env=env, capture_output=True,
                          text=True, timeout=UPDATE_TIMEOUT_SEC)


def _read_status(install: Path) -> dict[str, object]:
    path = install / "data" / "panel_update.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _failures(install: Path, next_commit: str, status: dict[str, object]) -> list[str]:
    problems: list[str] = []
    if status.get("state") != "done" or status.get("error"):
        problems.append(f"update ended in state {status.get('state')!r}: {status.get('error') or status.get('message')}")
    head = _git(install, "rev-parse", "HEAD")
    if head != next_commit:
        problems.append(f"install is on {head[:12]}, expected {next_commit[:12]}")
    version = (install / "VERSION").read_text(encoding="utf-8").strip()
    if version != REHEARSAL_VERSION:
        problems.append(f"VERSION on disk is {version!r}, expected {REHEARSAL_VERSION!r}")
    return problems


def _break_installed_runner(install: Path) -> None:
    """Make the installed second stage fail every update: it must still land through the new version's own runner."""
    runner = install / INSTALLED_RUNNER
    if not runner.is_file():
        raise SystemExit(f"{INSTALLED_RUNNER} is not in the installed version; nothing to break")
    text = runner.read_text(encoding="utf-8")
    entry = '\n\nif __name__ == "__main__":'
    if entry not in text:
        raise SystemExit(f"{INSTALLED_RUNNER} has no script entry point to break before")
    broken = ("\n\ndef apply_update(job):\n"
              "    raise UpdateStepError('installed update runner broken on purpose')\n")
    runner.write_text(text.replace(entry, broken + entry, 1), encoding="utf-8")


def rehearse(scenario: Scenario) -> list[str]:
    """Run one update and return what went wrong; an empty list means it landed."""
    with tempfile.TemporaryDirectory(prefix="pgclock-rehearsal-") as tmp:
        base = Path(tmp)
        upstream, next_commit = _build_upstream(base, scenario)
        install = _install_like_get_sh(base, upstream, scenario.channel)
        if scenario.break_installed_runner:
            _break_installed_runner(install)
        done = _run_update(install)
        status = _read_status(install)
        problems = _failures(install, next_commit, status)
        if problems:
            log = status.get("log") or []
            problems.extend(f"  log: {line}" for line in (log if isinstance(log, list) else [])[-15:])
            if done.returncode != 0 or not status:
                problems.append(f"  harness exit {done.returncode}: {(done.stderr or done.stdout)[-1500:]}")
        return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="installed_ref", default="HEAD",
                        help="the installed version whose updater runs (default: this checkout)")
    parser.add_argument("--to", dest="target_ref", default="HEAD", help="the version updated to (default: this checkout)")
    parser.add_argument("--break-installed-runner", action="store_true",
                        help="break the installed second stage; the new version's own must apply the update")
    parser.add_argument("--channel", choices=CHANNELS, action="append",
                        help="update channel to rehearse; repeat for more (default: both)")
    args = parser.parse_args()
    failed = False
    for channel in args.channel or CHANNELS:
        scenario = Scenario(installed_ref=args.installed_ref, target_ref=args.target_ref, channel=channel,
                            break_installed_runner=args.break_installed_runner)
        problems = rehearse(scenario)
        label = f"{args.installed_ref} -> {args.target_ref} on {channel}" + (" (installed runner broken)" if args.break_installed_runner else "")
        if problems:
            failed = True
            print(f"FAIL  {label}")
            for line in problems:
                print(f"      {line}")
        else:
            print(f"ok    {label}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
