#!/usr/bin/env python3
"""Fail when the service needs more memory to start than it should.

Loads everything ``run.py`` loads, in the same order, up to the point where the service would open its
database and port, and compares the resident memory with a ceiling. A dependency or an import that
suddenly costs tens of megabytes is then seen in the pull request that brings it, not on small servers.

    python scripts/memory_check.py              # check
    python scripts/memory_check.py --limit 300  # another ceiling, in MB

Needs the packages of requirements.txt; no database, network or .env is used.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# About a fifth above the highest measured value (202 to 225 MB on Python 3.10 to 3.12).
LIMIT_MB = 270
SAMPLE_ENVIRONMENT = {
    # Building the engine opens no connection.
    "DATABASE_URL": "postgresql+asyncpg://pgclock:memory-check@127.0.0.1:5432/pgclock",
    "WEB_SECRET": "memory-check-" + "0" * 51,
    "BOT_TOKEN": "123456:" + "A" * 35,
}


def resident_mb() -> float:
    """Memory of this process in RAM now (Linux)."""
    pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE") / 1024 / 1024


def load_service() -> bool:
    """Load the bots and the panel like ``run.py``; whether Telegram types are built on demand."""
    os.environ.update(SAMPLE_ENVIRONMENT)
    sys.path.insert(0, str(ROOT))
    from app.aiogram_loading import load_aiogram

    on_demand = load_aiogram()
    from app import main

    main.create_bot()
    main.create_dispatcher()
    main.create_api_app()
    return on_demand


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=float, default=LIMIT_MB, help="ceiling in MB (default %(default)s)")
    limit = parser.parse_args().limit
    on_demand = load_service()
    used = resident_mb()
    print(f"Memory to start: {used:.0f} MB (ceiling {limit:.0f} MB)")
    if not on_demand:
        print("Telegram types were not built on demand; see app/aiogram_loading.py.")
        return 1
    if used > limit:
        print("Find what the change imports while the service starts, or raise LIMIT_MB with a reason.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
