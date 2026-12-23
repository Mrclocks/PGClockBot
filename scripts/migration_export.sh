#!/usr/bin/env bash
# Export another sales bot (Mirza, Faoxima, PasarguardBot) from its own server for PGClockBot's setup wizard.
#
#   migration_export.sh                        write the export next to you, to upload it by hand
#   migration_export.sh --to URL --code CODE   also send it to the wizard that showed this command
#   migration_export.sh --undo                 start the old bot again after it was stopped here
#
# It only reads the old bot's database. The old bot is stopped only when you choose so, and --undo reverts that.
# What is sent is encrypted and sealed with the one-time code; the code itself is never sent.
set -Eeuo pipefail
umask 077

WEB_ROOT="${PGCLOCK_EXPORT_WEB_ROOT:-/var/www/html}"
PASARGUARDBOT_DIR="${PGCLOCK_EXPORT_PASARGUARDBOT_DIR:-/opt/pasarguardbot}"
STATE_DIR="${PGCLOCK_EXPORT_STATE_DIR:-/root/pgclock-migration}"
OUT_DIR="${PGCLOCK_EXPORT_OUT_DIR:-$PWD}"
TELEGRAM_API="https://api.telegram.org"
PBKDF2_ROUNDS=100000
TABLES="user invoice service_other payment_report product marzban_panel botsaz discount discountsell
card_number support_message wallet_ledger sale_ledger services panels plans transactions discount_codes
manual_cards bot_resellers bot_reseller_services bot_reseller_grants bot_reseller_users reseller_accounts"

TARGET="" CODE="" UNDO=0 STOP=""
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
trap 'printf "\nThe export stopped at line %s; nothing was sent.\n" "$LINENO" >&2' ERR

say() { printf '%s\n' "$*"; }
die() { trap - ERR; printf 'Error: %s\n' "$*" >&2; exit 1; }

usage() {
  say "Export another sales bot for PGClockBot's setup wizard."
  say "  (no option)             write the export here, to upload it by hand"
  say "  --to URL --code CODE    also send it to the wizard that showed this command"
  say "  --stop | --keep-running answer the question about stopping the old bot"
  say "  --undo                  start the old bot again after it was stopped here"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --to) TARGET="${2:-}"; shift 2 || die "--to needs an address" ;;
    --code) CODE="${2:-}"; shift 2 || die "--code needs a code" ;;
    --stop) STOP=1; shift ;;
    --keep-running) STOP=0; shift ;;
    --undo) UNDO=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

# One line per bot found: kind|folder|app container|database container
FOUND=()

config_value() { # file, variable name: the quoted value of a PHP assignment
  { grep -E "^[[:space:]]*\\\$$2[[:space:]]*=" "$1" || true; } | tail -n1 |
    sed -E "s/^[^=]*=[[:space:]]*//; t start; :start; s/^'([^']*)'.*$/\1/; t; s/^\"([^\"]*)\".*$/\1/; t; s/[[:space:]]*;.*$//"
}

env_value() { # file, variable name
  [ -r "$1" ] || return 0
  { grep -E "^[[:space:]]*(export[[:space:]]+)?$2=" "$1" || true; } | tail -n1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"][[:space:]]*$//; s/\r$//"
}

url_text() { printf '%b' "${1//%/\\x}"; } # undo the %40 style of a database address

has_docker() { command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; }

find_bots() {
  local config folder app project db
  for config in "$WEB_ROOT"/config.php "$WEB_ROOT"/*/config.php; do
    [ -r "$config" ] || continue
    folder="$(dirname "$config")"
    [ -f "$folder/botapi.php" ] && [ -n "$(config_value "$config" dbname)" ] && [ -n "$(config_value "$config" APIKEY)" ] || continue
    FOUND+=("web|$folder||")
  done
  if has_docker; then
    while read -r app; do
      [ -n "$app" ] || continue
      folder="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/www/faoxima"}}{{.Source}}{{end}}{{end}}' "$app")"
      project="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$app")"
      db="$(docker ps -q --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=db" | head -n1)"
      [ -n "$folder" ] && [ -n "$db" ] && FOUND+=("faoxima|$folder|$app|$db")
    done < <(docker ps --filter "ancestor=faoxima_app:latest" --format '{{.Names}}')
  fi
  if [ -r "$PASARGUARDBOT_DIR/.env" ]; then
    app="" db=""
    if has_docker; then
      app="$(docker ps -a --filter 'name=^pasarguardbot$' --format '{{.Names}}')"
      db="$(docker ps --filter 'name=^pasarguardbot-mariadb$' --format '{{.Names}}')"
    fi
    FOUND+=("pasarguardbot|$PASARGUARDBOT_DIR|$app|$db")
  fi
}

choose_bot() {
  [ "${#FOUND[@]}" -gt 0 ] || die "no Mirza, Faoxima or PasarguardBot was found on this server. Run this on the old bot's server, or upload the bot's own backup in the wizard."
  local index answer=1
  if [ "${#FOUND[@]}" -gt 1 ]; then
    say "Several bots are installed here:"
    for index in "${!FOUND[@]}"; do say "  $((index + 1))) $(cut -d'|' -f2 <<<"${FOUND[$index]}")"; done
    read -r -p "Which one? " answer
  fi
  [[ "$answer" =~ ^[0-9]+$ ]] && [ "$answer" -ge 1 ] && [ "$answer" -le "${#FOUND[@]}" ] || die "not one of the choices"
  IFS='|' read -r KIND FOLDER APP DB <<<"${FOUND[$((answer - 1))]}"
}

read_settings() {
  local url rest
  DB_HOST=localhost DB_PORT="" DB_USER="" DB_PASS="" DB_NAME=""
  case "$KIND" in
    web)
      local config="$FOLDER/config.php"
      DB_HOST="$(config_value "$config" dbhost)"; DB_HOST="${DB_HOST:-localhost}"
      DB_NAME="$(config_value "$config" dbname)"; DB_USER="$(config_value "$config" usernamedb)"
      DB_PASS="$(config_value "$config" passworddb)"
      BOT_TOKEN="$(config_value "$config" APIKEY)"; BOT_NAME="$(config_value "$config" usernamebot)"
      ADMINS="$(config_value "$config" adminnumber)" ;;
    faoxima)
      DB_NAME="$(env_value "$FOLDER/.env" MYSQL_DATABASE)"; DB_NAME="${DB_NAME:-$(env_value "$FOLDER/.env" DB_NAME)}"
      BOT_TOKEN="$(env_value "$FOLDER/.env" TELEGRAM_BOT_TOKEN)"; BOT_NAME="$(config_value "$FOLDER/config.php" usernamebot)"
      ADMINS="$(env_value "$FOLDER/.env" TELEGRAM_ADMIN_ID)" ;;
    pasarguardbot)
      BOT_TOKEN="$(env_value "$FOLDER/.env" BOT_TOKEN)"; BOT_NAME="$(env_value "$FOLDER/.env" BOT_TAG)"
      ADMINS="$(env_value "$FOLDER/.env" ADMIN_ID)"
      # mysql+asyncmy://user:password@host:port/name
      url="$(env_value "$FOLDER/.env" SQLALCHEMY_DATABASE_URL)"
      [[ "$url" == mysql* || "$url" == mariadb* ]] || die "this PasarguardBot does not use MariaDB; it cannot be exported"
      rest="${url#*://}"; DB_NAME="${rest##*/}"; DB_NAME="${DB_NAME%%\?*}"; rest="${rest%/*}"
      DB_USER="$(url_text "${rest%%:*}")"; DB_PASS="${rest#*:}"; DB_PASS="$(url_text "${DB_PASS%@*}")"
      DB_HOST="${rest##*@}"; [[ "$DB_HOST" == *:* ]] && DB_PORT="${DB_HOST##*:}"; DB_HOST="${DB_HOST%%:*}"
      [ "$DB_HOST" = localhost ] && [ -n "$DB_PORT" ] && DB_HOST=127.0.0.1 ;;
  esac
  [ -n "$DB_NAME" ] || die "the database name was not found in the bot's settings"
}

# Runs a database client on this server or in the database container; the password never shows in a process list.
db_client() { # mysql|dump, arguments...
  local tool="$1"; shift
  if [ -n "$DB" ]; then
    docker exec "$DB" sh -c '
      tool="$1"; shift
      if [ "$tool" = dump ]; then command -v mariadb-dump >/dev/null && tool=mariadb-dump || tool=mysqldump
      else command -v mariadb >/dev/null && tool=mariadb || tool=mysql; fi
      MYSQL_PWD="${MYSQL_ROOT_PASSWORD:-$MARIADB_ROOT_PASSWORD}" exec "$tool" -uroot "$@"' sh "$tool" "$@"
    return
  fi
  if [ "$tool" = dump ]; then command -v mariadb-dump >/dev/null && tool=mariadb-dump || tool=mysqldump
  else command -v mariadb >/dev/null && tool=mariadb || tool=mysql; fi
  command -v "$tool" >/dev/null || die "$tool is not installed on this server"
  MYSQL_PWD="$DB_PASS" "$tool" -h "$DB_HOST" ${DB_PORT:+-P "$DB_PORT"} -u "$DB_USER" "$@"
}

dump_database() {
  local present name wanted=()
  present="$(db_client mysql -N -B -e 'SHOW TABLES' "$DB_NAME")" || die "the bot's database did not open"
  for name in $TABLES; do
    # Table names keep their own letter case.
    name="$(grep -ixF -- "$name" <<<"$present" | head -n1 || true)"
    [ -n "$name" ] && wanted+=("$name")
  done
  [ "${#wanted[@]}" -gt 2 ] || die "this database does not look like the bot's database"
  say "Reading the database (${#wanted[@]} tables)..."
  db_client dump --single-transaction --quick --skip-lock-tables --no-tablespaces --skip-triggers \
    --default-character-set=utf8mb4 "$DB_NAME" "${wanted[@]}" >"$WORK/files/database.sql"
  tail -c 200 "$WORK/files/database.sql" | grep -q 'Dump completed' || die "the database export is incomplete"
}

json_text() { local text="${1//\\/}"; printf '"%s"' "${text//\"/}"; }

collect_files() {
  printf '{"bot_token": %s, "bot_username": %s, "admin_ids": %s}\n' \
    "$(json_text "$BOT_TOKEN")" "$(json_text "$BOT_NAME")" "$(json_text "$ADMINS")" >"$WORK/files/pgclock_source.json"
  if [ -d "$FOLDER/vpnbot" ]; then
    # Wallets of the representatives' own bots are kept in files, not in the database.
    (cd "$FOLDER" && find vpnbot -mindepth 1 -maxdepth 5 \( -name '*.json' -path '*/data/*' -o -name index.php \) -type f -print0 |
      tar -cf - --null -T -) | tar -xf - -C "$WORK/files"
  fi
}

telegram() { # token, method: the token stays out of the process list
  curl -fsS --max-time 20 -K - <<<"url = \"$TELEGRAM_API/bot$1/$2\""
}

# Faoxima only accepts updates that carry a secret, which Telegram never tells; it is set again on --undo.
webhook_secret() { # token
  [ -f "$FOLDER/lib/WebhookAuth.php" ] || return 0
  local own=""
  if [ "$1" = "$BOT_TOKEN" ]; then
    own="$(env_value "$FOLDER/.env" TELEGRAM_WEBHOOK_SECRET)"
    [ -n "$own" ] || own="$(sed -nE "s/^[[:space:]]*define\([[:space:]]*['\"]TELEGRAM_WEBHOOK_SECRET['\"][[:space:]]*,[[:space:]]*['\"]([^'\"]*)['\"].*/\1/p" "$FOLDER/config.php" | tail -n1)"
  fi
  printf '%s' "${own:-$(printf '%s_faoxima_webhook_secret' "$1" | digest)}"
}

stop_web_bot() {
  local user token url info tokens
  : >"$STATE_DIR/webhooks"
  for user in www-data root; do
    crontab -u "$user" -l >"$STATE_DIR/crontab.$user" 2>/dev/null || { rm -f "$STATE_DIR/crontab.$user"; continue; }
    DOMAIN="$(config_value "$FOLDER/config.php" domainhosts)" FOLDER="$FOLDER" awk '
      $0 !~ /^[[:space:]]*#/ && ((ENVIRON["DOMAIN"] != "" && index($0, ENVIRON["DOMAIN"])) || index($0, ENVIRON["FOLDER"] "/")) { print "#pgclock# " $0; next }
      { print }' "$STATE_DIR/crontab.$user" | crontab -u "$user" -
  done
  tokens="$(db_client mysql -N -B -e 'SELECT bot_token FROM botsaz' "$DB_NAME" 2>/dev/null || true)"
  while read -r token; do
    [[ "$token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || continue
    if ! info="$(telegram "$token" getWebhookInfo)"; then
      [ "$token" != "$BOT_TOKEN" ] || die "Telegram did not answer, so the bot could not be stopped; run --undo and try again"
      say "Warning: Telegram did not answer for one representative's bot; it was left as it is."
      continue
    fi
    url="$(sed -nE 's/.*"url":"([^"]*)".*/\1/p' <<<"$info" | sed 's#\\/#/#g')"
    [ -n "$url" ] || continue
    printf '%s %s %s\n' "$token" "$url" "$(webhook_secret "$token")" >>"$STATE_DIR/webhooks"
    telegram "$token" deleteWebhook >/dev/null || die "Telegram did not accept stopping the bot; run --undo and try again"
  done <<<"$BOT_TOKEN
$tokens"
}

stop_bot() {
  mkdir -p "$STATE_DIR"
  [ ! -e "$STATE_DIR/stopped" ] || { say "The old bot was already stopped here."; return; }
  say "Stopping the old bot..."
  printf '%s|%s|%s\n' "$KIND" "$FOLDER" "$APP" >"$STATE_DIR/stopped"
  if [ "$KIND" = web ]; then stop_web_bot
  elif [ -n "$APP" ]; then docker stop "$APP" >/dev/null
  else systemctl stop pasarguardbot; fi
  say "The old bot is stopped. To start it again: run this script with --undo"
}

undo_stop() {
  local kind folder app user token url secret
  [ -r "$STATE_DIR/stopped" ] || die "no bot was stopped by this script"
  IFS='|' read -r kind folder app <"$STATE_DIR/stopped"
  if [ "$kind" = web ]; then
    for user in www-data root; do
      [ -r "$STATE_DIR/crontab.$user" ] && crontab -u "$user" "$STATE_DIR/crontab.$user"
    done
    while read -r token url secret; do
      [ -n "$url" ] || continue
      curl -fsS --max-time 20 -o /dev/null -K - <<<"url = \"$TELEGRAM_API/bot$token/setWebhook\"
data-urlencode = \"url=$url\"${secret:+
data-urlencode = \"secret_token=$secret\"}"
    done <"$STATE_DIR/webhooks"
  elif [ -n "$app" ]; then docker start "$app" >/dev/null
  else systemctl start pasarguardbot; fi
  rm -rf "$STATE_DIR"
  say "The old bot in $folder is running again."
}

ask_stop() {
  [ -z "$STOP" ] || return 0
  local answer
  say ""
  say "  1) Test only: export now, the old bot keeps working"
  say "  2) Final move: stop the old bot first, then export (nothing sold in between is lost; --undo reverts it)"
  read -r -p "Choose 1 or 2: " answer
  case "$answer" in 1) STOP=0 ;; 2) STOP=1 ;; *) die "choose 1 or 2" ;; esac
}

digest() { sha256sum | cut -d' ' -f1; }

send_export() { # file
  local id seal status
  id="$(printf 'id:%s' "$CODE" | digest)"
  PGCLOCK_KEY="$(printf 'enc:%s' "$CODE" | digest)" openssl enc -aes-256-ctr -pbkdf2 -iter "$PBKDF2_ROUNDS" -md sha256 -salt \
    -in "$1" -out "$WORK/sealed" -pass env:PGCLOCK_KEY
  seal="$(printf '%s%s' "$(printf 'mac:%s' "$CODE" | digest)" "$(digest <"$WORK/sealed")" | digest)"
  say "Sending the export to $TARGET ..."
  status="$(curl -sS --connect-timeout 20 --max-time 3600 -o "$WORK/answer" -w '%{http_code}' -X POST -T "$WORK/sealed" \
    -H 'Content-Type: application/octet-stream' -H "X-Transfer-Id: $id" -H "X-Transfer-Seal: $seal" \
    "${TARGET%/}/setup/migrate/receive")" || status=000
  case "$status" in
    200) say "Done. Go back to the setup page; it continues by itself." ;;
    403) say "The code has expired or was used. Refresh the setup page and run its new command, or upload the file by hand." ;;
    *) say "Sending failed (HTTP $status). Upload the file by hand in the setup page."; [ -s "$WORK/answer" ] && head -c 500 "$WORK/answer"; say "" ;;
  esac
  [ "$status" = 200 ]
}

main() {
  [ "$(id -u)" = 0 ] || [ -n "${PGCLOCK_EXPORT_ANY_USER:-}" ] || die "run this as root (sudo -i)"
  if [ "$UNDO" = 1 ]; then undo_stop; return; fi
  if [ -n "$TARGET$CODE" ]; then
    # "]" comes first and "-" last: bash knows no escapes inside a bracket expression.
    local address='^https?://[][A-Za-z0-9.:_-]+/?$'
    [[ "$TARGET" =~ $address ]] || die "the address after --to is not valid"
    [[ "$CODE" =~ ^[0-9a-f]{64}$ ]] || die "the code is not complete; copy the whole command"
  fi
  find_bots; choose_bot; read_settings
  say "Found: $KIND in $FOLDER"
  ask_stop
  [ "$STOP" = 0 ] || stop_bot
  mkdir "$WORK/files"
  dump_database; collect_files
  local file; file="$OUT_DIR/pgclock-export-$(date +%Y%m%d-%H%M%S).tar.gz"
  tar -czf "$file" -C "$WORK/files" .
  say "Saved: $file (it holds customer data and the bot token; delete it after the move)"
  if [ -n "$CODE" ]; then send_export "$file" || exit 1; else say "Upload this file in the setup page."; fi
}

main
