#!/usr/bin/env bash
# Panel UI audit: serve this checkout, uncommitted edits included, with the sample data of
# scripts/ui_fixture.py and the local fake panel, and run scripts/ui_audit.cjs against it.
#
#   scripts/ui_audit.sh [--widths 320,390,820,1280] [--themes light,dark] [any other ui_audit.cjs option]
#
# Needs a local PostgreSQL (UI_PG_URL, default postgresql+asyncpg://postgres@127.0.0.1:5433), createdb/dropdb,
# the app's Python packages, and node with playwright. The panel runs from a copy in a temporary folder with its
# own throwaway database, so this checkout's .env and data/ stay as they are. Exit status: 0 clean, 1 findings,
# 2 it could not look.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
PG_URL="${UI_PG_URL:-postgresql+asyncpg://postgres@127.0.0.1:5433}"
PORT="${UI_WEB_PORT:-9311}"
PANEL_PORT="${UI_PANEL_PORT:-9319}"
DB="pgclock_ui_audit_$$"
WORK="$(mktemp -d)"
PIDS=()

read -r PGHOST PGPORT PGUSER PGPASSWORD < <(python3 - "$PG_URL" <<'PY'
import sys
from urllib.parse import urlsplit
u = urlsplit(sys.argv[1].replace("+asyncpg", ""))
print(u.hostname or "127.0.0.1", u.port or 5432, u.username or "postgres", u.password or "")
PY
)
export PGHOST PGPORT PGUSER PGPASSWORD

cleanup() {
  for pid in "${PIDS[@]:-}"; do [ -z "$pid" ] || { kill "$pid" && wait "$pid"; } 2>/dev/null || true; done
  dropdb --if-exists "$DB" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
fail() { echo "ui-audit could not run: $1" >&2; exit 2; }

if curl -s -o /dev/null "http://127.0.0.1:$PORT/"; then fail "port $PORT is in use; set UI_WEB_PORT"; fi
mkdir "$WORK/checkout"
git ls-files -z --cached --others --exclude-standard | tar --null --ignore-failed-read -T - -cf - 2>/dev/null | tar -xf - -C "$WORK/checkout"

python3 scripts/ui_fake_panel.py "$PANEL_PORT" & PIDS+=($!)
export UI_FAKE_PANEL_URL="http://127.0.0.1:$PANEL_PORT"
createdb "$DB" || fail "no database at $PGHOST:$PGPORT"
cd "$WORK/checkout"
DATABASE_URL="$PG_URL/$DB" PYTHONPATH="$PWD" python3 scripts/ui_fixture.py "$PWD" "$PORT" >"$WORK/fixture.log" 2>&1 ||
  { tail -20 "$WORK/fixture.log" >&2; fail "the sample data was not written"; }
# Outbound HTTP goes to a dead proxy, so the run never depends on the network; loopback stays direct.
PYTHONPATH="$PWD" HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 NO_PROXY=127.0.0.1,localhost \
  python3 -m app.main >"$WORK/server.log" 2>&1 & PIDS+=($!)
for _ in $(seq 90); do
  curl -fsS -o /dev/null "http://127.0.0.1:$PORT/login" 2>/dev/null && break
  sleep 1
done
curl -fsS -o /dev/null "http://127.0.0.1:$PORT/login" 2>/dev/null || { tail -20 "$WORK/server.log" >&2; fail "the panel did not start"; }

PASSWORD="$(python3 -c 'import sys; sys.path.insert(0, "scripts"); import ui_fixture; print(ui_fixture.ADMIN_PASSWORD)')"
node scripts/ui_audit.cjs --base "http://127.0.0.1:$PORT" --user uiadmin --pass "$PASSWORD" --shops uishopfixed,uishoppayg "$@"
