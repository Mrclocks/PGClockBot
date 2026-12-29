#!/usr/bin/env bash
# PGClockBot — single entry CLI (Ubuntu 22.04+)
# Usage:
#   bash pgclock.sh
#   bash pgclock.sh install|update|env|web|service|uninstall|status|help
set -euo pipefail
set +H

# Sourcing (tests) loads the functions only: no TTY rewiring and no dispatch.
_PGCLOCK_SOURCED=0
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  _PGCLOCK_SOURCED=1
fi

# curl|bash leaves stdin as a dead pipe. For interactive menus, attach to TTY.
# Install, update, status, help and Xray setup can run without a TTY.
_CMD="${1:-}"
if [[ "$_PGCLOCK_SOURCED" -eq 0 && ! -t 0 ]]; then
  case "${_CMD}" in
    install|i|update|u|status|s|xray|help|h|-h|--help) ;;
    *)
      if [[ -r /dev/tty ]]; then
        exec </dev/tty
      else
        echo "  x No interactive terminal (TTY). Run: bash pgclock.sh install" >&2
        exit 1
      fi
      ;;
  esac
fi
unset _CMD

R=$'\033[0;31m'; G=$'\033[0;32m'
# Accent: orange (replaces former cyan/blue)
O=$'\033[38;5;208m'; C=$'\033[38;5;208m'
Y=$'\033[1;33m'; B=$'\033[1;37m'; D=$'\033[2m'; N=$'\033[0m'
BOLD=$'\033[1m'
DIM_LINE=$'\033[38;5;240m'

# Prefer /dev/tty so menus stay clean when stdout is captured; fall back so
# SUCCESS banners still appear under curl|bash / no-TTY edge cases.
_tty() {
  if [[ -w /dev/tty ]]; then
    printf '%b' "$*" > /dev/tty 2>/dev/null || printf '%b' "$*"
  else
    printf '%b' "$*"
  fi
}
info()  { _tty "  ${C}>${N} $*\n"; }
ok()    { _tty "  ${G}+${N} $*\n"; }
warn()  { _tty "  ${Y}!${N} $*\n"; }
err()   { _tty "  ${R}x${N} $*\n"; }
step()  { _tty "\n${BOLD}${C}-- $* --${N}\n\n"; }
pause() {
  printf '\n  Press Enter to continue... ' > /dev/tty
  read -r _ < /dev/tty || true
}

prompt_read() {
  # Always talk to the real terminal — prompts must NOT go to stdout
  # (values are captured with VAR="$(ask ...)")
  # -e enables readline so Backspace / arrows work when editing mistakes
  local __var="$1"
  shift
  printf '%b' "$*" > /dev/tty
  if ! read -e -r "$__var" < /dev/tty; then
    printf -v "$__var" '%s' ""
  fi
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
SERVICE_NAME="pgclockbot"
# PGCLOCK_REPO (also read by get.sh) points installs at a fork or mirror.
PGCLOCK_DEFAULT_REPO="https://github.com/Mrclocks/PGClockBot.git"
# Rollback point recorded by cmd_update before it stops the service.
UPDATE_PREV_COMMIT=""
UPDATE_PREV_BRANCH=""
UPDATE_PREV_SCHEMA=""
# Guard state for one update run: set between the service stop and a healthy restart.
UPDATE_STOPPED=0
UPDATE_SCHEMA_ATTEMPTED=0
UPDATE_SIGNALLED=""
UPDATE_LOCK_FD=""
# Commit downloaded by fetch_channel_code and not put in place yet.
FETCHED_COMMIT=""
SERVICE_PATH="/etc/systemd/system/${SERVICE_NAME}.service"
PY="${SCRIPT_DIR}/.venv/bin/python"
PIP="${SCRIPT_DIR}/.venv/bin/pip"

# ── helpers ─────────────────────────────────────────────
ask() {
  local prompt="$1"
  local has_default=0
  local default=""
  if [[ $# -ge 2 ]]; then
    has_default=1
    default="$2"
  fi
  local var
  if [[ "$has_default" -eq 0 ]]; then
    while true; do
      prompt_read var "  ${B}${prompt}${N}: "
      if [[ -n "${var}" ]]; then
        printf '%s\n' "$var"
        return
      fi
      err "This field is required."
    done
  else
    if [[ -n "$default" ]]; then
      prompt_read var "  ${B}${prompt}${N} ${D}[${default}]${N}: "
    else
      prompt_read var "  ${B}${prompt}${N} ${D}[Enter to skip]${N}: "
    fi
    if [[ -z "${var}" ]]; then
      printf '%s\n' "$default"
    else
      printf '%s\n' "$var"
    fi
  fi
}

ask_optional() {
  local prompt="$1"
  local var=""
  prompt_read var "  ${B}${prompt}${N} ${D}[Enter to skip]${N}: "
  printf '%s\n' "${var}"
}

ask_secret() {
  local prompt="$1"
  local var
  while true; do
    printf '  %b: ' "${B}${prompt}${N}" > /dev/tty
    read -r -s var < /dev/tty || true
    printf '\n' > /dev/tty
    # strip accidental CR / leading-trailing whitespace from paste
    var="${var//$'\r'/}"
    var="${var#"${var%%[![:space:]]*}"}"
    var="${var%"${var##*[![:space:]]}"}"
    if [[ -n "$var" ]]; then
      printf '%s\n' "$var"
      return
    fi
    err "This field is required."
  done
}

ask_password() {
  local prompt="$1"
  local p1 p2
  while true; do
    p1="$(ask_secret "$prompt")"
    p2="$(ask_secret "Confirm password")"
    if [[ "$p1" != "$p2" ]]; then
      err "Passwords do not match."
      continue
    fi
    printf '%s\n' "$p1"
    return
  done
}

gen_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 24
  else
    head -c 48 /dev/urandom | xxd -p | tr -d '\n' | head -c 48
  fi
}

sudo_wrap() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

ask_yn() {
  # ask_yn "Prompt" Y|N
  local prompt="$1"
  local default="${2:-N}"
  local hint var
  if [[ "${default^^}" == "Y" ]]; then
    hint="Y/n"
  else
    hint="y/N"
  fi
  prompt_read var "  ${B}${prompt}${N} ${D}[${hint}]${N}: "
  if [[ -z "${var}" ]]; then
    var="$default"
  fi
  case "${var,,}" in
    y|yes) return 0 ;;
    *) return 1 ;;
  esac
}

# Cached so Setup URL + SUCCESS banner never disagree on the public IP.
_DETECTED_SERVER_IP=""
detect_server_ip() {
  if [[ -n "${_DETECTED_SERVER_IP:-}" ]]; then
    printf '%s\n' "$_DETECTED_SERVER_IP"
    return 0
  fi
  local ip=""
  # Prefer kernel route source (stable on VPS); then public echo services.
  if command -v ip >/dev/null 2>&1; then
    ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}' || true)"
  fi
  if [[ -z "$ip" || "$ip" == 127.* ]]; then
    ip="$(curl -4 -fsS --max-time 4 https://api.ipify.org 2>/dev/null || true)"
  fi
  if [[ -z "$ip" || "$ip" == 127.* ]]; then
    ip="$(curl -4 -fsS --max-time 4 https://ifconfig.me 2>/dev/null || true)"
  fi
  if [[ -z "$ip" || "$ip" == 127.* ]]; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  if [[ -z "$ip" ]]; then
    ip="YOUR_SERVER_IP"
  fi
  _DETECTED_SERVER_IP="$ip"
  printf '%s\n' "$ip"
}

# A first install that never finished may have left WEB_HOST=127.0.0.1, and then
# every public Setup URL looks dead. Once setup is done the address is the
# operator's choice (a panel behind nginx listens on loopback): keep it and say so.
ensure_public_web_host() {
  [[ -f .env ]] || return 0
  local host
  host="$(env_get WEB_HOST "0.0.0.0")"
  case "$host" in
    0.0.0.0|"::"|'*') return 0 ;;
  esac
  if [[ -f data/setup_complete.flag ]]; then
    warn "The panel listens on ${host} only (WEB_HOST in .env). Kept: right for a panel behind a reverse proxy."
    warn "To open it to the internet directly, set WEB_HOST=\"0.0.0.0\" in .env and restart."
    return 0
  fi
  python3 - <<'PY'
from pathlib import Path
import re
path = Path(".env")
text = path.read_text(encoding="utf-8")
line = 'WEB_HOST="0.0.0.0"'
if re.search(r"^WEB_HOST=", text, flags=re.M):
    text = re.sub(r"^WEB_HOST=.*$", line, text, count=1, flags=re.M)
else:
    text = text.rstrip("\n") + "\n" + line + "\n"
path.write_text(text, encoding="utf-8")
print("updated")
PY
  ok "WEB_HOST set to 0.0.0.0 (was '${host}' — unreachable from the internet)"
}

# Install-time panel port + SSL mode (domain LE / temp IP / none).
# Env overrides (non-interactive): PGCLOCK_WEB_PORT, PGCLOCK_SSL_MODE,
# PGCLOCK_SSL_DOMAIN, PGCLOCK_SSL_EMAIL.
# Sets: WEB_PORT, INSTALL_SSL_MODE, INSTALL_SSL_DOMAIN, INSTALL_SSL_EMAIL
prompt_install_port_and_ssl() {
  INSTALL_SSL_MODE="${PGCLOCK_SSL_MODE:-none}"
  INSTALL_SSL_DOMAIN="${PGCLOCK_SSL_DOMAIN:-}"
  INSTALL_SSL_EMAIL="${PGCLOCK_SSL_EMAIL:-}"

  local port_in mode_in
  if [[ -n "${PGCLOCK_WEB_PORT:-}" ]]; then
    WEB_PORT="${PGCLOCK_WEB_PORT}"
  elif [[ -r /dev/tty ]]; then
    while true; do
      port_in="$(ask "Panel TCP port" "${WEB_PORT:-9000}")"
      if [[ "$port_in" =~ ^[0-9]+$ ]] && (( port_in >= 1 && port_in <= 65535 )); then
        WEB_PORT="$port_in"
        break
      fi
      err "Enter a port number between 1 and 65535."
    done
  else
    WEB_PORT="${WEB_PORT:-9000}"
  fi

  if [[ -n "${PGCLOCK_SSL_MODE:-}" ]]; then
    case "${PGCLOCK_SSL_MODE,,}" in
      1|domain|letsencrypt|le) INSTALL_SSL_MODE="domain" ;;
      2|ip|self_signed|self-signed|temp_ip|self_signed_ip) INSTALL_SSL_MODE="ip" ;;
      3|none|off|http|"") INSTALL_SSL_MODE="none" ;;
      *)
        err "PGCLOCK_SSL_MODE must be domain|ip|none (got: ${PGCLOCK_SSL_MODE})"
        return 1
        ;;
    esac
  elif [[ -r /dev/tty ]]; then
    info "SSL certificate for the panel:"
    printf '    %s1%s) Domain — Let'\''s Encrypt (DNS → this server, port 80 free)\n' "$B" "$N" > /dev/tty
    printf '    %s2%s) Temporary self-signed for this server IP (browser warning OK)\n' "$B" "$N" > /dev/tty
    printf '    %s3%s) No certificate — HTTP only\n' "$B" "$N" > /dev/tty
    while true; do
      mode_in="$(ask "Select SSL mode" "3")"
      case "${mode_in,,}" in
        1|domain|letsencrypt|le) INSTALL_SSL_MODE="domain"; break ;;
        2|ip|self_signed|self-signed|temp_ip) INSTALL_SSL_MODE="ip"; break ;;
        3|none|off|http|"") INSTALL_SSL_MODE="none"; break ;;
        *) err "Choose 1, 2, or 3." ;;
      esac
    done
  else
    INSTALL_SSL_MODE="none"
  fi

  if [[ "$INSTALL_SSL_MODE" == "domain" ]]; then
    if [[ -z "$INSTALL_SSL_DOMAIN" ]]; then
      if [[ ! -r /dev/tty ]]; then
        err "PGCLOCK_SSL_DOMAIN is required for domain SSL in non-interactive mode."
        return 1
      fi
      while true; do
        INSTALL_SSL_DOMAIN="$(ask "Panel domain (e.g. panel.example.com)")"
        INSTALL_SSL_DOMAIN="${INSTALL_SSL_DOMAIN,,}"
        INSTALL_SSL_DOMAIN="${INSTALL_SSL_DOMAIN#http://}"
        INSTALL_SSL_DOMAIN="${INSTALL_SSL_DOMAIN#https://}"
        INSTALL_SSL_DOMAIN="${INSTALL_SSL_DOMAIN%%/*}"
        INSTALL_SSL_DOMAIN="${INSTALL_SSL_DOMAIN%%:*}"
        if [[ "$INSTALL_SSL_DOMAIN" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(\.[a-z0-9-]+)+$ ]]; then
          break
        fi
        err "Invalid domain."
      done
    fi
    if [[ -z "$INSTALL_SSL_EMAIL" ]]; then
      if [[ ! -r /dev/tty ]]; then
        err "PGCLOCK_SSL_EMAIL is required for domain SSL in non-interactive mode."
        return 1
      fi
      while true; do
        INSTALL_SSL_EMAIL="$(ask "Let's Encrypt email")"
        if [[ "$INSTALL_SSL_EMAIL" == *@*.* ]]; then
          break
        fi
        err "Enter a valid email."
      done
    fi
  fi

  ok "Port ${WEB_PORT} · SSL mode=${INSTALL_SSL_MODE}"
  return 0
}

ssl_is_enabled_on_disk() {
  [[ -f data/certs/meta.json && -f data/certs/fullchain.pem && -f data/certs/privkey.pem ]] || return 1
  python3 - <<'PY' 2>/dev/null
import json
from pathlib import Path
p = Path("data/certs/meta.json")
try:
    m = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if m.get("ssl_enabled") else 1)
PY
}

panel_public_base_url() {
  # Prefer live HTTPS meta; else http://IP:PORT
  local port ip https
  port="$(env_get WEB_PORT "${WEB_PORT:-9000}")"
  ip="$(detect_server_ip)"
  if ssl_is_enabled_on_disk; then
    https="$(
      python3 - <<'PY' 2>/dev/null || true
import json
from pathlib import Path
m = json.loads(Path("data/certs/meta.json").read_text(encoding="utf-8"))
print((m.get("public_https") or "").strip().rstrip("/"))
PY
    )"
    if [[ -n "$https" ]]; then
      printf '%s\n' "$https"
      return 0
    fi
    local host
    host="$(
      python3 - <<'PY' 2>/dev/null || true
import json
from pathlib import Path
m = json.loads(Path("data/certs/meta.json").read_text(encoding="utf-8"))
print((m.get("domain") or m.get("host") or "").strip())
PY
    )"
    if [[ -n "$host" ]]; then
      if [[ "$port" == "443" ]]; then
        printf 'https://%s\n' "$host"
      else
        printf 'https://%s:%s\n' "$host" "$port"
      fi
      return 0
    fi
  fi
  printf 'http://%s:%s\n' "$ip" "$port"
}

apply_install_ssl() {
  # Issue cert + wire PUBLIC_BASE_URL before the panel starts (restart=False).
  local mode="${INSTALL_SSL_MODE:-none}"
  local domain="${INSTALL_SSL_DOMAIN:-}"
  local email="${INSTALL_SSL_EMAIL:-}"
  local ip
  ip="$(detect_server_ip)"

  if [[ "$mode" == "none" ]]; then
    info "SSL: skipped (HTTP only)"
    return 0
  fi

  local py="$PY"
  if [[ ! -x "$py" ]]; then
    py="${SCRIPT_DIR}/.venv/bin/python"
  fi
  if [[ ! -x "$py" ]]; then
    err "Python venv missing — cannot configure SSL"
    return 1
  fi

  if [[ "$mode" == "domain" ]]; then
    step "SSL · Let's Encrypt (${domain})"
    # ACME HTTP-01 needs inbound :80 (and free locally).
    if command -v ufw >/dev/null 2>&1; then
      sudo_wrap ufw allow 80/tcp >/dev/null 2>&1 || true
    fi
    if ! command -v certbot >/dev/null 2>&1; then
      info "Installing certbot…"
      sudo_wrap apt-get install -y certbot >/dev/null 2>&1 \
        || sudo_wrap apt-get install -y certbot || true
    fi
  else
    step "SSL · temporary self-signed for ${ip}"
  fi

  info "SSL progress will print below (success or error)…"
  local result_json
  # Progress lines go to stderr → /dev/tty; final JSON on stdout.
  result_json="$(
    cd "$SCRIPT_DIR" && \
    PGCLOCK_SSL_INSTALL=1 \
    PGCLOCK_INSTALL_SSL_MODE="$mode" \
    PGCLOCK_INSTALL_SSL_DOMAIN="$domain" \
    PGCLOCK_INSTALL_SSL_EMAIL="$email" \
    PGCLOCK_INSTALL_SSL_IP="$ip" \
    PGCLOCK_INSTALL_WEB_PORT="${WEB_PORT}" \
    PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" - <<'PY' 2>/dev/tty
import json, os, sys
from app.cli.output import terminal_text
from app.services.ssl_certs import configure_for_install, verify_tls_material

mode = (os.environ.get("PGCLOCK_INSTALL_SSL_MODE") or "none").strip()
result = configure_for_install(
    mode=mode,
    domain=os.environ.get("PGCLOCK_INSTALL_SSL_DOMAIN") or "",
    email=os.environ.get("PGCLOCK_INSTALL_SSL_EMAIL") or "",
    ip=os.environ.get("PGCLOCK_INSTALL_SSL_IP") or "",
    web_port=os.environ.get("PGCLOCK_INSTALL_WEB_PORT") or "9000",
)
if result.get("ok") and mode not in ("", "none", "off", "http", "3"):
    check = verify_tls_material()
    if not check.get("ok"):
        result = {"ok": False, "error": check.get("error") or "TLS material check failed"}
        print(f"  [ssl] TLS verify FAILED · {terminal_text(result['error'])[:300]}", file=sys.stderr, flush=True)
    else:
        result["tls_ok"] = True
        print("  [ssl] TLS material verified (cert+key load OK)", file=sys.stderr, flush=True)
# The certificate service words its errors in Persian for the web panel; the terminal gets English.
if result.get("error"):
    result["error"] = terminal_text(result["error"])
print(json.dumps(result, ensure_ascii=False))
sys.exit(0 if result.get("ok") else 1)
PY
  )" || true

  if [[ -z "$result_json" ]]; then
    err "SSL configuration produced no output"
    return 1
  fi
  if ! printf '%s' "$result_json" | python3 -c 'import json,sys; d=json.load(sys.stdin); raise SystemExit(0 if d.get("ok") else 1)' 2>/dev/null; then
    err "SSL certificate FAILED:"
    printf '%s\n' "$result_json" | python3 -c 'import json,sys; d=json.load(sys.stdin); print("   ", (d.get("error") or d))' 2>/dev/null \
      || printf '%s\n' "$result_json"
    warn "Fix DNS/port 80, or re-run install with SSL mode 3 (HTTP only) / mode 2 (temp IP)."
    return 1
  fi

  local https_url expires_at
  https_url="$(printf '%s' "$result_json" | python3 -c 'import json,sys; print((json.load(sys.stdin).get("public_https") or "").strip())' 2>/dev/null || true)"
  expires_at="$(printf '%s' "$result_json" | python3 -c 'import json,sys; print((json.load(sys.stdin).get("expires_at") or "").strip())' 2>/dev/null || true)"
  if [[ -n "$https_url" ]]; then
    PUBLIC_BASE_URL="$https_url"
    ok "SSL certificate READY · ${https_url}${expires_at:+ · expires ${expires_at}}"
  else
    ok "SSL mode ${mode} applied"
  fi
  # Absolute paths + readable by service user
  chmod 644 data/certs/fullchain.pem 2>/dev/null || true
  chmod 600 data/certs/privkey.pem 2>/dev/null || true
  chmod 600 data/certs/meta.json 2>/dev/null || true
  return 0
}

rewrite_socket_database_url() {
  # asyncpg + ?host=/var/run/postgresql → Errno 2 on common Ubuntu/Hetzner layouts.
  # Rewrite to TCP 127.0.0.1 so the panel can actually connect.
  [[ -f .env ]] || return 0
  python3 - <<'PY'
import re
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse, urlunparse

path = Path(".env")
text = path.read_text(encoding="utf-8")
m = re.search(r"^DATABASE_URL=(.*)$", text, flags=re.M)
if not m:
    raise SystemExit(0)
raw = m.group(1).strip().strip('"').strip("'")
u = urlparse(raw)
qs = dict(parse_qsl(u.query, keep_blank_values=True))
host_q = (qs.get("host") or "").strip()
is_socket = host_q.startswith("/") or (not u.hostname and host_q.startswith("/"))
if not is_socket:
    raise SystemExit(0)
password = unquote(u.password) if u.password is not None else ""
user = unquote(u.username or "pgclock")
db = (u.path or "/pgclock").lstrip("/") or "pgclock"
qs.pop("host", None)
query = urlencode(qs)
auth = quote(user, safe="")
if password != "":
    auth += ":" + quote(password, safe="")
scheme = u.scheme or "postgresql+asyncpg"
netloc = f"{auth}@127.0.0.1:5432"
new = urlunparse((scheme, netloc, "/" + db, "", query, ""))
escaped = new.replace("\\", "\\\\").replace('"', '\\"')
line = f'DATABASE_URL="{escaped}"'
text2 = re.sub(r"^DATABASE_URL=.*$", line, text, count=1, flags=re.M)
path.write_text(text2, encoding="utf-8")
print(new.split("@", 1)[-1])
PY
}

ensure_db_schema() {
  # Run Alembic/init_db BEFORE systemd starts — uvicorn only binds after init_db.
  # Doing it here surfaces DB errors during install instead of a silent dead panel.
  step "Database schema"
  local py="$PY"
  if [[ ! -x "$py" ]]; then
    py="${SCRIPT_DIR}/.venv/bin/python"
  fi
  if [[ ! -x "$py" ]]; then
    err "Python venv missing — cannot migrate schema"
    return 1
  fi

  local rewritten
  rewritten="$(rewrite_socket_database_url || true)"
  if [[ -n "$rewritten" ]]; then
    warn "Rewrote socket DATABASE_URL → TCP ${rewritten} (asyncpg cannot use /var/run/postgresql)"
    export PGCLOCK_DATABASE_URL="$(env_get DATABASE_URL "")"
  fi

  info "Connecting to PostgreSQL and applying migrations (timeout 120s)…"
  if ! (
    cd "$SCRIPT_DIR" && \
    PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" - <<'PY'
import asyncio, sys

# Clear settings BEFORE importing app.db.session (engine is built at import time).
from app.config import get_settings

get_settings.cache_clear()
s = get_settings()
url = (s.database_url or "").strip()
safe = url.split("@", 1)[-1] if "@" in url else "(no url)"
print(f"  [db] dialect target · {safe}", flush=True)
if not url.startswith(("postgresql://", "postgresql+asyncpg://", "postgres://")):
    print("  [db] FAILED · DATABASE_URL is not PostgreSQL", file=sys.stderr, flush=True)
    raise SystemExit(1)
if "host=/var/run/postgresql" in url or ("@/" in url and "?host=/" in url):
    print(
        "  [db] FAILED · Unix-socket DATABASE_URL is not supported by the panel "
        "(use 127.0.0.1:5432)",
        file=sys.stderr,
        flush=True,
    )
    raise SystemExit(1)

from app.db.session import init_db

async def main() -> None:
    await asyncio.wait_for(init_db(), timeout=120)
    print("  [db] schema OK", flush=True)

try:
    asyncio.run(main())
except asyncio.TimeoutError:
    print("  [db] FAILED · timed out after 120s — PostgreSQL unreachable or auth stuck", file=sys.stderr, flush=True)
    raise SystemExit(1)
except Exception as exc:
    print(f"  [db] FAILED · {exc}", file=sys.stderr, flush=True)
    raise SystemExit(1)
PY
  ); then
    err "Database schema migration failed — panel would never open without this."
    warn "Check: systemctl status postgresql — and DATABASE_URL in .env"
    warn "journal tip: PGPASSWORD=… psql -h 127.0.0.1 -U pgclock -d pgclock -c 'SELECT 1'"
    return 1
  fi
  ok "Database schema ready"
  return 0
}

wait_port_listen() {
  # wait_port_listen <port> <seconds>
  local port="$1"
  local seconds="${2:-60}"
  local i
  for i in $(seq 1 "$seconds"); do
    if command -v ss >/dev/null 2>&1; then
      if ss -ltn 2>/dev/null | grep -qE ":${port}\\b"; then
        return 0
      fi
    elif python3 - <<PY 2>/dev/null
import socket
s=socket.socket(); s.settimeout(0.3)
try:
    # connect_ex == 0 means something accepts on the port
    raise SystemExit(0 if s.connect_ex(("127.0.0.1", int("${port}"))) == 0 else 1)
finally:
    s.close()
PY
    then
      return 0
    fi
    sleep 1
  done
  return 1
}

# /health answers {"ok": true}; an error page or {"ok": false} must not count as up.
health_body_is_ok() {
  local pattern='"ok"[[:space:]]*:[[:space:]]*true'
  [[ "${1:-}" =~ $pattern ]]
}

probe_panel_health() {
  # Sets: health_ok (0/1), health_scheme (http|https), health_url
  # Tries HTTPS first when SSL meta is on, then HTTP fallback (detects TLS mismatch).
  local port="${WEB_PORT:-9000}"
  health_ok=0
  health_scheme="http"
  health_url="http://127.0.0.1:${port}/health"
  local want_ssl=0
  if ssl_is_enabled_on_disk; then
    want_ssl=1
  fi
  local body
  if [[ "$want_ssl" -eq 1 ]]; then
    body="$(curl -skS --max-time 2 "https://127.0.0.1:${port}/health" 2>/dev/null || true)"
    if health_body_is_ok "$body"; then
      health_ok=1
      health_scheme="https"
      health_url="https://127.0.0.1:${port}/health"
      return 0
    fi
  fi
  body="$(curl -sS --max-time 2 "http://127.0.0.1:${port}/health" 2>/dev/null || true)"
  if health_body_is_ok "$body"; then
    health_ok=1
    health_scheme="http"
    health_url="http://127.0.0.1:${port}/health"
    if [[ "$want_ssl" -eq 1 ]]; then
      warn "Panel answers HTTP but SSL meta is on — TLS not active in the running process"
    fi
    return 0
  fi
  if [[ "$want_ssl" -eq 1 ]]; then
    health_scheme="https"
    health_url="https://127.0.0.1:${port}/health"
  fi
  return 1
}

read_app_version() {
  # Prefer VERSION file (works before venv); fallback to app.version after deps exist.
  local v=""
  if [[ -f "${SCRIPT_DIR}/VERSION" ]]; then
    v="$(tr -d '\r\n[:space:]' < "${SCRIPT_DIR}/VERSION")"
  fi
  if [[ -z "$v" && -n "${PY:-}" && -x "${PY}" ]]; then
    v="$("${PY}" -c 'from app.version import __version__; print(__version__)' 2>/dev/null || true)"
  fi
  if [[ -z "$v" ]]; then
    v="unknown"
  fi
  # Belt-and-suspenders: only print semver-like tokens to the terminal.
  if [[ ! "$v" =~ ^[0-9]+(\.[0-9]+)*([a-zA-Z0-9.-]*)?$ ]]; then
    v="unknown"
  fi
  printf '%s' "$v"
}

web_username() {
  if [[ -f data/web_admin.json ]] && [[ -f "$PY" || -x "$PY" ]]; then
    "$PY" - <<'PY' 2>/dev/null || echo admin
from app.services.web_auth import load_web_admin
print(load_web_admin().get("username") or "admin")
PY
  else
    env_get WEB_ADMIN_USER admin
  fi
}

setup_wizard_url() {
  # Emit setup URL when setup_complete.flag is absent. Do NOT call
  # is_setup_complete() here — that helper can auto-create the flag from
  # leftover .env credentials and then return an empty URL.
  #
  # Optional $1 = base URL override (use the same IP/scheme as the SUCCESS banner).
  # Reuses ensure_setup_gate_token() so status/menu calls do not invalidate the
  # previously printed one-time link before TTL expiry.
  if [[ -f data/setup_complete.flag ]]; then
    return 0
  fi
  local port ip py base
  port="$(env_get WEB_PORT "${WEB_PORT:-9000}")"
  ip="$(detect_server_ip)"
  base="${1:-}"
  if [[ -z "$base" ]]; then
    base="$(panel_public_base_url)"
  fi
  if [[ -z "$base" ]]; then
    base="http://${ip}:${port}"
  fi
  base="${base%/}"
  py="$PY"
  if [[ ! -x "$py" ]]; then
    py="${SCRIPT_DIR}/.venv/bin/python"
  fi
  if [[ ! -x "$py" ]]; then
    py="${SYSTEM_PY:-python3}"
  fi
  local errf url
  errf="$(mktemp)"
  url="$(
    cd "$SCRIPT_DIR" && PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" "$py" - <<PY 2>"$errf"
from app.services.setup_wizard import (
    SETUP_ENTRY_FILE,
    SETUP_FLAG,
    build_setup_entry_url,
    ensure_setup_gate_token,
    _ensure_data_dir,
)

if SETUP_FLAG.exists():
    raise SystemExit(0)

base = """${base}""".rstrip("/")
token = ensure_setup_gate_token()
if not token:
    raise SystemExit(0)
url = build_setup_entry_url(base, token=token)
_ensure_data_dir()
SETUP_ENTRY_FILE.write_text(url + chr(10), encoding="utf-8")
try:
    SETUP_ENTRY_FILE.chmod(0o600)
except OSError:
    pass
print(url)
PY
  )" || true
  url="$(printf '%s' "$url" | tr -d '\r\n')"
  if [[ -n "$url" && "$url" == *"?gate="* ]]; then
    rm -f "$errf"
    printf '%s\n' "$url"
    return 0
  fi
  if [[ -s "$errf" ]]; then
    warn "Could not build setup URL (python): $(head -n 2 "$errf" | tr '\n' ' ')"
  fi
  rm -f "$errf"
  return 0
}

print_success() {
  # print_success "Title" [extra lines...]
  # Always prints panel + health URLs. Extra lines are English operator hints.
  local title="$1"
  shift || true
  # Back-compat: ignore legacy --setup-only flag if callers still pass it.
  if [[ "${1:-}" == "--setup-only" ]]; then
    shift || true
  fi
  local port ip user panel_base health_local
  port="$(env_get WEB_PORT "${WEB_PORT:-9000}")"
  ip="$(detect_server_ip)"
  user="$(web_username)"
  panel_base="$(panel_public_base_url)"
  if ssl_is_enabled_on_disk; then
    health_local="https://127.0.0.1:${port}/health"
  else
    health_local="http://127.0.0.1:${port}/health"
  fi
  local body
  body="$(
    echo ""
    printf '%s==========================================%s\n' "$G" "$N"
    printf '%s  SUCCESS · %s%s\n' "$G" "$title" "$N"
    printf '%s==========================================%s\n' "$G" "$N"
    printf '  Web panel:  %s%s/%s\n' "$B" "$panel_base" "$N"
    printf '  Health:     %s%s%s\n' "$B" "$health_local" "$N"
    if [[ -f data/setup_complete.flag ]]; then
      printf '  Username:   %s%s%s\n' "$B" "$user" "$N"
    else
      printf '  Next step:  %sopen the Setup URL below (first-run wizard)%s\n' "$B" "$N"
    fi
    if [[ $# -gt 0 ]]; then
      echo ""
      local line
      for line in "$@"; do
        printf '  %b\n' "$line"
      done
    fi
    printf '%s==========================================%s\n' "$G" "$N"
    echo ""
  )"
  _tty "$body"
  # Also mirror to stdout so captured install logs retain the URLs.
  printf '%s' "$body"
}

require_ubuntu_22_plus() {
  if [[ ! -f /etc/os-release ]]; then
    err "Unsupported system: /etc/os-release not found."
    return 1
  fi
  # shellcheck disable=SC1091
  source /etc/os-release
  if [[ "${ID:-}" != "ubuntu" ]]; then
    err "This tool supports Ubuntu only. Detected: ${PRETTY_NAME:-unknown}"
    return 1
  fi
  local major
  major="$(echo "${VERSION_ID:-0}" | cut -d. -f1)"
  if [[ -z "$major" || "$major" -lt 22 ]]; then
    err "Ubuntu 22.04 or newer is required. Detected: ${PRETTY_NAME:-unknown}"
    return 1
  fi
  ok "OS: ${PRETTY_NAME}"
}

ensure_apt_packages() {
  info "Checking system packages..."
  if ! command -v apt-get >/dev/null 2>&1; then
    err "apt-get not found."
    return 1
  fi
  # Keep a full PATH for apt/debconf postinst scripts (Ubuntu 24+/26 can
  # invoke postgresql.config with a stripped PATH → "pg_lsclusters: not found").
  export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"

  # Core packages required for install/run. nano/certbot are optional (edit/SSL).
  # postgresql-common MUST be present before the server package configures —
  # otherwise debconf prints: pg_lsclusters: not found
  local required=(
    python3 python3-venv python3-pip ca-certificates curl git openssl
    postgresql-common postgresql postgresql-contrib postgresql-client
  )
  local missing=()
  local pkg
  for pkg in "${required[@]}"; do
    if ! dpkg -s "$pkg" >/dev/null 2>&1; then
      missing+=("$pkg")
    fi
  done
  if [[ ${#missing[@]} -eq 0 ]] \
    && command -v python3 >/dev/null 2>&1 \
    && command -v curl >/dev/null 2>&1 \
    && command -v git >/dev/null 2>&1 \
    && command -v psql >/dev/null 2>&1 \
    && command -v pg_dump >/dev/null 2>&1 \
    && command -v pg_restore >/dev/null 2>&1 \
    && command -v pg_lsclusters >/dev/null 2>&1; then
    ok "Prerequisites already installed (skip apt)"
    return 0
  fi
  export DEBIAN_FRONTEND=noninteractive
  sudo_wrap apt-get update -y >/dev/null

  # Phase 1: postgresql-common first (provides /usr/bin/pg_lsclusters).
  if ! dpkg -s postgresql-common >/dev/null 2>&1 \
    || ! command -v pg_lsclusters >/dev/null 2>&1; then
    info "Installing postgresql-common (pg_lsclusters)…"
    if ! sudo_wrap apt-get install -y postgresql-common; then
      err "Failed to install postgresql-common"
      return 1
    fi
  fi

  # Phase 2: remaining packages (including postgresql server/client).
  missing=()
  for pkg in "${required[@]}"; do
    if ! dpkg -s "$pkg" >/dev/null 2>&1; then
      missing+=("$pkg")
    fi
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    info "Installing: ${missing[*]}"
    if ! sudo_wrap env PATH="$PATH" DEBIAN_FRONTEND=noninteractive \
      apt-get install -y "${missing[@]}"; then
      err "apt-get install failed"
      return 1
    fi
  fi

  if ! command -v psql >/dev/null 2>&1; then
    err "psql still missing after apt — install postgresql-client manually"
    return 1
  fi
  if ! command -v pg_dump >/dev/null 2>&1 || ! command -v pg_restore >/dev/null 2>&1; then
    warn "pg_dump/pg_restore missing — installing postgresql-client"
    sudo_wrap env PATH="$PATH" DEBIAN_FRONTEND=noninteractive \
      apt-get install -y postgresql-client || true
  fi
  if ! command -v pg_dump >/dev/null 2>&1 || ! command -v pg_restore >/dev/null 2>&1; then
    err "pg_dump/pg_restore still missing — install postgresql-client manually (backups will fail)"
    return 1
  fi
  if ! command -v pg_lsclusters >/dev/null 2>&1; then
    warn "pg_lsclusters still missing — installing postgresql-common again"
    sudo_wrap apt-get install -y --reinstall postgresql-common || true
  fi
  if command -v pg_lsclusters >/dev/null 2>&1; then
    ok "Prerequisites ready (pg_lsclusters=$(command -v pg_lsclusters))"
  else
    warn "Prerequisites installed but pg_lsclusters not in PATH — setup_postgres will use /etc/postgresql fallback"
    ok "Prerequisites ready"
  fi
}

# Lightweight: ensure backup tools exist (safe to call from Update on existing installs).
ensure_pg_client_tools() {
  export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"
  if command -v pg_dump >/dev/null 2>&1 && command -v pg_restore >/dev/null 2>&1; then
    ok "pg_dump/pg_restore available"
    return 0
  fi
  if ! command -v apt-get >/dev/null 2>&1; then
    warn "pg_dump missing and apt-get unavailable — backups will fail"
    return 1
  fi
  info "Installing postgresql-client (required for backups)…"
  export DEBIAN_FRONTEND=noninteractive
  sudo_wrap apt-get update -y >/dev/null || true
  if sudo_wrap env PATH="$PATH" DEBIAN_FRONTEND=noninteractive \
    apt-get install -y postgresql-client; then
    if command -v pg_dump >/dev/null 2>&1 && command -v pg_restore >/dev/null 2>&1; then
      ok "postgresql-client installed (pg_dump=$(command -v pg_dump))"
      return 0
    fi
  fi
  warn "Could not install postgresql-client — run: sudo apt install postgresql-client"
  return 1
}

# Start local PostgreSQL and ensure a DATABASE_URL for fresh installs.
# Honors PGCLOCK_DATABASE_URL (external/managed Postgres).
ensure_postgresql() {
  info "Preparing PostgreSQL..."

  if [[ -n "${PGCLOCK_DATABASE_URL:-}" ]]; then
    case "${PGCLOCK_DATABASE_URL}" in
      postgresql://*|postgresql+asyncpg://*|postgres://*)
        ok "Using PGCLOCK_DATABASE_URL from environment (will verify TCP)"
        ;;
      *)
        err "PGCLOCK_DATABASE_URL must be a PostgreSQL URL (got non-Postgres value)."
        return 1
        ;;
    esac
  fi

  if [[ -z "${PGCLOCK_DATABASE_URL:-}" && -f .env ]]; then
    local existing
    existing="$(env_get DATABASE_URL "")"
    case "$existing" in
      postgresql://*|postgresql+asyncpg://*|postgres://*)
        export PGCLOCK_DATABASE_URL="$existing"
        ok "Found PostgreSQL DATABASE_URL in existing .env"
        ;;
      "")
        ;;
      *)
        err "Unsupported DATABASE_URL in .env (PostgreSQL required)."
        return 1
        ;;
    esac
  fi

  # Local server for default installs (and when .env already has local PG URL).
  if systemctl list-unit-files postgresql.service >/dev/null 2>&1 \
    || dpkg -s postgresql >/dev/null 2>&1; then
    sudo_wrap systemctl enable postgresql >/dev/null 2>&1 || true
    sudo_wrap systemctl start postgresql >/dev/null 2>&1 || true
    # Debian multi-cluster: also start the cluster on 5432 if pg_ctlcluster exists.
    if command -v pg_lsclusters >/dev/null 2>&1 && command -v pg_ctlcluster >/dev/null 2>&1; then
      local _pg_line _pg_ver _pg_name
      _pg_line="$(pg_lsclusters --no-header 2>/dev/null | awk '$3=="5432"{print; exit}')"
      if [[ -n "$_pg_line" ]]; then
        _pg_ver="$(awk '{print $1}' <<<"$_pg_line")"
        _pg_name="$(awk '{print $2}' <<<"$_pg_line")"
        sudo_wrap pg_ctlcluster "$_pg_ver" "$_pg_name" start >/dev/null 2>&1 || true
      fi
    fi
  fi

  if command -v pg_isready >/dev/null 2>&1; then
    local i ready=0
    for i in $(seq 1 45); do
      # Prefer TCP probe — works as root or non-root without `sudo -u` pitfalls.
      if pg_isready -h 127.0.0.1 -q 2>/dev/null; then
        ready=1
        break
      fi
      # Socket-only clusters still count as "postgres up"; setup_postgres.sh
      # will enable listen_addresses=localhost before emitting DATABASE_URL.
      # Use `sudo -u` even as root — sudo_wrap drops -u when already root.
      if sudo -u postgres pg_isready -q 2>/dev/null \
        || pg_isready -q 2>/dev/null; then
        ready=1
        break
      fi
      sleep 1
    done
    if [[ "$ready" -ne 1 ]]; then
      err "PostgreSQL did not become ready. Check: systemctl status postgresql"
      return 1
    fi
  fi

  # Reuse existing URL only if TCP auth still works; else re-provision local.
  # Never skip verify for env-provided URLs (that caused silent dead panels).
  if [[ -n "${PGCLOCK_DATABASE_URL:-}" ]]; then
    if DATABASE_URL="${PGCLOCK_DATABASE_URL}" python3 - <<'PY' 2>/dev/null
import os, subprocess, urllib.parse
raw = os.environ["DATABASE_URL"].strip()
for prefix in ("postgresql+asyncpg://", "postgres://", "postgresql://"):
    if raw.startswith(prefix):
        raw = "postgresql://" + raw[len(prefix):]
        break
u = urllib.parse.urlparse(raw)
user = urllib.parse.unquote(u.username or "")
password = urllib.parse.unquote(u.password or "") if u.password is not None else ""
host = u.hostname or "127.0.0.1"
port = str(u.port or 5432)
dbname = (u.path or "/pgclock").lstrip("/") or "pgclock"
# Reject Unix-socket URLs — panel/asyncpg cannot use them.
qs = urllib.parse.parse_qs(u.query)
host_q = (qs.get("host") or [""])[0]
if host_q.startswith("/") or (not u.hostname and host_q.startswith("/")):
    raise SystemExit(1)
env = os.environ.copy()
env["PGPASSWORD"] = password
# Clear conflicting libpq overrides from the installer shell.
for k in ("PGHOST", "PGHOSTADDR", "PGPORT", "PGCLUSTER", "PGPASSFILE"):
    env.pop(k, None)
r = subprocess.run(
    ["psql", "-h", host, "-p", port, "-U", user, "-d", dbname, "-w", "-v", "ON_ERROR_STOP=1", "-c", "SELECT 1"],
    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
)
raise SystemExit(0 if r.returncode == 0 else 1)
PY
    then
      ok "PostgreSQL ready (existing DATABASE_URL)"
      return 0
    fi
    # Only auto-reprovision when the URL points at local Postgres.
    local _db_host
    _db_host="$(
      DATABASE_URL="${PGCLOCK_DATABASE_URL}" python3 - <<'PY'
import os, urllib.parse
raw = os.environ["DATABASE_URL"].strip()
for prefix in ("postgresql+asyncpg://", "postgres://", "postgresql://"):
    if raw.startswith(prefix):
        raw = "postgresql://" + raw[len(prefix):]
        break
u = urllib.parse.urlparse(raw)
print(u.hostname or "")
PY
    )"
    case "${_db_host}" in
      127.0.0.1|localhost|"" )
        warn "Existing DATABASE_URL is not reachable — re-provisioning local Postgres role/db"
        unset PGCLOCK_DATABASE_URL
        ;;
      *)
        err "PGCLOCK_DATABASE_URL / DATABASE_URL is not reachable at ${_db_host}."
        err "Fix the remote Postgres auth/URL, or unset it to provision local Postgres."
        return 1
        ;;
    esac
  fi

  local emit_file
  # Prefer project data/ over /tmp: sticky + fs.protected_regular blocks root
  # from overwriting another user's pre-created file under /tmp.
  mkdir -p "${SCRIPT_DIR}/data"
  emit_file="${SCRIPT_DIR}/data/.pgclock_database_url.tmp"
  rm -f "$emit_file"
  # Run as root so role/db creation works; read URL back via sudo (file may be root-owned).
  # Clear PG* so a polluted installer shell cannot point setup at the wrong cluster.
  if ! sudo_wrap env -u PGHOST -u PGHOSTADDR -u PGPORT -u PGCLUSTER -u PGPASSWORD -u PGPASSFILE \
    PGCLOCK_EMIT_URL_FILE="$emit_file" \
    bash "${SCRIPT_DIR}/scripts/setup_postgres.sh" pgclock pgclock; then
    sudo_wrap rm -f "$emit_file" 2>/dev/null || rm -f "$emit_file"
    err "Failed to provision PostgreSQL database (scripts/setup_postgres.sh)."
    return 1
  fi
  if ! sudo_wrap test -s "$emit_file"; then
    sudo_wrap rm -f "$emit_file" 2>/dev/null || rm -f "$emit_file"
    err "setup_postgres.sh did not emit DATABASE_URL."
    return 1
  fi
  export PGCLOCK_DATABASE_URL
  PGCLOCK_DATABASE_URL="$(sudo_wrap cat "$emit_file" | tr -d '\r\n')"
  sudo_wrap rm -f "$emit_file" 2>/dev/null || rm -f "$emit_file"
  case "${PGCLOCK_DATABASE_URL}" in
    postgresql://*|postgresql+asyncpg://*|postgres://*)
      ok "PostgreSQL database provisioned (role/db: pgclock)"
      ;;
    *)
      err "Invalid URL from setup_postgres.sh"
      return 1
      ;;
  esac
}

# Panel venv targets CPython 3.10–3.12 (wheels); app/py_compat.py covers what 3.10
# lacks. 3.13+ often builds from source and stalls/OOMs on small VPS — prefer 3.12.
_python_minor() {
  local bin="$1"
  "$bin" -c 'import sys; print(sys.version_info.minor)' 2>/dev/null || echo ""
}

_python_is_supported() {
  local bin="$1"
  local maj min
  maj="$("$bin" -c 'import sys; print(sys.version_info.major)' 2>/dev/null || echo 0)"
  min="$(_python_minor "$bin")"
  [[ "$maj" == "3" && -n "$min" && "$min" -ge 10 && "$min" -le 12 ]]
}

_try_apt_install_python312() {
  # Distro may only ship 3.13/3.14 (e.g. newer Ubuntu). Prefer archive 3.12,
  # then deadsnakes PPA. Never swallow apt errors — operators need the reason.
  command -v apt-get >/dev/null 2>&1 || return 1
  export DEBIAN_FRONTEND=noninteractive
  info "Trying to install Python 3.12 for the panel venv…"
  sudo_wrap apt-get update -y || true
  if sudo_wrap apt-get install -y python3.12 python3.12-venv; then
    command -v python3.12 >/dev/null 2>&1 && return 0
  fi
  warn "python3.12 not in default apt — trying deadsnakes PPA…"
  sudo_wrap apt-get install -y software-properties-common ca-certificates gnupg || true
  if sudo_wrap add-apt-repository -y ppa:deadsnakes/ppa; then
    sudo_wrap apt-get update -y || true
    if sudo_wrap apt-get install -y python3.12 python3.12-venv python3.12-dev; then
      command -v python3.12 >/dev/null 2>&1 && return 0
    fi
  fi
  err "Could not install python3.12 automatically."
  err "Manual: sudo add-apt-repository -y ppa:deadsnakes/ppa && sudo apt update && sudo apt install -y python3.12 python3.12-venv"
  return 1
}

ensure_python() {
  # Order: pinned 3.12 → 3.11 → 3.10 → generic python3 only if 3.10–3.12; else install 3.12.
  local candidates=(python3.12 python3.11 python3.10)
  local c=""
  SYSTEM_PY=""
  for c in "${candidates[@]}"; do
    if command -v "$c" >/dev/null 2>&1 && _python_is_supported "$c"; then
      SYSTEM_PY="$c"
      break
    fi
  done
  if [[ -z "$SYSTEM_PY" ]] && command -v python3 >/dev/null 2>&1; then
    if _python_is_supported python3; then
      SYSTEM_PY=python3
    fi
  fi
  if [[ -z "$SYSTEM_PY" ]]; then
    if _try_apt_install_python312 && _python_is_supported python3.12; then
      SYSTEM_PY=python3.12
    fi
  fi
  if [[ -z "$SYSTEM_PY" ]]; then
    local have=""
    if command -v python3 >/dev/null 2>&1; then
      have=" Detected: python3 $($(command -v python3) -c 'import sys; print("%d.%d" % (sys.version_info.major, sys.version_info.minor))' 2>/dev/null || echo '?')."
    fi
    err "Need Python 3.10–3.12 for install (3.12 recommended).${have}"
    err "Try: sudo add-apt-repository -y ppa:deadsnakes/ppa && sudo apt update && sudo apt install -y python3.12 python3.12-venv"
    err "Python 3.13+ often compiles packages from source and hangs on small VPS."
    return 1
  fi
  ok "Python $($SYSTEM_PY -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")') ($SYSTEM_PY)"
}

ensure_venv() {
  if [[ -z "${SYSTEM_PY:-}" ]]; then
    ensure_python || return 1
  fi
  # Recreate venv when it was built with an unsupported interpreter (e.g. 3.14).
  if [[ -x .venv/bin/python ]]; then
    if ! _python_is_supported .venv/bin/python; then
      local old_ver
      old_ver="$(.venv/bin/python -c 'import sys; print("%d.%d" % (sys.version_info.major, sys.version_info.minor))' 2>/dev/null || echo '?')"
      warn "Existing .venv uses Python ${old_ver} (unsupported) — recreating with $($SYSTEM_PY -c 'import sys; print("%d.%d" % (sys.version_info.major, sys.version_info.minor))')…"
      rm -rf .venv
    fi
  fi
  if [[ ! -d .venv ]]; then
    info "Creating virtualenv with $SYSTEM_PY…"
    if ! "$SYSTEM_PY" -m venv .venv; then
      err "Could not create the Python virtualenv"
      return 1
    fi
    ok "venv created"
  else
    ok "venv exists"
  fi
  # shellcheck disable=SC1091
  source .venv/bin/activate
  local hash_file=".venv/.requirements.sha256"
  local new_hash=""
  if command -v sha256sum >/dev/null 2>&1; then
    new_hash="$(sha256sum requirements.txt | awk '{print $1}')"
  elif command -v shasum >/dev/null 2>&1; then
    new_hash="$(shasum -a 256 requirements.txt | awk '{print $1}')"
  fi
  if [[ -n "$new_hash" && -f "$hash_file" && "$(cat "$hash_file" 2>/dev/null)" == "$new_hash" && -x .venv/bin/python ]]; then
    ok "Python dependencies unchanged (skip pip)"
  else
    # No -q: weak VPS look "stuck" after venv; show pip progress.
    info "Installing Python packages (first run can take several minutes)…"
    # The hash is stored only after success, so a failed install is tried again.
    if ! pip install -r requirements.txt --disable-pip-version-check --no-input; then
      err "Python packages could not be installed. Check network access to PyPI, then retry."
      return 1
    fi
    if [[ -n "$new_hash" ]]; then
      printf '%s\n' "$new_hash" > "$hash_file"
    fi
    ok "Python dependencies installed"
  fi
  install_optional_python_deps
  PY="${SCRIPT_DIR}/.venv/bin/python"
  PIP="${SCRIPT_DIR}/.venv/bin/pip"
}

# Packages outside requirements.txt (see app/services/optional_packages.py). Best effort: the service
# starts without them and installs them itself, so a server without the package index is not blocked.
install_optional_python_deps() {
  [[ -f requirements-optional.txt ]] || return 0
  local hash_file=".venv/.requirements-optional.sha256"
  local new_hash=""
  if command -v sha256sum >/dev/null 2>&1; then
    new_hash="$(sha256sum requirements-optional.txt | awk '{print $1}')"
  fi
  if [[ -n "$new_hash" && -f "$hash_file" && "$(cat "$hash_file" 2>/dev/null)" == "$new_hash" ]]; then
    return 0
  fi
  info "Installing optional Python packages…"
  if pip install -r requirements-optional.txt --disable-pip-version-check --no-input --timeout 20 --retries 2; then
    [[ -n "$new_hash" ]] && printf '%s\n' "$new_hash" > "$hash_file"
    ok "Optional Python packages installed"
  else
    warn "Optional Python packages were not installed; the service retries them after it starts"
  fi
  return 0
}

service_installed() {
  [[ -f "$SERVICE_PATH" ]] || systemctl list-unit-files 2>/dev/null | grep -q "^${SERVICE_NAME}.service"
}

service_active() {
  systemctl is-active --quiet "$SERVICE_NAME" 2>/dev/null
}

env_get() {
  local key="$1"
  local fallback="${2:-}"
  if [[ ! -f .env ]]; then
    printf '%s\n' "$fallback"
    return
  fi
  local line
  line="$(grep -E "^${key}=" .env | tail -n1 || true)"
  if [[ -z "$line" ]]; then
    printf '%s\n' "$fallback"
    return
  fi
  local val="${line#*=}"
  val="${val%\"}"
  val="${val#\"}"
  val="${val%\'}"
  val="${val#\'}"
  printf '%s\n' "$val"
}

env_upsert() {
  # Set KEY=value in .env (create file if missing). Values are double-quoted.
  local key="$1"
  local val="${2:-}"
  local py="${PY:-}"
  if [[ -z "$py" || ! -x "$py" ]]; then
    py="${SYSTEM_PY:-python3}"
  fi
  KEY="$key" VAL="$val" "$py" - <<'PY'
import os, re
from pathlib import Path
path = Path(".env")
key = os.environ["KEY"]
val = os.environ.get("VAL", "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
line = f'{key}="{val}"'
text = path.read_text(encoding="utf-8") if path.exists() else ""
if re.search(rf"^{re.escape(key)}=", text, flags=re.M):
    text = re.sub(rf"^{re.escape(key)}=.*$", line, text, count=1, flags=re.M)
else:
    text = text.rstrip("\n") + ("\n" if text else "") + line + "\n"
path.write_text(text, encoding="utf-8")
path.chmod(0o600)
PY
}

normalize_channel() {
  local raw="${1:-}"
  raw="$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  case "$raw" in
    dev|develop|development|unstable) printf 'dev' ;;
    main|master|stable|prod|production|"") printf 'main' ;;
    *) printf 'main' ;;
  esac
}

# INSTALL_CHANNEL is set by menu (install-main/install-dev), CLI arg, or env/.env.
set_install_channel() {
  local raw="${1:-}"
  if [[ -z "$raw" ]]; then
    raw="${PGCLOCK_CHANNEL:-${PGCLOCK_BRANCH:-}}"
  fi
  # Prefer the channel already saved on this install (dev servers stay on dev).
  if [[ -z "$raw" && -f .env ]]; then
    raw="$(env_get DEPLOYED_CHANNEL "$(env_get UPDATE_CHANNEL "")")"
  fi
  if [[ -z "$raw" ]]; then
    raw="main"
  fi
  INSTALL_CHANNEL="$(normalize_channel "$raw")"
  ok "Channel: ${INSTALL_CHANNEL}"
}

persist_channel_env() {
  local ch
  ch="$(normalize_channel "${1:-${INSTALL_CHANNEL:-main}}")"
  env_upsert UPDATE_CHANNEL "$ch"
  env_upsert DEPLOYED_CHANNEL "$ch"
  ok "Channel saved in .env: ${ch}"
}

# Hard reset keeps runtime state: config, database files, venv and .env backups.
git_clean_keep_runtime() {
  git clean -fd --exclude=.env --exclude=data --exclude=.venv --exclude='.env.bak.*' \
    --exclude='.env.restored.*' >/dev/null 2>&1 || true
}

# A shallow install stays shallow: only the newest commit is downloaded.
fetch_from_origin() {
  local limit="$1"
  shift
  if [[ "$(git rev-parse --is-shallow-repository 2>/dev/null)" == "true" ]]; then
    timeout "$limit" git fetch --no-tags --depth 1 origin "$@"
  else
    timeout "$limit" git fetch --no-tags origin "$@"
  fi
}

# Download the channel tip (or PGCLOCK_REF) without changing any file on disk.
# Sets FETCHED_COMMIT.
fetch_channel_code() {
  local ch fetch_err
  ch="$(normalize_channel "${1:-${INSTALL_CHANNEL:-main}}")"
  FETCHED_COMMIT=""
  if [[ ! -d .git ]]; then
    warn "Not a git repo — skipped channel sync (using files on disk)."
    return 0
  fi
  point_origin_at_repo
  if [[ -n "${PGCLOCK_REF:-}" ]]; then
    fetch_pinned_code "$PGCLOCK_REF"
    return
  fi
  info "Downloading origin/${ch}…"
  # A single-branch clone only has +refs/heads/main:… in remote.origin.fetch.
  # Plain `git fetch origin dev` then lands on FETCH_HEAD and never creates
  # refs/remotes/origin/dev — Update then dies with "origin/dev not found".
  # Keep channel tips permanently so later fetches stay reliable.
  if ! git config --get-all remote.origin.fetch 2>/dev/null \
      | grep -qx "+refs/heads/${ch}:refs/remotes/origin/${ch}"; then
    git config --add remote.origin.fetch \
      "+refs/heads/${ch}:refs/remotes/origin/${ch}" 2>/dev/null || true
  fi
  fetch_err="$(mktemp)"
  if ! fetch_from_origin 120 "+refs/heads/${ch}:refs/remotes/origin/${ch}" 2>"$fetch_err"; then
    # Last resort: full heads fetch (still no tags).
    if ! fetch_from_origin 180 '+refs/heads/*:refs/remotes/origin/*' 2>>"$fetch_err"; then
      err "Could not fetch origin/${ch}. Check network / GitHub access."
      [[ -s "$fetch_err" ]] && warn "git: $(tr '\n' ' ' <"$fetch_err" | head -c 300)"
      rm -f "$fetch_err"
      return 1
    fi
  fi
  rm -f "$fetch_err"
  if ! FETCHED_COMMIT="$(git rev-parse --verify -q "origin/${ch}^{commit}")"; then
    FETCHED_COMMIT=""
    err "Remote branch origin/${ch} not found after fetch."
    warn "Try: git fetch origin '+refs/heads/${ch}:refs/remotes/origin/${ch}'"
    return 1
  fi
}

# Put the downloaded code in place; downloads it first when that was not done yet.
sync_code_to_channel() {
  local ch
  ch="$(normalize_channel "${1:-${INSTALL_CHANNEL:-main}}")"
  if [[ -z "$FETCHED_COMMIT" ]]; then
    fetch_channel_code "$ch" || return 1
    [[ -n "$FETCHED_COMMIT" ]] || return 0
  fi
  local commit="$FETCHED_COMMIT" label="origin/${ch}"
  FETCHED_COMMIT=""
  # Keep runtime files; hard-sync the tree to the downloaded commit.
  if [[ -n "${PGCLOCK_REF:-}" ]]; then
    label="$PGCLOCK_REF"
    git checkout -f -q --detach "$commit" || return 1
  else
    git checkout -f -q -B "$ch" "$commit" || return 1
  fi
  git reset --hard -q "$commit" || return 1
  git_clean_keep_runtime
  ok "Code synced to ${label} (${commit:0:12})"
}

# Code that does not know the database's migration cannot run on it: refuse
# before anything stops or changes.
ensure_code_not_older_than_schema() {
  [[ -n "$FETCHED_COMMIT" ]] || return 0
  local revision
  revision="$(db_schema_revision)"
  [[ "$revision" =~ ^[A-Za-z0-9_]+$ ]] || return 0
  git cat-file -e "${FETCHED_COMMIT}:alembic/versions" 2>/dev/null || return 0
  if git grep -q -E "^revision(: *str)? *= *[\"']${revision}[\"']" "$FETCHED_COMMIT" -- alembic/versions; then
    return 0
  fi
  err "The database is newer (${revision}) than the version you chose — nothing was changed."
  warn "Choose the channel this server runs on (dev), or wait until that version reaches main."
  return 1
}

point_origin_at_repo() {
  local repo_url="${PGCLOCK_REPO:-$PGCLOCK_DEFAULT_REPO}"
  git remote get-url origin >/dev/null 2>&1 || \
    git remote add origin "$repo_url" 2>/dev/null || true
  # Re-point every run so stale mirrors or dead remotes do not stick.
  git remote set-url origin "$repo_url" 2>/dev/null || true
}

# PGCLOCK_REF pins a tag or full commit SHA instead of the channel tip.
fetch_pinned_code() {
  local ref="$1" fetch_err
  if [[ "$ref" == -* || "$ref" =~ [[:space:]] ]]; then
    err "PGCLOCK_REF is not a valid tag or commit: ${ref}"
    return 1
  fi
  info "Downloading pinned ref ${ref}…"
  fetch_err="$(mktemp)"
  # A plain fetch lands the ref (branch, tag or SHA) on FETCH_HEAD without
  # needing a matching local ref, which a --no-tags clone never has.
  if ! fetch_from_origin 120 "$ref" 2>"$fetch_err"; then
    err "Could not fetch ${ref}. Use an existing tag or a full commit SHA."
    [[ -s "$fetch_err" ]] && warn "git: $(tr '\n' ' ' <"$fetch_err" | head -c 300)"
    rm -f "$fetch_err"
    return 1
  fi
  rm -f "$fetch_err"
  if ! FETCHED_COMMIT="$(git rev-parse --verify -q 'FETCH_HEAD^{commit}')"; then
    FETCHED_COMMIT=""
    err "${ref} does not point at a commit."
    return 1
  fi
}

panel_is_installed() {
  [[ -f .env ]]
}

read_hw_summary() {
  # Prints: "<mem_gib_approx> <cores>"
  local mem_kb=0 cores=1
  if [[ -r /proc/meminfo ]]; then
    mem_kb="$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null || echo 0)"
  fi
  cores="$(nproc 2>/dev/null || echo 1)"
  [[ -z "$cores" || "$cores" -lt 1 ]] && cores=1
  local mem_mib=$(( mem_kb / 1024 ))
  printf '%s %s' "$mem_mib" "$cores"
}

hw_is_minimal() {
  # Warn when ≈1 GiB RAM and a single CPU core (small VPS class).
  local mem_mib=0 cores=1
  read -r mem_mib cores <<<"$(read_hw_summary)"
  [[ "$cores" -eq 1 && "$mem_mib" -le 1100 ]]
}

write_env_file() {
  local py="${PY:-}"
  if [[ -z "$py" || ! -x "$py" ]]; then
    py="${SYSTEM_PY:-python3}"
  fi
  WEB_ADMIN_PASSWORD="$WEB_ADMIN_PASSWORD" \
  BOT_TOKEN="$BOT_TOKEN" \
  BOT_USERNAME="$BOT_USERNAME" \
  ADMIN_IDS="$ADMIN_IDS" \
  PG_BASE_URL="$PG_BASE_URL" \
  PG_USERNAME="$PG_USERNAME" \
  PG_PASSWORD="$PG_PASSWORD" \
  WEB_PORT="$WEB_PORT" \
  WEB_SECRET="$WEB_SECRET" \
  WEB_ADMIN_USER="$WEB_ADMIN_USER" \
  PUBLIC_BASE_URL="$PUBLIC_BASE_URL" \
  CURRENCY="$CURRENCY" \
  UPDATE_CHANNEL="$(normalize_channel "${INSTALL_CHANNEL:-main}")" \
  DEPLOYED_CHANNEL="$(normalize_channel "${INSTALL_CHANNEL:-main}")" \
  "$py" - <<'PY'
import json, os, subprocess, sys
from pathlib import Path
payload = {
    "BOT_TOKEN": os.environ["BOT_TOKEN"],
    "BOT_USERNAME": os.environ["BOT_USERNAME"],
    "ADMIN_IDS": os.environ["ADMIN_IDS"],
    "PG_BASE_URL": os.environ["PG_BASE_URL"],
    "PG_USERNAME": os.environ["PG_USERNAME"],
    "PG_PASSWORD": os.environ["PG_PASSWORD"],
    "WEB_HOST": "0.0.0.0",
    "WEB_PORT": os.environ["WEB_PORT"],
    "WEB_SECRET": os.environ["WEB_SECRET"],
    "WEB_ADMIN_USER": os.environ["WEB_ADMIN_USER"],
    "WEB_ADMIN_PASSWORD": os.environ["WEB_ADMIN_PASSWORD"],
    # Fresh installs always write PostgreSQL (provisioned by ensure_postgresql).
    "DATABASE_URL": os.environ.get("PGCLOCK_DATABASE_URL", "").strip(),
    "WEBHOOK_URL": "",
    "WEBHOOK_PATH": "/telegram/webhook",
    "PUBLIC_BASE_URL": os.environ.get("PUBLIC_BASE_URL", ""),
    "CURRENCY": os.environ.get("CURRENCY", "Toman"),
    "DEFAULT_LOCALE": "fa",
    "UPDATE_CHANNEL": os.environ.get("UPDATE_CHANNEL", "main").strip() or "main",
    "DEPLOYED_CHANNEL": os.environ.get("DEPLOYED_CHANNEL", "main").strip() or "main",
}
db_url = payload["DATABASE_URL"]
if not db_url.startswith(("postgresql://", "postgresql+asyncpg://", "postgres://")):
    print(
        "DATABASE_URL missing or not PostgreSQL — ensure_postgresql must run first",
        file=sys.stderr,
    )
    sys.exit(1)
proc = subprocess.run(
    [sys.executable, str(Path("scripts/write_env.py"))],
    input=json.dumps(payload),
    text=True,
    check=True,
    capture_output=True,
)
print(proc.stdout.strip())
PY
}

install_restart_helper() {
  local service_user="${1:-$(whoami)}"
  local ctl_src="${SCRIPT_DIR}/scripts/pgclockbot-ctl"
  local ctl_dst="/usr/local/lib/pgclockbot/ctl"
  local sudoers_path="/etc/sudoers.d/pgclockbot"
  if [[ ! -f "$ctl_src" ]]; then
    warn "restart helper source missing: ${ctl_src}"
    return 1
  fi
  local tmp_ctl tmp_sudoers
  tmp_ctl="$(mktemp)"
  tmp_sudoers="$(mktemp)"
  cp "$ctl_src" "$tmp_ctl"
  chmod 755 "$tmp_ctl"
  cat > "$tmp_sudoers" <<EOF
# Managed by PGClockBot — passwordless service control for panel SSL/updates/CLI
${service_user} ALL=(root) NOPASSWD: ${ctl_dst} *
${service_user} ALL=(root) NOPASSWD: /bin/systemctl start ${SERVICE_NAME}, /usr/bin/systemctl start ${SERVICE_NAME}, /bin/systemctl stop ${SERVICE_NAME}, /usr/bin/systemctl stop ${SERVICE_NAME}, /bin/systemctl restart ${SERVICE_NAME}, /usr/bin/systemctl restart ${SERVICE_NAME}, /bin/systemctl try-restart ${SERVICE_NAME}, /usr/bin/systemctl try-restart ${SERVICE_NAME}, /bin/systemctl enable ${SERVICE_NAME}, /usr/bin/systemctl enable ${SERVICE_NAME}, /bin/systemctl is-active ${SERVICE_NAME}, /usr/bin/systemctl is-active ${SERVICE_NAME}
EOF
  chmod 440 "$tmp_sudoers"
  sudo_wrap install -d -m 755 /usr/local/lib/pgclockbot
  sudo_wrap install -m 755 "$tmp_ctl" "$ctl_dst"
  sudo_wrap install -m 440 "$tmp_sudoers" "$sudoers_path"
  if sudo_wrap visudo -cf "$sudoers_path" >/dev/null 2>&1; then
    ok "Passwordless restart helper installed for ${service_user}"
  else
    warn "sudoers validation failed — removing ${sudoers_path}"
    sudo_wrap rm -f "$sudoers_path" || true
  fi
  rm -f "$tmp_ctl" "$tmp_sudoers"
  # Global CLI (best-effort)
  if [[ -f "${SCRIPT_DIR}/scripts/install_global_cli.sh" ]]; then
    sudo_wrap bash "${SCRIPT_DIR}/scripts/install_global_cli.sh" "${SCRIPT_DIR}" \
      && ok "Global pgclock CLI installed → /usr/local/bin/pgclock" \
      || warn "Global CLI install skipped/failed"
  fi
}

install_systemd() {
  # $1 = service user, $2 = start now (1/0, default 1).
  # Update passes 0 so we can stop → sync → migrate → start once (avoid hang).
  local service_user="${1:-$(whoami)}"
  local start_now="${2:-1}"
  local content
  content="[Unit]
Description=PGClockBot — PasarGuard Telegram shop
After=network.target postgresql.service
Wants=postgresql.service

[Service]
Type=simple
User=${service_user}
WorkingDirectory=${SCRIPT_DIR}
# Include system bins so pg_dump/pg_restore (postgresql-client) are visible to the bot.
Environment=PATH=${SCRIPT_DIR}/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
Environment=PGCLOCKBOT_SERVICE_USER=${service_user}
# Fail fast in journal if boot/init_db hangs (uvicorn binds only after lifespan).
TimeoutStartSec=180
# A hung Python stop must not block Update for minutes.
TimeoutStopSec=45
# Every shop bot, panel request and database connection is an open file; the default 1024 runs out.
LimitNOFILE=65536
# Port 443 for the domain of a bot this install was moved from; without root the service may not open it.
AmbientCapabilities=CAP_NET_BIND_SERVICE
ExecStart=${SCRIPT_DIR}/.venv/bin/python run.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"
  local tmp
  tmp="$(mktemp)"
  printf '%s\n' "$content" > "$tmp"
  sudo_wrap cp "$tmp" "$SERVICE_PATH"
  rm -f "$tmp"
  sudo_wrap systemctl daemon-reload
  sudo_wrap systemctl enable "$SERVICE_NAME"
  if [[ "$start_now" == "1" ]]; then
    sudo_wrap systemctl restart "$SERVICE_NAME" 2>/dev/null \
      || sudo_wrap systemctl start "$SERVICE_NAME"
  fi
  install_restart_helper "$service_user" || true
  # Ensure global CLI points at this install
  if [[ -f "${SCRIPT_DIR}/scripts/install_global_cli.sh" ]]; then
    sudo_wrap bash "${SCRIPT_DIR}/scripts/install_global_cli.sh" "${SCRIPT_DIR}" || true
  fi
  ok "systemd service enabled: ${SERVICE_NAME}"
}

_systemctl_cmd() {
  # Run systemctl with an outer timeout so a stuck unit cannot freeze the menu.
  local seconds="${1:-60}"
  shift
  if command -v timeout >/dev/null 2>&1; then
    if [[ "$(id -u)" -eq 0 ]]; then
      timeout "$seconds" systemctl "$@"
    else
      timeout "$seconds" sudo systemctl "$@"
    fi
  else
    sudo_wrap systemctl "$@"
  fi
}

stop_service_if_any() {
  # Stop before git reset/clean so Update does not rewrite files under a live process
  # (that is what makes systemctl restart hang on SIGTERM).
  if ! service_installed; then
    return 0
  fi
  local state
  state="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || echo unknown)"
  case "$state" in
    active|activating|deactivating|reloading)
      info "Stopping ${SERVICE_NAME} before code sync (was ${state})…"
      if ! _systemctl_cmd 50 stop "$SERVICE_NAME"; then
        warn "Graceful stop timed out — sending SIGKILL"
        sudo_wrap systemctl kill -s SIGKILL "$SERVICE_NAME" 2>/dev/null || true
        sleep 1
      fi
      ;;
  esac
  return 0
}

restart_service_if_any() {
  if service_installed; then
    info "Restarting ${SERVICE_NAME}..."
    if ! _systemctl_cmd 60 restart "$SERVICE_NAME"; then
      warn "systemctl restart timed out — trying start"
      _systemctl_cmd 30 start "$SERVICE_NAME" || true
    fi
    local port
    port="$(env_get WEB_PORT 9000)"
    [[ -z "$port" ]] && port=9000
    info "Waiting for panel on :${port}…"
    if wait_port_listen "$port" 90; then
      ok "Service restarted — panel listening on :${port}"
      return 0
    fi
    err "Panel did not open port ${port} after restart"
    warn "Recent logs:"
    sudo_wrap journalctl -u "$SERVICE_NAME" -n 40 --no-pager 2>/dev/null || true
    return 1
  else
    warn "systemd service not installed. Start manually:"
    echo -e "    ${C}source .venv/bin/activate && python run.py${N}"
    return 0
  fi
}

# ── actions ─────────────────────────────────────────────
ensure_monitor_xray() {
  step "Connection-test Xray"
  if "$PY" -m app.cli.connection_monitor_install --root "$SCRIPT_DIR"; then
    ok "Xray is ready; choose a Test user and hosts in the panel"
  else
    warn "Xray setup did not finish; the bot can still run. Retry: bash pgclock.sh xray"
  fi
}

cmd_xray() {
  [[ -x "$PY" && -f .env ]] || { err "Run Install first."; return 1; }
  "$PY" -m app.cli.connection_monitor_install --root "$SCRIPT_DIR" || return 1
  restart_service_if_any
}

has_terminal() { { : </dev/tty; } 2>/dev/null; }

# Install on a server whose panel is already set up. Prints update, repair or
# cancel; scripts without a terminal keep the old meaning: repair.
choose_existing_install_action() {
  local choice=""
  if ! has_terminal; then
    echo repair
    return 0
  fi
  _menu_line "  ${Y}!${N} PGClockBot is already installed in ${SCRIPT_DIR}."
  _menu_line "  ${B}1)${N} Update   New version, with a backup and automatic rollback (recommended)"
  _menu_line "  ${B}2)${N} Repair   Reinstall packages, database access and the service; data is kept"
  _menu_line "  ${B}0)${N} Back     Change nothing"
  prompt_read choice "  ${B}Select${N}: "
  case "$choice" in
    1) echo update ;;
    2) echo repair ;;
    *) echo cancel ;;
  esac
}

# Each copy holds every secret of the server, so only the newest three stay.
copy_env_aside() {
  cp .env ".env.bak.$(date +%Y%m%d%H%M%S)" || return 1
  chmod 600 .env.bak.* 2>/dev/null || true
  local old
  while IFS= read -r old; do
    rm -f -- "$old"
  done < <(ls -1t .env.bak.* 2>/dev/null | tail -n +4)
}

# A repair may be the cure for a database that does not answer, so a missing
# backup asks the operator instead of ending the repair.
backup_before_repair() {
  copy_env_aside || return 1
  if [[ -z "$(db_schema_revision)" ]]; then
    warn "The database cannot be read — repairing without a database backup"
    return 0
  fi
  backup_before_update && return 0
  has_terminal && ask_yn "Continue the repair without a backup?" N
}

cmd_install() {
  local rc=0
  acquire_update_lock || return 1
  if ! panel_is_installed || [[ ! -f data/setup_complete.flag ]]; then
    run_install "$@"
    rc=$?
    release_update_lock
    return "$rc"
  fi
  case "$(choose_existing_install_action)" in
    update)
      release_update_lock
      cmd_update "$@"
      return
      ;;
    cancel)
      info "Cancelled; nothing was changed."
      release_update_lock
      return 0
      ;;
  esac
  # Same guard as an update: a repair that stops halfway puts the old version back.
  # Called plainly, so `set -e` still ends the repair at the first error.
  update_guard_begin
  run_install "$@"
  rc=$?
  update_guard_end
  return "$rc"
}

# Everything a repair must do before it touches the running panel.
prepare_repair() {
  fetch_channel_code "$INSTALL_CHANNEL" || return 1
  ensure_code_not_older_than_schema || return 1
  backup_before_repair || return 1
  UPDATE_PREV_COMMIT="$(git rev-parse -q --verify HEAD 2>/dev/null || true)"
  UPDATE_PREV_BRANCH="$(git symbolic-ref -q --short HEAD 2>/dev/null || true)"
  UPDATE_PREV_SCHEMA="$(db_schema_revision)"
  UPDATE_STOPPED=1
  stop_service_if_any
}

run_install() {
  # Optional $1 = main|dev (menu passes this; env PGCLOCK_CHANNEL is fallback).
  set_install_channel "${1:-}"
  banner_small "Install (${INSTALL_CHANNEL})"
  require_ubuntu_22_plus || return 1
  ensure_apt_packages || return 1
  ensure_python || return 1

  # Defaults — all bot/admin/PasarGuard config is done in the web wizard (/setup)
  WEB_PORT="${WEB_PORT:-9000}"
  WEB_SECRET="$(gen_secret)"
  BOT_TOKEN=""
  BOT_USERNAME=""
  ADMIN_IDS=""
  PG_BASE_URL=""
  PG_USERNAME=""
  PG_PASSWORD=""
  WEB_ADMIN_USER="admin"
  WEB_ADMIN_PASSWORD=""
  PUBLIC_BASE_URL=""
  CURRENCY="Toman"
  INSTALL_SSL_MODE="none"
  INSTALL_SSL_DOMAIN=""
  INSTALL_SSL_EMAIL=""

  if [[ -f .env && -f data/setup_complete.flag ]]; then
    prepare_repair || return 1
  fi
  sync_code_to_channel "$INSTALL_CHANNEL" || return 1
  # Re-resolve interpreter after possible channel sync (venv may need recreate).
  ensure_python || return 1

  local fresh=0
  if [[ -f .env ]]; then
    warn ".env already exists — keeping it (no overwrite)."
    WEB_PORT="$(env_get WEB_PORT "${WEB_PORT}")"
    ok "Using existing config · port=${WEB_PORT}"
  else
    fresh=1
    step "Panel port & SSL"
    prompt_install_port_and_ssl || return 1
  fi

  step "PostgreSQL"
  ensure_postgresql || return 1

  step "Python packages"
  ensure_venv || return 1
  mkdir -p data

  if [[ "$fresh" -eq 1 ]]; then
    step "Scaffold configuration"
    write_env_file
    persist_channel_env "$INSTALL_CHANNEL"
    rm -f data/web_admin.json data/setup_complete.flag data/setup_in_progress.flag \
      data/setup_gate.token data/setup_gate.json data/setup_entry.url 2>/dev/null || true
    ok ".env scaffold written · PostgreSQL · finish setup in the browser"
  elif [[ -n "${PGCLOCK_DATABASE_URL:-}" && -f .env ]]; then
    # Re-provision may have rotated the role password — keep .env in sync.
    local cur_db
    cur_db="$(env_get DATABASE_URL "")"
    if [[ "$cur_db" != "$PGCLOCK_DATABASE_URL" ]]; then
      DATABASE_URL="$PGCLOCK_DATABASE_URL" python3 - <<'PY'
import os, re
from pathlib import Path
path = Path(".env")
text = path.read_text(encoding="utf-8")
url = os.environ["DATABASE_URL"].replace("\\", "\\\\").replace('"', '\\"')
line = f'DATABASE_URL="{url}"'
if re.search(r"^DATABASE_URL=", text, flags=re.M):
    text = re.sub(r"^DATABASE_URL=.*$", line, text, count=1, flags=re.M)
else:
    text = text.rstrip("\n") + "\n" + line + "\n"
path.write_text(text, encoding="utf-8")
path.chmod(0o600)
print("updated")
PY
      ok "Synced DATABASE_URL into existing .env"
    fi
  fi
  # Keep channel keys in sync even when reusing an existing .env.
  persist_channel_env "$INSTALL_CHANNEL"

  if [[ "$fresh" -eq 1 ]]; then
    prompt_install_proxy
  fi

  ensure_monitor_xray

  # Critical: loopback bind makes every public Setup URL fail (ERR_EMPTY_RESPONSE).
  ensure_public_web_host

  # Cert + PUBLIC_BASE_URL before the panel process starts (TLS from first boot).
  if [[ "$fresh" -eq 1 && "${INSTALL_SSL_MODE:-none}" != "none" ]]; then
    apply_install_ssl || {
      err "SSL setup failed — install aborted (fix DNS/port 80 or choose mode 3)."
      return 1
    }
    # Reload WEB_PORT / PUBLIC_BASE_URL after Python wrote them.
    WEB_PORT="$(env_get WEB_PORT "${WEB_PORT}")"
    PUBLIC_BASE_URL="$(env_get PUBLIC_BASE_URL "${PUBLIC_BASE_URL}")"
  fi

  # Migrate schema BEFORE systemd — otherwise uvicorn never binds while init_db hangs.
  UPDATE_SCHEMA_ATTEMPTED=1
  ensure_db_schema || return 1

  step "systemd service"
  svc_user="$(whoami)"
  if [[ "$svc_user" == "root" ]]; then
    warn "Installing as root is discouraged — prefer a dedicated non-root user for the panel service"
  fi
  install_systemd "$svc_user" || true
  if service_installed; then
    sudo_wrap systemctl enable --now "$SERVICE_NAME" || true
    if service_active; then
      ok "Service is running"
    else
      warn "Service installed but not active — check: journalctl -u ${SERVICE_NAME} -n 50"
    fi
  else
    warn "systemd unit missing — starting panel in background"
    # The background process would inherit the lock and hold it for good.
    release_update_lock
    nohup "${SCRIPT_DIR}/.venv/bin/python" "${SCRIPT_DIR}/run.py" \
      >/tmp/pgclock-panel.log 2>&1 &
    ok "Panel started (pid $!) · log: /tmp/pgclock-panel.log"
  fi

  # From here on the new version runs; a failed health check is reported, not rolled back.
  UPDATE_STOPPED=0

  step "Panel health"
  local health_ok=0
  local health_url="" health_scheme="http"
  local hi
  # Wait until something accepts on WEB_PORT (lifespan/DB can take a while).
  if ! wait_port_listen "${WEB_PORT}" 75; then
    warn "Nothing listening on :${WEB_PORT} yet — restarting service once"
    if service_installed; then
      sudo_wrap systemctl restart "$SERVICE_NAME" || true
      wait_port_listen "${WEB_PORT}" 45 || true
    fi
  fi
  for hi in $(seq 1 45); do
    if probe_panel_health; then
      break
    fi
    sleep 1
  done
  # One more restart if SSL expected but still dead (common after cert copy).
  if [[ "$health_ok" -ne 1 ]] && ssl_is_enabled_on_disk && service_installed; then
    warn "HTTPS health still failing — restarting ${SERVICE_NAME} and retrying"
    sudo_wrap systemctl restart "$SERVICE_NAME" || true
    wait_port_listen "${WEB_PORT}" 45 || true
    for hi in $(seq 1 30); do
      if probe_panel_health; then
        break
      fi
      sleep 1
    done
  fi
  if [[ "$health_ok" -eq 1 ]]; then
    ok "Panel health OK on ${health_scheme}://127.0.0.1:${WEB_PORT}"
  else
    err "Panel did not answer /health on ${health_url:-127.0.0.1:${WEB_PORT}}"
    warn "Check logs: journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
    warn "DB URL / Postgres: grep DATABASE_URL .env && systemctl status postgresql --no-pager"
    if command -v journalctl >/dev/null 2>&1; then
      info "Last service log lines:"
      sudo_wrap journalctl -u "$SERVICE_NAME" -n 25 --no-pager 2>/dev/null \
        | sed 's/^/    /' || true
    fi
    # Still continue — Setup URL must always be printed below.
  fi

  step "Firewall"
  if command -v ufw >/dev/null 2>&1; then
    sudo_wrap ufw allow "${WEB_PORT}/tcp" >/dev/null 2>&1 || true
    ok "UFW: allowed ${WEB_PORT}/tcp (if UFW is active)"
    if [[ "${INSTALL_SSL_MODE:-}" == "domain" ]] || ssl_is_enabled_on_disk; then
      # Keep 80 open for future LE renewals when domain cert is in use.
      if [[ -f data/certs/meta.json ]] && grep -q 'letsencrypt' data/certs/meta.json 2>/dev/null; then
        sudo_wrap ufw allow 80/tcp >/dev/null 2>&1 || true
        ok "UFW: allowed 80/tcp (ACME renewals)"
      fi
    fi
  else
    info "UFW not installed — open port ${WEB_PORT} manually if needed"
  fi
  info "Cloud firewall (Hetzner/AWS/…): also allow inbound TCP ${WEB_PORT} in the provider panel"

  local ip setup_url panel_url health_hint
  _DETECTED_SERVER_IP=""  # refresh once for this SUCCESS block
  ip="$(detect_server_ip)"
  panel_url="$(panel_public_base_url)/"
  if [[ "$health_scheme" == "https" ]] || ssl_is_enabled_on_disk; then
    health_hint="curl -skS https://127.0.0.1:${WEB_PORT}/health"
  else
    health_hint="curl -sS http://127.0.0.1:${WEB_PORT}/health"
  fi
  setup_url=""
  if [[ "$fresh" -eq 1 ]] || [[ ! -f data/setup_complete.flag ]]; then
    setup_url="$(setup_wizard_url "$panel_url" || true)"
    if [[ -z "$setup_url" || "$setup_url" != *"?gate="* ]]; then
      sleep 2
      setup_url="$(setup_wizard_url "$panel_url" || true)"
    fi
    # File fallback if python printed nothing but wrote the hint file.
    if [[ -z "$setup_url" || "$setup_url" != *"?gate="* ]]; then
      if [[ -f data/setup_entry.url ]]; then
        setup_url="$(tr -d '\r\n' < data/setup_entry.url)"
      fi
    fi
  fi

  # ALWAYS print Setup URL when setup is incomplete — even if /health failed.
  if [[ "$fresh" -eq 1 ]] || [[ ! -f data/setup_complete.flag ]]; then
    if [[ -n "$setup_url" && "$setup_url" == *"?gate="* ]]; then
      if [[ "$health_ok" -eq 1 ]]; then
        print_success "Install complete" \
          "${B}Setup URL (one-time, 15 min):${N}" \
          "${B}${setup_url}${N}" \
          "" \
          "Open that exact URL (must include ?gate=…)." \
          "Bare ${panel_url} from the internet is blocked until setup finishes." \
          "Use the full host:port (e.g. https://domain:8443/…), not port 443." \
          "Cloud firewall (Hetzner/AWS/…): allow inbound TCP ${WEB_PORT}." \
          "On-server test: ${health_hint}" \
          "Hint file: ${SCRIPT_DIR}/data/setup_entry.url"
      else
        print_success "Install finished — panel not healthy yet" \
          "${B}Setup URL (one-time, 15 min) — open after service is up:${N}" \
          "${B}${setup_url}${N}" \
          "" \
          "Service did not answer /health yet. Fix, then open the Setup URL above." \
          "journalctl -u ${SERVICE_NAME} -n 80 --no-pager" \
          "Then: bash pgclock.sh status" \
          "On-server test: ${health_hint}" \
          "Hint file: ${SCRIPT_DIR}/data/setup_entry.url"
      fi
    elif [[ "$health_ok" -ne 1 ]]; then
      print_success "Install finished — panel not healthy yet" \
        "Service did not answer /health. Check logs first:" \
        "journalctl -u ${SERVICE_NAME} -n 80 --no-pager" \
        "Then: bash pgclock.sh status" \
        "Or:   cat ${SCRIPT_DIR}/data/setup_entry.url"
    else
      print_success "Install complete" \
        "Setup URL was not generated automatically." \
        "Run:  bash pgclock.sh status" \
        "Or:   cat ${SCRIPT_DIR}/data/setup_entry.url" \
        "Panel base: ${panel_url}" \
        "Cloud firewall: allow inbound TCP ${WEB_PORT}."
    fi
  else
    print_success "Install/refresh complete" \
      "Panel:      ${panel_url}" \
      "Manage:     bash pgclock.sh" \
      "Logs:       journalctl -u ${SERVICE_NAME} -f"
  fi
  return 0
}

# Alembic revision of the live database, empty when it cannot be read.
db_schema_revision() {
  [[ -x "$PY" ]] || return 0
  (
    cd "$SCRIPT_DIR" && \
    PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" "$PY" - 2>/dev/null <<'PY'
from app.config import get_settings
from app.db.alembic_runner import current_revision

print(current_revision(get_settings().database_url) or "")
PY
  ) | tail -n1 || true
}

# A pre-update backup lets an operator undo a migration with `pgclock restore`.
backup_before_update() {
  if [[ "${PGCLOCK_SKIP_BACKUP:-0}" == "1" ]]; then
    warn "PGCLOCK_SKIP_BACKUP=1 — updating without a backup"
    return 0
  fi
  if [[ ! -x "$PY" ]]; then
    warn "No .venv yet — skipped the pre-update backup"
    return 0
  fi
  step "Backup before update"
  if ! "$PY" -m app.cli --root "$SCRIPT_DIR" backup --note pre-update; then
    err "Backup failed — update stopped; the running panel was not touched."
    warn "Check: bash pgclock.sh doctor"
    warn "Or update without a backup: PGCLOCK_SKIP_BACKUP=1 bash pgclock.sh update"
    return 1
  fi
  ok "Backup saved in data/backups/"
}

# Interpreter, packages and .env for the synced code; no schema change yet.
update_prepare_runtime() {
  ensure_python || return 1
  ensure_venv || return 1
  mkdir -p data
  "$PY" - <<'PY' || true
from app.services.web_auth import AUTH_FILE, load_web_admin
creds = load_web_admin()
print(f"web_admin={creds.get('username')} file={AUTH_FILE.exists()}")
PY

  if [[ ! -f .env ]]; then
    local latest_bak
    latest_bak="$(ls -1t .env.bak.* 2>/dev/null | head -n1 || true)"
    if [[ -n "$latest_bak" ]]; then
      cp -a "$latest_bak" .env
      warn "Restored .env from backup"
    else
      err ".env missing after update."
      return 1
    fi
  fi
  ensure_public_web_host
}

restore_previous_code() {
  local commit="$1" branch="$2"
  warn "Restoring the previous code (${commit:0:12})…"
  if [[ -n "$branch" ]]; then
    git checkout -f -q -B "$branch" "$commit" || return 1
  else
    git checkout -f -q --detach "$commit" || return 1
  fi
  git reset --hard -q "$commit" || return 1
  git_clean_keep_runtime
  if ! ensure_venv; then
    warn "Could not reinstall the previous Python packages — starting anyway"
  fi
}

# After a failed update: put the previous version back and start it, unless the
# schema already moved on (old code cannot run against a newer schema).
# $1 = 1 when migrations were attempted.
update_recover() {
  local schema_attempted="${1:-0}"
  # Recovery must finish even if the terminal drops while it runs.
  trap '' HUP INT TERM
  UPDATE_STOPPED=0
  if [[ "$schema_attempted" -eq 1 ]]; then
    local schema_now
    schema_now="$(db_schema_revision)"
    if [[ -z "$UPDATE_PREV_SCHEMA" || "$schema_now" != "$UPDATE_PREV_SCHEMA" ]]; then
      err "Database schema is no longer the pre-update one (${UPDATE_PREV_SCHEMA:-unknown} → ${schema_now:-unknown}); previous code was not restored."
      warn "Logs:    journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
      warn "Backups: pgclock backup --list   ·   Undo: pgclock restore <backup_id>"
      return 1
    fi
  fi
  if [[ -n "$UPDATE_PREV_COMMIT" ]] \
      && [[ "$(git rev-parse -q --verify HEAD 2>/dev/null || true)" != "$UPDATE_PREV_COMMIT" ]]; then
    if ! restore_previous_code "$UPDATE_PREV_COMMIT" "$UPDATE_PREV_BRANCH"; then
      err "Could not restore the previous code."
      warn "Backups: pgclock backup --list   ·   Logs: journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
      return 1
    fi
  fi
  if restart_service_if_any; then
    ok "Update failed — the previous version is running again"
    return 0
  fi
  err "Update failed and the previous version did not start either."
  warn "Logs: journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
  return 1
}

update_lock_path() { echo "${SCRIPT_DIR}/data/.update.lock"; }
update_marker_path() { echo "${SCRIPT_DIR}/data/.update-in-progress"; }

# One update at a time: two overlapping runs would stop, sync and migrate over each other.
acquire_update_lock() {
  mkdir -p "${SCRIPT_DIR}/data"
  if ! command -v flock >/dev/null 2>&1; then
    warn "flock not found — cannot guard against two updates at once"
    return 0
  fi
  exec {UPDATE_LOCK_FD}>"$(update_lock_path)"
  if ! flock -n "$UPDATE_LOCK_FD"; then
    err "Another update is already running."
    exec {UPDATE_LOCK_FD}>&-
    UPDATE_LOCK_FD=""
    return 1
  fi
}

release_update_lock() {
  if [[ -n "$UPDATE_LOCK_FD" ]]; then
    exec {UPDATE_LOCK_FD}>&-
    UPDATE_LOCK_FD=""
  fi
}

# none | running | interrupted. The marker survives only when the process was
# killed without running its exit trap (SIGKILL, power loss).
update_progress_state() {
  local marker lock
  marker="$(update_marker_path)"
  lock="$(update_lock_path)"
  [[ -f "$marker" ]] || { echo none; return 0; }
  if command -v flock >/dev/null 2>&1 && [[ -e "$lock" ]] && flock -n "$lock" true 2>/dev/null; then
    echo interrupted
  else
    echo running
  fi
}

# Runs on every exit of an update, including errexit and signals. If the service
# was stopped and the update never reached a healthy restart, put the old version back.
update_exit_cleanup() {
  trap '' HUP INT TERM
  if [[ "$UPDATE_SIGNALLED" == "HUP" ]]; then
    # The terminal is gone; keep the outcome readable afterwards.
    exec >>"${SCRIPT_DIR}/data/update-recover.log" 2>&1
  fi
  if [[ "$UPDATE_STOPPED" -eq 1 ]]; then
    warn "Update did not finish — restoring the previous version"
    update_recover "$UPDATE_SCHEMA_ATTEMPTED" || true
  fi
  rm -f "$(update_marker_path)"
  release_update_lock
}

update_guard_begin() {
  UPDATE_STOPPED=0
  UPDATE_SCHEMA_ATTEMPTED=0
  UPDATE_SIGNALLED=""
  date -u +%Y-%m-%dT%H:%M:%SZ > "$(update_marker_path)"
  trap 'UPDATE_SIGNALLED=HUP; exit 129' HUP
  trap 'UPDATE_SIGNALLED=INT; exit 130' INT
  trap 'UPDATE_SIGNALLED=TERM; exit 143' TERM
  trap update_exit_cleanup EXIT
}

update_guard_end() {
  trap - EXIT HUP INT TERM
  update_exit_cleanup
}

# True when .env's DATABASE_URL is PostgreSQL (the same prefixes the panel accepts).
require_postgres_database_url() {
  local db_url
  db_url="$(env_get DATABASE_URL "")"
  case "$db_url" in
    postgresql://*|postgresql+asyncpg://*|postgres://*)
      return 0
      ;;
  esac
  err "Your database is not supported (دیتابیس شما پشتیبانی نمی‌شود): PGClockBot runs on PostgreSQL only."
  warn "DATABASE_URL in .env must start with postgresql+asyncpg:// — the update was not started and nothing changed."
  warn "To create a PostgreSQL database, run Install from this menu, then update again."
  return 1
}

cmd_update() {
  acquire_update_lock || return 1
  if [[ "$(update_progress_state)" == "interrupted" ]]; then
    warn "The previous update did not finish — continuing with a fresh update"
  fi
  update_guard_begin
  local rc=0
  run_update "$@"
  rc=$?
  update_guard_end
  return "$rc"
}

run_update() {
  # Optional $1 = main|dev (menu passes this; env PGCLOCK_CHANNEL is fallback).
  set_install_channel "${1:-}"
  banner_small "Update (${INSTALL_CHANNEL})"
  if [[ ! -f .env ]]; then
    err ".env not found. Run Install first."
    return 1
  fi
  # The new code runs on PostgreSQL only: refuse before backup, stop or download.
  require_postgres_database_url || return 1
  ok "Keeping existing .env"
  copy_env_aside
  ok ".env backup created"

  # Download while the old version still serves, so a network problem costs no downtime.
  fetch_channel_code "$INSTALL_CHANNEL" || return 1
  ensure_code_not_older_than_schema || return 1

  # Backup tools + systemd PATH (pg_dump must be visible to the backup and the service).
  ensure_pg_client_tools || true
  # While the old version still runs: a failed backup leaves the panel untouched.
  backup_before_update || return 1

  UPDATE_PREV_COMMIT="$(git rev-parse -q --verify HEAD 2>/dev/null || true)"
  UPDATE_PREV_BRANCH="$(git symbolic-ref -q --short HEAD 2>/dev/null || true)"
  UPDATE_PREV_SCHEMA="$(db_schema_revision)"

  # Stop first: syncing under a live process leaves Python stuck on SIGTERM and
  # makes "Restarting…" hang until TimeoutStopSec.
  UPDATE_STOPPED=1
  stop_service_if_any

  if ! sync_code_to_channel "$INSTALL_CHANNEL" || ! update_prepare_runtime; then
    err "Update could not install the new code."
    update_recover 0
    return 1
  fi

  # Migrate while the service is still stopped so the new process does not race init_db.
  UPDATE_SCHEMA_ATTEMPTED=1
  if ! ensure_db_schema; then
    err "Schema migration failed — not starting the new version."
    update_recover 1
    return 1
  fi
  persist_channel_env "$INSTALL_CHANNEL"

  # Rewrite unit (PATH / TimeoutStopSec) without starting yet — one clean start below.
  if service_installed; then
    local svc_user
    svc_user="$(systemctl show -p User --value "$SERVICE_NAME" 2>/dev/null || whoami)"
    [[ -z "$svc_user" || "$svc_user" == "-" ]] && svc_user="$(whoami)"
    install_systemd "$svc_user" 0 || true
    install_restart_helper "$svc_user" || true
  fi

  if ! restart_service_if_any; then
    err "The new version did not come up."
    update_recover 1
    return 1
  fi
  UPDATE_STOPPED=0

  # Xray is optional for the panel — run after the port is open so Update is not blocked.
  ensure_monitor_xray || true

  print_success "Update complete" \
    "Config:     .env kept" \
    "Backup:     data/backups/ (pre-update)" \
    "Schema:     migrated before restart" \
    "Logs:       journalctl -u ${SERVICE_NAME} -f"
  return 0
}

cmd_edit_env() {
  banner_small "Edit .env"
  if [[ ! -f .env ]]; then
    if [[ -f .env.example ]]; then
      cp .env.example .env
      warn "Created .env from .env.example — fill in values."
    else
      err ".env not found. Run Install first."
      return 1
    fi
  fi
  copy_env_aside
  ok "Backup created"
  local editor="${EDITOR:-nano}"
  if ! command -v "$editor" >/dev/null 2>&1; then
    editor="nano"
  fi
  if ! command -v "$editor" >/dev/null 2>&1; then
    editor="vi"
  fi
  info "Opening with ${editor}..."
  "$editor" .env
  echo ""
  if ask_yn "Restart service to apply changes?" "Y"; then
    restart_service_if_any
  fi
  print_success "Configuration saved" \
    "Edited:     .env"
  return 0
}

cmd_web_panel() {
  while true; do
    banner_small "Web panel"
    local port user
    port="$(env_get WEB_PORT 9000)"
    user="$(web_username)"
    echo -e "  Login URL : ${B}$(panel_public_base_url)/login${N}"
    echo -e "  Health    : ${B}http://127.0.0.1:${port}/health${N}"
    echo -e "  Username  : ${B}${user}${N}"
    echo ""
    echo -e "  ${B}1)${N} Reset web password"
    echo -e "  ${B}2)${N} Check /health"
    echo -e "  ${B}3)${N} Allow firewall port ${port}/tcp"
    echo -e "  ${B}4)${N} SSL certificate"
    echo -e "  ${B}5)${N} Turn off two-step login (lost phone)"
    echo -e "  ${B}0)${N} Back"
    echo ""
    local choice=""
    prompt_read choice "  ${B}Select${N}: "
    case "${choice}" in
      1)
        if [[ ! -f .venv/bin/python ]]; then
          err "venv missing. Run Install first."
        else
          "$PY" scripts/set_web_password.py
          restart_service_if_any
          print_success "Web password updated"
        fi
        pause
        ;;
      2)
        if command -v curl >/dev/null 2>&1; then
          echo ""
          curl -sS "http://127.0.0.1:${port}/health" || err "Health check failed (is the bot running?)"
          echo ""
          echo ""
          ok "Health check finished"
        else
          err "curl not installed."
        fi
        pause
        ;;
      3)
        if command -v ufw >/dev/null 2>&1; then
          sudo_wrap ufw allow "${port}/tcp" >/dev/null 2>&1 || true
          ok "UFW allowed ${port}/tcp"
        else
          echo -e "  Run manually: ${C}sudo ufw allow ${port}/tcp && sudo ufw reload${N}"
        fi
        pause
        ;;
      4) cmd_ssl ;;
      5)
        local login=""
        prompt_read login "  Web username (empty = the owner): "
        run_cli two-factor-off ${login:+"$login"} || true
        pause
        ;;
      0) return 0 ;;
      "") ;;
      *) err "Invalid option." ; pause ;;
    esac
  done
}

cmd_service() {
  while true; do
    banner_small "Service"
    if service_installed; then
      local state
      state="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || echo unknown)"
      echo -e "  Unit  : ${B}${SERVICE_NAME}${N}"
      echo -e "  State : ${B}${state}${N}"
    else
      echo -e "  ${D}systemd unit not installed${N}"
    fi
    echo ""
    echo -e "  ${B}1)${N} Status"
    echo -e "  ${B}2)${N} Start / Enable"
    echo -e "  ${B}3)${N} Restart"
    echo -e "  ${B}4)${N} Stop"
    echo -e "  ${B}5)${N} Logs (follow, Ctrl+C to stop)"
    echo -e "  ${B}6)${N} Install systemd unit"
    echo -e "  ${B}0)${N} Back"
    echo ""
    local choice=""
    prompt_read choice "  ${B}Select${N}: "
    case "${choice}" in
      1)
        if service_installed; then
          systemctl status "$SERVICE_NAME" --no-pager || true
          ok "Status shown"
        else
          warn "Service not installed."
        fi
        pause
        ;;
      2)
        if ! service_installed; then
          install_systemd "$(whoami)"
        else
          sudo_wrap systemctl enable --now "$SERVICE_NAME"
          ok "Started"
        fi
        print_success "Service start requested"
        pause
        ;;
      3)
        restart_service_if_any
        print_success "Service restart requested"
        pause
        ;;
      4)
        if service_installed; then
          sudo_wrap systemctl stop "$SERVICE_NAME"
          ok "Stopped"
        else
          warn "Service not installed."
        fi
        pause
        ;;
      5)
        if service_installed; then
          journalctl -u "$SERVICE_NAME" -f
        else
          warn "Service not installed."
          pause
        fi
        ;;
      6)
        if [[ ! -d .venv ]]; then
          err "Run Install first."
        else
          install_systemd "$(ask "System user" "$(whoami)")"
          print_success "systemd unit installed"
        fi
        pause
        ;;
      0) return 0 ;;
      "") ;;
      *) err "Invalid option." ; pause ;;
    esac
  done
}

# Move the backups and .env next to the project folder; prints where they are.
# .env holds the password of the database, which an uninstall leaves in place.
keep_backups_outside() {
  local kept item
  kept="${SCRIPT_DIR}-kept-$(date +%Y%m%d%H%M%S)"
  mkdir -m 700 "$kept" || return 1
  for item in data/backups .env; do
    [[ -e "$item" ]] || continue
    mv "$item" "$kept/" || return 1
  done
  printf '%s\n' "$kept"
}

cmd_uninstall() {
  banner_small "Uninstall"
  warn "This removes the panel from this server: ${SCRIPT_DIR}"
  warn "  systemd service, running processes, .venv, data and .env"
  warn "PostgreSQL and the 'pgclock' database are NOT dropped (remove them manually for a full wipe)."
  local keep=1 kept="" word=""
  if ! ask_yn "Keep the backups and .env in a folder next to it?" "Y"; then
    keep=0
    warn "The backups in data/backups will be deleted too. There is no way back."
  fi
  prompt_read word "  ${B}Type uninstall to continue${N}: "
  if [[ "${word,,}" != "uninstall" ]]; then
    info "Cancelled; nothing was changed."
    return 0
  fi
  if [[ "$SCRIPT_DIR" == "/" || "$SCRIPT_DIR" == "$HOME" || ! -f "$SCRIPT_DIR/pgclock.sh" ]]; then
    err "${SCRIPT_DIR} is not a project folder that can be deleted."
    return 1
  fi

  # Stop & remove systemd
  if service_installed || [[ -f "$SERVICE_PATH" ]]; then
    info "Stopping systemd service..."
    sudo_wrap systemctl disable --now "$SERVICE_NAME" 2>/dev/null || true
    sudo_wrap rm -f "$SERVICE_PATH"
    sudo_wrap systemctl daemon-reload 2>/dev/null || true
    ok "systemd unit removed"
  else
    info "No systemd unit found."
  fi

  if [[ "$keep" -eq 1 ]]; then
    if ! kept="$(keep_backups_outside)"; then
      err "The backups could not be moved out — the project folder was not deleted."
      return 1
    fi
    ok "Backups and .env kept in ${kept}"
  fi

  # Remove global CLI marker/binary when it points at this install
  if [[ -f /usr/local/lib/pgclockbot/install_root ]]; then
    local marked
    marked="$(tr -d '\r' </usr/local/lib/pgclockbot/install_root | head -n1 || true)"
    if [[ "$marked" == "$SCRIPT_DIR" ]]; then
      info "Removing global pgclock CLI…"
      sudo_wrap rm -f /usr/local/bin/pgclock /usr/local/lib/pgclockbot/install_root \
        /usr/local/lib/pgclockbot/pgclock-wrapper /usr/local/lib/pgclockbot/ctl || true
      sudo_wrap rm -f /etc/sudoers.d/pgclockbot || true
      ok "Global CLI removed"
    fi
  fi

  # Kill leftover bot processes from this install
  info "Stopping leftover processes..."
  pkill -f "${SCRIPT_DIR}/.venv/bin/python .*run.py" 2>/dev/null || true
  pkill -f "python .*${SCRIPT_DIR}/run.py" 2>/dev/null || true

  local root="$SCRIPT_DIR"
  info "Deleting project folder: ${root}"
  cd / || cd "$HOME" || true
  rm -rf "$root"

  printf '\n' > /dev/tty
  printf '%s==========================================%s\n' "$G" "$N" > /dev/tty
  printf '%s  SUCCESS · Full uninstall complete%s\n' "$G" "$N" > /dev/tty
  printf '%s==========================================%s\n' "$G" "$N" > /dev/tty
  printf '  Removed: %s\n' "$root" > /dev/tty
  if [[ -n "$kept" ]]; then
    printf '  Kept:    %s\n' "$kept" > /dev/tty
  fi
  printf '  Reinstall:\n' > /dev/tty
  printf '    bash <(curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/main/get.sh)\n' > /dev/tty
  printf '%s==========================================%s\n\n' "$G" "$N" > /dev/tty
  exit 0
}

cmd_status() {
  banner_small "Status"
  if [[ -f .env ]]; then
    ok ".env present"
    if [[ "$(update_progress_state)" == "interrupted" ]]; then
      warn "The last update did not finish (the process was killed). Run: bash pgclock.sh update"
    fi
    local db_url db_kind web_host
    db_url="$(env_get DATABASE_URL "")"
    case "$db_url" in
      postgresql://*|postgresql+asyncpg://*|postgres://*) db_kind="PostgreSQL" ;;
      "") db_kind="missing DATABASE_URL" ;;
      *) db_kind="unknown" ;;
    esac
    echo -e "  Database: ${B}${db_kind}${N}"
    web_host="$(env_get WEB_HOST "0.0.0.0")"
    echo -e "  WEB_HOST: ${B}${web_host}${N}"
    case "$web_host" in
      127.0.0.1|localhost|::1)
        warn "WEB_HOST is loopback — public URLs will fail. Fix: set WEB_HOST=0.0.0.0 and restart."
        ;;
    esac
  else
    warn ".env missing"
  fi
  if [[ -d .venv ]]; then
    ok "venv present"
  else
    warn "venv missing"
  fi
  local port panel_base
  port="$(env_get WEB_PORT 9000)"
  echo -e "  WEB_PORT: ${B}${port}${N}"
  panel_base="$(panel_public_base_url)"
  echo -e "  Panel URL: ${B}${panel_base}/${N}"
  if ssl_is_enabled_on_disk; then
    local ssl_mode ssl_host
    ssl_mode="$(python3 -c 'import json;from pathlib import Path;m=json.loads(Path("data/certs/meta.json").read_text());print(m.get("mode") or ("self_signed_ip" if m.get("self_signed") else "letsencrypt"))' 2>/dev/null || echo on)"
    ssl_host="$(python3 -c 'import json;from pathlib import Path;m=json.loads(Path("data/certs/meta.json").read_text());print(m.get("domain") or m.get("host") or "")' 2>/dev/null || true)"
    ok "HTTPS enabled · mode=${ssl_mode}${ssl_host:+ · host=${ssl_host}}"
  else
    echo -e "  HTTPS: ${D}off${N}"
  fi
  if service_installed; then
    echo -e "  Service: ${B}$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || echo unknown)${N}"
  else
    echo -e "  Service: ${D}not installed${N}"
  fi

  # Show what the kernel actually has listening (env can lie if service not restarted).
  local listen_lines=""
  if command -v ss >/dev/null 2>&1; then
    listen_lines="$(ss -ltnp 2>/dev/null | grep -E ":${port}\\b" || true)"
  fi
  if [[ -z "$listen_lines" ]]; then
    listen_lines="$(python3 - <<PY 2>/dev/null || true
port=${port}
try:
    with open("/proc/net/tcp") as f:
        next(f)
        for line in f:
            parts = line.split()
            lip, lport = parts[1].split(":")
            if int(lport, 16) != port:
                continue
            ipn = int(lip, 16)
            a, b, c, d = ipn & 255, (ipn >> 8) & 255, (ipn >> 16) & 255, (ipn >> 24) & 255
            print(f"{a}.{b}.{c}.{d}:{port}")
except Exception:
    pass
PY
)"
  fi
  if [[ -n "$listen_lines" ]]; then
    echo -e "  Listen:  ${B}$(echo "$listen_lines" | tr '\n' ' ' | head -c 200)${N}"
    if echo "$listen_lines" | grep -qE '127\.0\.0\.1|:1:|::1'       && ! echo "$listen_lines" | grep -qE '0\.0\.0\.0|\*:|\[::\]'; then
      warn "Process is listening on loopback only — restart after WEB_HOST=0.0.0.0"
    fi
  else
    warn "Nothing listening on :${port} — start/restart the service"
  fi

  if command -v curl >/dev/null 2>&1; then
    local health
    if ssl_is_enabled_on_disk; then
      health="$(curl -skS --max-time 3 "https://127.0.0.1:${port}/health" 2>/dev/null || true)"
    else
      health="$(curl -sS --max-time 3 "http://127.0.0.1:${port}/health" 2>/dev/null || true)"
    fi
    if [[ -n "$health" ]]; then
      ok "Local health: ${health}"
    else
      warn "Local health: unreachable on 127.0.0.1:${port}"
      warn "Logs: journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
    fi
  fi
  if [[ ! -f data/setup_complete.flag ]]; then
    local setup_url
    setup_url="$(setup_wizard_url "$(panel_public_base_url)/")"
    if [[ -n "$setup_url" ]]; then
      echo -e "  Setup URL:  ${B}${setup_url}${N}"
      echo -e "  (valid 15 min — disabled after setup or login)"
    fi
  fi
  info "If browser fails but local health is OK: open Cloud Firewall TCP ${port} (Hetzner/AWS)"
  print_success "Status check"
  return 0
}

cmd_doctor() {
  # Prefer global CLI when present; fall back to venv module.
  if command -v pgclock >/dev/null 2>&1; then
    pgclock doctor "$@" || true
    return 0
  fi
  local py="$PY"
  if [[ ! -x "$py" ]]; then
    py="${SCRIPT_DIR}/.venv/bin/python"
  fi
  if [[ ! -x "$py" ]]; then
    py="${SYSTEM_PY:-python3}"
  fi
  (cd "$SCRIPT_DIR" && PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" "$py" -m app.cli doctor "$@") || true
}

cmd_help() {
  cat <<EOF

  MrClockBot manager (PGClockBot)

  Usage:
    bash pgclock.sh                 Interactive menu
    bash pgclock.sh install main    Install stable (main)
    bash pgclock.sh install dev     Install development (dev)
    bash pgclock.sh update main     Update from origin/main
    bash pgclock.sh update dev      Update from origin/dev
    bash pgclock.sh env             Edit .env
    bash pgclock.sh web             Web panel tools
    bash pgclock.sh service         systemd controls
    bash pgclock.sh status          Quick status
    bash pgclock.sh doctor          Read-only diagnostics (OK/WARN/FAIL)
    bash pgclock.sh xray            Install/repair connection-test Xray
    bash pgclock.sh ssl             SSL certificate: status, issue, renew, IP, off
    bash pgclock.sh proxy           Outbound proxy for Telegram, the panel and payments
    bash pgclock.sh restore         Restore a backup .zip from data/backups/
    bash pgclock.sh uninstall       Remove service / data
    bash pgclock.sh help            This help

  Channel shortcuts:
    bash pgclock.sh install-dev
    bash pgclock.sh update-dev
    PGCLOCK_BRANCH=dev bash get.sh

  Global CLI (after install):
    pgclock status|start|stop|restart|logs|health
    pgclock backup|restore|restore-check|migrate|doctor [--json]
    pgclock ssl status|check|issue|renew|ip|disable
    sudo bash scripts/install_global_cli.sh

  One-liner (clone OR update existing folder, then menu):
    bash <(curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/main/get.sh)
    PGCLOCK_BRANCH=dev bash <(curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/dev/get.sh)

  Inside the project:
    bash get.sh
    bash pgclock.sh

EOF
}

# ── UI ──────────────────────────────────────────────────
# ── SSL and restore from the server terminal ───────────
# Both run the Python CLI (app/cli) as the service user, so every file they write
# (certificates, .env, restored data) stays readable by the panel.
service_user() {
  local user=""
  if service_installed; then
    user="$(systemctl show -p User --value "$SERVICE_NAME" 2>/dev/null || true)"
  fi
  [[ -z "$user" || "$user" == "-" ]] && user="$(whoami)"
  printf '%s\n' "$user"
}

run_cli() {
  if [[ ! -x "$PY" ]]; then
    err "venv missing. Run Install first."
    return 1
  fi
  local user
  user="$(service_user)"
  if [[ "$user" == "$(whoami)" ]]; then
    "$PY" -m app.cli --root "$SCRIPT_DIR" "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo -u "$user" -H "$PY" -m app.cli --root "$SCRIPT_DIR" "$@"
  else
    runuser -u "$user" -- "$PY" -m app.cli --root "$SCRIPT_DIR" "$@"
  fi
}

normalize_domain_input() {
  local value="${1,,}"
  value="${value#http://}"
  value="${value#https://}"
  value="${value%%/*}"
  value="${value%%:*}"
  printf '%s\n' "$value"
}

open_acme_port() {
  # Let's Encrypt reaches this server on port 80 for the HTTP check.
  if command -v ufw >/dev/null 2>&1 && sudo_wrap ufw status 2>/dev/null | grep -q "Status: active"; then
    sudo_wrap ufw allow 80/tcp >/dev/null 2>&1 && ok "Firewall: port 80/tcp allowed"
  fi
}

ensure_certbot() {
  command -v certbot >/dev/null 2>&1 && return 0
  info "Installing certbot…"
  sudo_wrap apt-get install -y certbot >/dev/null 2>&1 || sudo_wrap apt-get install -y certbot || true
  command -v certbot >/dev/null 2>&1
}

show_panel_address() {
  local base
  base="$(panel_public_base_url)"
  echo ""
  echo -e "  Panel     : ${B}${base}/login${N}"
}

ssl_apply_and_restart() {
  # $@ = arguments of `pgclock ssl …`; restart only when the certificate step worked.
  if run_cli ssl "$@"; then
    restart_service_if_any || true
    show_panel_address
    return 0
  fi
  err "Nothing was changed on the running panel."
  return 1
}

ssl_issue_domain() {
  local domain email
  domain="$(normalize_domain_input "$(ask "Panel domain (e.g. panel.example.com)")")"
  run_cli ssl check "$domain" || {
    warn "Fix the items marked x above, then try again."
    return 1
  }
  email="$(ask "Let's Encrypt email")"
  open_acme_port
  ensure_certbot || {
    err "certbot could not be installed. Run: sudo apt-get install -y certbot"
    return 1
  }
  ssl_apply_and_restart issue "$domain" --email "$email"
}

cmd_ssl() {
  while true; do
    banner_small "SSL certificate"
    run_cli ssl status || true
    echo ""
    echo -e "  ${B}1)${N} Issue for a domain   Let's Encrypt, HTTPS on"
    echo -e "  ${B}2)${N} Renew now"
    echo -e "  ${B}3)${N} Temporary for the IP Self-signed (browser warning)"
    echo -e "  ${B}4)${N} Check a domain       DNS and port 80, changes nothing"
    echo -e "  ${B}5)${N} Turn HTTPS off"
    echo -e "  ${B}0)${N} Back"
    echo ""
    local choice=""
    prompt_read choice "  ${B}Select${N}: "
    case "${choice}" in
      1) ssl_issue_domain || true ; pause ;;
      2) open_acme_port ; ssl_apply_and_restart renew || true ; pause ;;
      3) ssl_apply_and_restart ip --ip "$(detect_server_ip)" || true ; pause ;;
      4) run_cli ssl check "$(normalize_domain_input "$(ask "Domain")")" || true ; pause ;;
      5)
        if ask_yn "Turn HTTPS off? The panel moves to http://IP:port" N; then
          ssl_apply_and_restart disable || true
        fi
        pause
        ;;
      0) return 0 ;;
      "") ;;
      *) err "Invalid option." ; pause ;;
    esac
  done
}

proxy_set_route() {
  # $1 = telegram|panel|payment. The address goes through stdin so a password never lands in argv.
  local route="$1" address
  address="$(ask_secret "Proxy for ${route} (socks5://host:port or http://host:port, input hidden)")"
  if printf '%s\n' "$address" | run_cli proxy set "$route"; then
    restart_service_if_any || true
  fi
}

proxy_clear_route() {
  if run_cli proxy clear "$1"; then
    restart_service_if_any || true
  fi
}

install_proxy_route() {
  # Ask until the address is accepted or skipped; $1 = route, $2 = question.
  local route="$1" question="$2" address
  ask_yn "$question" N || return 0
  while true; do
    address="$(ask_secret "Proxy for ${route} (socks5://host:port or http://host:port, input hidden)")"
    printf '%s\n' "$address" | run_cli proxy set "$route" && return 0
    ask_yn "Try another address?" Y || return 0
  done
}

prompt_install_proxy() {
  # Servers in Iran cannot reach Telegram; servers abroad may be refused by Iranian gateways.
  step "Outbound proxy (optional)"
  install_proxy_route telegram "Does this server need a proxy to reach Telegram?"
  install_proxy_route panel "Does it need a proxy to reach the PasarGuard panel?"
  install_proxy_route payment "Does it need a proxy to reach payment gateways (e.g. a server outside Iran)?"
}

cmd_proxy() {
  while true; do
    banner_small "Outbound proxy"
    run_cli proxy status || true
    echo ""
    echo -e "  ${B}1)${N} Telegram proxy       Set the address"
    echo -e "  ${B}2)${N} Panel proxy          Set the address"
    echo -e "  ${B}3)${N} Payment proxy        Set the address"
    echo -e "  ${B}4)${N} Direct again         Clear one route"
    echo -e "  ${B}5)${N} Turn all off         Every route connects directly"
    echo -e "  ${B}0)${N} Back"
    echo ""
    local choice=""
    prompt_read choice "  ${B}Select${N}: "
    case "${choice}" in
      1) proxy_set_route telegram ; pause ;;
      2) proxy_set_route panel ; pause ;;
      3) proxy_set_route payment ; pause ;;
      4)
        local route=""
        prompt_read route "  ${B}Route to clear (telegram/panel/payment)${N}: "
        case "${route}" in
          telegram|panel|payment) proxy_clear_route "$route" ;;
          *) err "Unknown route." ;;
        esac
        pause
        ;;
      5)
        if ask_yn "Connect Telegram, the panel and payments directly?" N; then
          proxy_clear_route all
        fi
        pause
        ;;
      0) return 0 ;;
      "") ;;
      *) err "Invalid option." ; pause ;;
    esac
  done
}

backup_inbox() { printf '%s\n' "${SCRIPT_DIR}/data/backups"; }

list_server_backups() {
  # Newest first; every .zip or encrypted .zip.enc in the folder, whatever its name.
  local dir
  dir="$(backup_inbox)"
  find "$dir" -maxdepth 1 -type f \( -name '*.zip' -o -name '*.zip.enc' \) -printf '%T@ %f\n' 2>/dev/null | sort -rn | head -n 20 | cut -d' ' -f2-
}

hand_backup_to_service() {
  # A file copied in with scp as root must be readable by the service user, and by no one else.
  local file="$1" user group
  user="$(service_user)"
  group="$(id -gn "$user" 2>/dev/null || echo "$user")"
  sudo_wrap chown "${user}:${group}" "$file" 2>/dev/null || true
  sudo_wrap chmod 600 "$file" 2>/dev/null || true
}

_menu_line() {
  # Like _tty, but never onto stdout: the caller's stdout is being captured.
  if [[ -w /dev/tty ]] && printf '%b\n' "$*" > /dev/tty 2>/dev/null; then
    return 0
  fi
  printf '%b\n' "$*" >&2
}

choose_server_backup() {
  # Prints the chosen file name on stdout; menus and hints go to the terminal.
  local dir files choice
  dir="$(backup_inbox)"
  mapfile -t files < <(list_server_backups)
  _menu_line "  Put the backup file in: ${B}${dir}/${N}"
  _menu_line "  ${D}From your computer: scp backup.zip root@$(detect_server_ip):${dir}/${N}"
  _menu_line ""
  if [[ ${#files[@]} -eq 0 ]]; then
    _menu_line "  ${Y}!${N} No .zip file in ${dir} yet."
    return 1
  fi
  local i
  for i in "${!files[@]}"; do
    _menu_line "  ${B}$((i + 1)))${N} ${files[$i]}"
  done
  _menu_line ""
  prompt_read choice "  ${B}Backup number${N} ${D}[0 = back]${N}: "
  if [[ ! "$choice" =~ ^[0-9]+$ ]] || (( choice < 1 || choice > ${#files[@]} )); then
    return 1
  fi
  printf '%s\n' "${files[$((choice - 1))]}"
}

cmd_restore_server() {
  banner_small "Restore a backup"
  local name rc word
  name="$(choose_server_backup)" || return 0
  hand_backup_to_service "$(backup_inbox)/${name}"
  if [[ "$name" == *.enc ]]; then
    run_cli backup-open "$name" || return 1
    name="${name%.enc}"
    hand_backup_to_service "$(backup_inbox)/${name}"
  fi
  rc=0
  run_cli restore-check "$name" || rc=$?
  if [[ "$rc" -eq 3 ]]; then
    warn "Not restored. If the backup is newer than this panel, run Update first, then restore."
    return 1
  elif [[ "$rc" -ne 0 ]]; then
    err "The backup could not be checked."
    return 1
  fi
  echo ""
  local env_flag=()
  if ask_yn "Also restore .env and the SSL certificate from the backup (if it has them)?" Y; then
    env_flag=(--env)
  fi
  warn "This replaces all data on this server. A safety backup is taken first."
  prompt_read word "  ${B}Type restore to continue${N}: "
  if [[ "${word,,}" != "restore" ]]; then
    info "Cancelled; nothing was changed."
    return 0
  fi
  stop_service_if_any
  rc=0
  run_cli restore "$name" --yes --no-restart "${env_flag[@]}" || rc=$?
  restart_service_if_any || true
  if [[ "$rc" -ne 0 ]]; then
    err "Restore failed; this server was put back as it was. Logs: journalctl -u ${SERVICE_NAME} -n 80"
    return 1
  fi
  print_success "Restore complete"
  show_panel_address
  info "Sign in with the web panel username and password of the server the backup came from."
  return 0
}

banner() {
  {
    echo ""
    printf '%s' "$O"
    cat <<'ART'
      __  __       ____ _            _    ____        _
     |  \/  |_ __ / ___| | ___   ___| | _| __ )  ___ | |_
     | |\/| | '__| |   | |/ _ \ / __| |/ /  _ \ / _ \| __|
     | |  | | |  | |___| | (_) | (__|   <| |_) | (_) | |_
     |_|  |_|_|   \____|_|\___/ \___|_|\_\____/ \___/ \__|
ART
    printf '%s\n' "$N"
    printf '  %sPasarGuard Telegram Shop · CLI manager · stable 0.9%s\n' "$D" "$N"
    echo ""
  } > /dev/tty
}

banner_small() {
  {
    echo ""
    printf '%s──────────────────────────────────────────────%s\n' "$O" "$N"
    if [[ -n "${1:-}" ]]; then
      printf '%s  MrClockBot%s  ·  %s%s%s  ·  v%s\n' "$O" "$N" "$B" "$1" "$N" "$(read_app_version)"
    else
      printf '%s  MrClockBot%s  ·  v%s\n' "$O" "$N" "$(read_app_version)"
    fi
    printf '%s──────────────────────────────────────────────%s\n' "$O" "$N"
    echo ""
  } > /dev/tty
}

print_status_box() {
  local ver install_state channel service_state mem_mib cores
  ver="$(read_app_version)"
  if panel_is_installed; then
    install_state="Installed"
  else
    install_state="Not installed"
  fi
  if panel_is_installed; then
    channel="$(normalize_channel "$(env_get DEPLOYED_CHANNEL "$(env_get UPDATE_CHANNEL main)")")"
  else
    channel="—"
  fi
  if service_installed 2>/dev/null && service_active 2>/dev/null; then
    service_state="active"
  elif service_installed 2>/dev/null; then
    service_state="inactive"
  else
    service_state="—"
  fi
  read -r mem_mib cores <<<"$(read_hw_summary)"
  {
    # Horizontal rules only — no vertical box borders (TTY fonts break them).
    printf '  %s── Status ──────────────────────────────%s\n' "$DIM_LINE" "$N"
    printf '  Install : %s%s%s\n' "$B" "$install_state" "$N"
    printf '  Version : %sv%s%s\n' "$B" "$ver" "$N"
    printf '  Channel : %s%s%s\n' "$B" "$channel" "$N"
    printf '  Service : %s%s%s\n' "$B" "$service_state" "$N"
    printf '  Host    : %s%s MiB RAM · %s CPU%s\n' "$D" "$mem_mib" "$cores" "$N"
    printf '  %s────────────────────────────────────────%s\n' "$DIM_LINE" "$N"
    echo ""
  } > /dev/tty
  if hw_is_minimal; then
    {
      printf '  %s! Low resources: 1 CPU and ≈1 GiB RAM detected.%s\n' "$Y" "$N"
      printf '  %s  Install may be slow or fail (pip / PostgreSQL / panel).%s\n' "$Y" "$N"
      printf '  %s  A VPS with 2+ GB RAM and 2+ CPU cores is recommended.%s\n' "$Y" "$N"
      echo ""
    } > /dev/tty
  fi
}

cmd_backup_now() {
  banner_small "Backup"
  if ask_yn "Include .env (tokens and passwords), needed to move to a new server?" Y; then
    run_cli backup --note menu --with-env
  else
    run_cli backup --note menu
  fi
}

show_menu() {
  clear > /dev/tty 2>/dev/null || printf '\033c' > /dev/tty
  banner
  print_status_box
  {
    printf '  %sMenu%s\n' "$O" "$N"
    printf '  %s────%s\n' "$DIM_LINE" "$N"
    printf '  %s1)%s  Install & update   Install main/dev, Update main/dev, uninstall\n' "$O" "$N"
    printf '  %s2)%s  Backup & restore   Create a backup, restore one\n' "$O" "$N"
    printf '  %s3)%s  Panel access       URL, password reset, firewall, SSL\n' "$O" "$N"
    printf '  %s4)%s  Service            Start, stop, restart, logs\n' "$O" "$N"
    printf '  %s5)%s  Settings           .env, proxy, connection-test core\n' "$O" "$N"
    printf '  %s6)%s  Diagnose           Status overview, doctor\n' "$O" "$N"
    printf '  %s0)%s  Exit\n' "$O" "$N"
    echo ""
  } > /dev/tty
}

# Run one menu option in its own subshell: with `set -e`, a failing option would
# otherwise close the whole menu. Not called from a condition, so errexit still
# stops the option at its first error.
run_option() {
  local rc
  trap : INT
  set +e
  ( trap - INT; set -e; "$@" )
  rc=$?
  set -e
  trap - INT
  if [[ ! -f "${SCRIPT_DIR}/pgclock.sh" ]]; then
    exit 0  # uninstalled
  fi
  if [[ "$rc" -ne 0 ]]; then
    err "This option did not finish (code ${rc}); see the messages above."
  fi
  return 0
}

# menu_group "Title" "Label|Description|command args"…
menu_group() {
  local title="$1" choice i label about action
  shift
  while true; do
    banner_small "$title"
    {
      for (( i = 1; i <= $#; i++ )); do
        IFS='|' read -r label about action <<<"${!i}"
        printf '  %s%d)%s %-15s %s\n' "$B" "$i" "$N" "$label" "$about"
      done
      printf '  %s0)%s Back\n\n' "$B" "$N"
    } > /dev/tty
    choice=""
    prompt_read choice "  ${B}Select${N}: "
    case "$choice" in
      0) return 0 ;;
      "") continue ;;
    esac
    if [[ ! "$choice" =~ ^[0-9]{1,2}$ ]] || (( choice < 1 || choice > $# )); then
      err "Invalid option."
      pause
      continue
    fi
    IFS='|' read -r label about action <<<"${!choice}"
    # shellcheck disable=SC2086 # the action is a fixed command with its arguments
    run_option $action
    pause
  done
}

menu_install() {
  menu_group "Install & update" \
    "Update main|Newest stable version, with backup and rollback|cmd_update main" \
    "Update dev|Newest development version|cmd_update dev" \
    "Install main|First install, or repair this one (stable)|cmd_install main" \
    "Install dev|First install, or repair (development)|cmd_install dev" \
    "Uninstall|Remove the panel; backups are kept by default|cmd_uninstall"
}

menu_backup() {
  menu_group "Backup & restore" \
    "Backup now|Save a backup in data/backups|cmd_backup_now" \
    "Restore|Restore a backup file on this server|cmd_restore_server"
}

menu_settings() {
  menu_group "Settings" \
    "Edit .env|Tokens, panel URL, ports|cmd_edit_env" \
    "Proxy|Telegram / panel / payment through a proxy|cmd_proxy" \
    "Setup Xray|Install or repair the connection-test core|cmd_xray"
}

menu_diagnose() {
  menu_group "Diagnose" \
    "Status|Quick health overview|cmd_status" \
    "Doctor|Read-only diagnostics (OK/WARN/FAIL)|cmd_doctor"
}

run_menu() {
  while true; do
    show_menu
    local choice=""
    prompt_read choice "  ${B}Select option${N}: "
    case "${choice}" in
      1) menu_install ;;
      2|backup)    menu_backup ;;
      3|web|panel) run_option cmd_web_panel ;;
      4|service)   run_option cmd_service ;;
      5|settings)  menu_settings ;;
      6|diagnose)  menu_diagnose ;;
      # Words typed instead of numbers, and the numbers 7-14 of the previous menu.
      install-main|install_main) run_option cmd_install main ; pause ;;
      install-dev|install_dev)   run_option cmd_install dev  ; pause ;;
      update-main|update_main)   run_option cmd_update main  ; pause ;;
      update-dev|update_dev)     run_option cmd_update dev   ; pause ;;
      install|i)      run_option cmd_install "" ; pause ;;
      update|u)       run_option cmd_update ""  ; pause ;;
      env|edit)       run_option cmd_edit_env ; pause ;;
      7)              run_option cmd_service ;;
      8|status)       run_option cmd_status ; pause ;;
      9|doctor)       run_option cmd_doctor ; pause ;;
      10|uninstall)   run_option cmd_uninstall ; pause ;;
      11|xray)        run_option cmd_xray ; pause ;;
      12|ssl)         run_option cmd_ssl ;;
      13|restore)     run_option cmd_restore_server ; pause ;;
      14|proxy)       run_option cmd_proxy ;;
      0|exit|q|quit)
        echo ""
        ok "Bye."
        exit 0
        ;;
      "")
        ;;
      *)
        err "Invalid option."
        pause
        ;;
    esac
  done
}

dispatch() {
  local cmd="${1:-}"
  local arg="${2:-}"
  case "${cmd}" in
    ""|menu)       run_menu ;;
    install|i)     cmd_install "${arg}" ;;
    install-main|install_main) cmd_install main ;;
    install-dev|install_dev)   cmd_install dev ;;
    update|u)      cmd_update "${arg}" ;;
    update-main|update_main)   cmd_update main ;;
    update-dev|update_dev)     cmd_update dev ;;
    env|edit|edit-env|dotenv) cmd_edit_env ;;
    web|panel|web-panel) cmd_web_panel ;;
    service|svc)   cmd_service ;;
    status|s)      cmd_status ;;
    doctor|d)      cmd_doctor ;;
    xray)          cmd_xray ;;
    ssl)           cmd_ssl ;;
    proxy)         cmd_proxy ;;
    restore)       cmd_restore_server ;;
    uninstall|remove) cmd_uninstall ;;
    help|-h|--help) cmd_help ;;
    *)
      err "Unknown command: ${cmd}"
      cmd_help
      exit 1
      ;;
  esac
}

if [[ "$_PGCLOCK_SOURCED" -eq 0 ]]; then
  dispatch "$@"
fi
