"""The service starts with the packages earlier releases installed.

The panel update runs with the code of the version being replaced, and a server cannot always reach
the package index. New code that imports a package added in this release while it starts would then
fail on every restart and take the bot and the panel down. The check imports the service the way it
starts and compares what it loaded with ``scripts/startup_packages.txt``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from importlib.metadata import packages_distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_FILE = ROOT / "scripts" / "startup_packages.txt"
STARTUP_IMPORTS = "import json, sys; import app.main, app.bot, app.api.app; print(json.dumps(sorted(sys.modules)))"
IMPORT_TIMEOUT_SEC = 180
_NAME_END = re.compile(r"[\s<>=!~;\[@]")


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def _names(text: str) -> set[str]:
    names = set()
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(_canonical(_NAME_END.split(line, 1)[0]))
    return names


def _loaded_distributions() -> set[str]:
    env = {**os.environ}
    env.setdefault("DATABASE_URL", "postgresql+asyncpg://pgclock:import-check@127.0.0.1:5432/pgclock")
    done = subprocess.run(
        [sys.executable, "-c", STARTUP_IMPORTS],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=IMPORT_TIMEOUT_SEC, check=True,
    )
    modules = json.loads(done.stdout.strip().splitlines()[-1])
    owners = packages_distributions()
    return {_canonical(dist) for module in modules for dist in owners.get(module.split(".")[0], [])}


class StartupPackagesTests(unittest.TestCase):
    def test_startup_loads_no_requirement_that_earlier_releases_did_not_install(self) -> None:
        required = _names((ROOT / "requirements.txt").read_text(encoding="utf-8"))
        allowed = _names(ALLOWED_FILE.read_text(encoding="utf-8"))
        not_yet_shipped = (_loaded_distributions() & required) - allowed
        self.assertEqual(
            not_yet_shipped, set(),
            "load these inside the function that uses them, or add them to scripts/startup_packages.txt "
            "once a stable release has shipped them",
        )

    def test_requirements_txt_gains_no_package_earlier_releases_did_not_install(self) -> None:
        # The updater of the version being replaced skips pip only while requirements.txt is unchanged,
        # so a new package goes into requirements-optional.txt and is installed after the service starts.
        required = _names((ROOT / "requirements.txt").read_text(encoding="utf-8"))
        allowed = _names(ALLOWED_FILE.read_text(encoding="utf-8"))
        self.assertEqual(required - allowed, set(), "put a new package in requirements-optional.txt")

    def test_every_allowed_package_is_a_requirement(self) -> None:
        required = _names((ROOT / "requirements.txt").read_text(encoding="utf-8"))
        allowed = _names(ALLOWED_FILE.read_text(encoding="utf-8"))
        self.assertEqual(allowed - required, set())


if __name__ == "__main__":
    unittest.main()
