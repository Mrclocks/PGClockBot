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
SETTLE_SEC="${PGCLOCK_EXPORT_SETTLE_SEC:-5}" # for a request that was already running when the bot stopped
# Every page of the PHP bots loads config.php: the mini app, the web panel, the payment callbacks and the cron
# jobs all end at this line. Only the subscription links keep answering, so customers stay connected.
SHUT_MARK="pgclock-stopped"
SHUT_LINE="if (basename(dirname(\$_SERVER['SCRIPT_FILENAME'] ?? '')) !== 'sub') { http_response_code(503); exit; } // $SHUT_MARK"
TABLES="user invoice service_other payment_report product marzban_panel botsaz discount discountsell
card_number support_message wallet_ledger sale_ledger services panels plans transactions discount_codes
manual_cards bot_resellers bot_reseller_services bot_reseller_grants bot_reseller_users reseller_accounts
giftcodeconsumed discount_code_uses cancel_service requestagent queued_renewal manualsell help channels help_buttons
cryptopayments stars_transactions tonpays_invoices ir_gateway_payments auto_cart referral_rewards pending_configs"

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
  local lines quoted
  lines="$(grep -E "^[[:space:]]*\\\$$2[[:space:]]*=" "$1" || true)"
  # Faoxima tidies a value in a second line ($domainhosts = rtrim(...)); the text somebody typed is what counts.
  quoted="$(grep -E "=[[:space:]]*['\"]" <<<"$lines" || true)"
  tail -n1 <<<"${quoted:-$lines}" |
    sed -E "s/^[^=]*=[[:space:]]*//; t start; :start; s/^'([^']*)'.*$/\1/; t; s/^\"([^\"]*)\".*$/\1/; t; s/[[:space:]]*;.*$//"
}

env_value() { # file, variable name
  [ -r "$1" ] || return 0
  { grep -E "^[[:space:]]*(export[[:space:]]+)?$2=" "$1" || true; } | tail -n1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"][[:space:]]*$//; s/\r$//"
}

url_text() { printf '%b' "${1//%/\\x}"; } # undo the %40 style of a database address

has_docker() { command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; }

find_bots() {
  local config folder app project db seen=$'\n'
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
      # Every extra bot of a Faoxima server has its own app container and folder; a one-off run repeats a folder.
      [ -n "$folder" ] && [ -n "$db" ] && [[ "$seen" != *$'\n'"$folder"$'\n'* ]] || continue
      seen+="$folder"$'\n'
      FOUND+=("faoxima|$folder|$app|$db")
    done < <(docker ps -a --filter "ancestor=faoxima_app:latest" --filter "label=com.docker.compose.oneoff=False" --format '{{.Names}}')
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
  local stopped=false state domain=""
  state="$(state_of "$FOLDER")"
  [ -z "$state" ] || [ ! -e "$state/complete" ] || stopped=true
  [ "$KIND" = pasarguardbot ] || domain="$(config_value "$FOLDER/config.php" domainhosts)"
  printf '{"bot_token": %s, "bot_username": %s, "admin_ids": %s, "bot_stopped": %s, "exported_at": %s, "link_domain": %s}\n' \
    "$(json_text "$BOT_TOKEN")" "$(json_text "$BOT_NAME")" "$(json_text "$ADMINS")" "$stopped" "$EXPORTED_AT" "$(json_text "$domain")" \
    >"$WORK/files/pgclock_source.json"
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

# Several bots of one server can be stopped, so each has a state folder. Earlier releases of this script kept
# a single one, straight in STATE_DIR.
state_folders() {
  local folder
  for folder in "$STATE_DIR" "$STATE_DIR"/*/; do
    [ ! -r "${folder%/}/stopped" ] || printf '%s\n' "${folder%/}"
  done
}

state_of() { # bot folder: where its stopping was noted, or nothing
  local state
  while read -r state; do
    [ "$(cut -d'|' -f2 "$state/stopped")" != "$1" ] || { printf '%s' "$state"; return; }
  done < <(state_folders)
}

rewrite_file() { # file, new content on standard input: owner and permissions stay
  cat >"$WORK/rewritten"
  [ -s "$WORK/rewritten" ] || die "a file of the old bot could not be read"
  cat "$WORK/rewritten" >"$1"
}

shut_pages() { # bot folder
  local config="$1/config.php"
  ! grep -qF "$SHUT_MARK" "$config" || return 0
  head -n1 "$config" | grep -q '^<?php' || die "the old bot's config.php looks unusual, so its pages could not be closed"
  SHUT_LINE="$SHUT_LINE" awk 'NR == 1 { sub(/^<\?php/, "<?php\n" ENVIRON["SHUT_LINE"] "\n") } { print }' "$config" | rewrite_file "$config"
}

open_pages() { # bot folder
  local config="$1/config.php"
  [ -f "$config" ] && grep -qF "$SHUT_MARK" "$config" || return 0
  awk -v mark="$SHUT_MARK" '
    NR == 2 && index($0, mark) { was_shut = 1; next }
    NR == 1 { first = $0; next }
    NR == 3 && was_shut { print first $0; next }
    NR == 2 { print first }
    { print }' "$config" | rewrite_file "$config"
}

stop_web_bot() { # state folder
  local user domain
  shut_pages "$FOLDER"
  domain="$(config_value "$FOLDER/config.php" domainhosts)"
  domain="${domain#*://}"
  # With the whole address up to /cronbot/, another bot in a folder with a similar name keeps its lines.
  for user in www-data root; do
    crontab -u "$user" -l >"$WORK/crontab" 2>/dev/null || continue
    : >"$1/lines.$user"
    LINES_OFF="$1/lines.$user" ADDRESS="//${domain%/}/cronbot/" SCRIPTS="$FOLDER/cronbot/" awk '
      $0 !~ /^[[:space:]]*#/ && (index($0, ENVIRON["ADDRESS"]) || index($0, ENVIRON["SCRIPTS"])) {
        print >ENVIRON["LINES_OFF"]; print "#pgclock# " $0; next }
      { print }' "$WORK/crontab" | crontab -u "$user" -
  done
}

# While a webhook is set, Telegram still counts the old bot as connected and the setup wizard refuses the import.
stop_webhooks() { # state folder
  local token url info tokens
  : >"$1/webhooks"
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
    printf '%s %s %s\n' "$token" "$url" "$(webhook_secret "$token")" >>"$1/webhooks"
    telegram "$token" deleteWebhook >/dev/null || die "Telegram did not accept stopping the bot; run --undo and try again"
  done <<<"$BOT_TOKEN
$tokens"
}

stop_bot() {
  local state
  state="$(state_of "$FOLDER")"
  if [ -n "$state" ]; then
    [ -e "$state/complete" ] || die "an earlier stop of this bot did not finish; run --undo and try again"
    # Earlier releases left the pages of a web bot open, and the webhooks of Faoxima in Docker set.
    [ "$KIND" != web ] || shut_pages "$FOLDER"
    if [ "$KIND" = faoxima ] && [ ! -e "$state/webhooks" ]; then
      rm -f "$state/complete"
      stop_webhooks "$state"
      : >"$state/complete"
    fi
    say "The old bot was already stopped here."
    return
  fi
  state="$STATE_DIR/$(printf '%s' "$FOLDER" | digest | cut -c1-16)"
  mkdir -p "$state"
  say "Stopping the old bot..."
  printf '%s|%s|%s\n' "$KIND" "$FOLDER" "$APP" >"$state/stopped"
  if [ "$KIND" = web ]; then stop_web_bot "$state"
  elif [ -n "$APP" ]; then docker stop "$APP" >/dev/null
  else systemctl disable --now pasarguardbot; fi
  [ "$KIND" = pasarguardbot ] || stop_webhooks "$state"
  sleep "$SETTLE_SEC"
  : >"$state/complete"
  say "The old bot is stopped. To start it again: run this script with --undo"
}

choose_state() { # sets STATE to the stopped bot that starts again
  local states=() index answer=1
  mapfile -t states < <(state_folders)
  [ "${#states[@]}" -gt 0 ] || die "no bot was stopped by this script"
  if [ "${#states[@]}" -gt 1 ]; then
    say "Several bots were stopped here:"
    for index in "${!states[@]}"; do say "  $((index + 1))) $(cut -d'|' -f2 "${states[$index]}/stopped")"; done
    read -r -p "Which one starts again? " answer
  fi
  [[ "$answer" =~ ^[0-9]+$ ]] && [ "$answer" -ge 1 ] && [ "$answer" -le "${#states[@]}" ] || die "not one of the choices"
  STATE="${states[$((answer - 1))]}"
}

# Only the lines switched off for this bot come back; whatever else changed in the crontab since then stays.
restore_cron() { # user, file with the lines
  [ -r "$2" ] && crontab -u "$1" -l >"$WORK/crontab" 2>/dev/null || return 0
  LINES_OFF="$2" awk '
    BEGIN { while ((getline line < ENVIRON["LINES_OFF"]) > 0) off[line] = 1 }
    index($0, "#pgclock# ") == 1 && (substr($0, 11) in off) { print substr($0, 11); next }
    { print }' "$WORK/crontab" | crontab -u "$1" -
}

restore_webhooks() { # state folder
  local token url secret is_first=1
  [ -r "$1/webhooks" ] || return 0
  while read -r token url secret; do
    [ -n "$url" ] || continue
    if ! curl -fsS --max-time 20 -o /dev/null -K - <<<"url = \"$TELEGRAM_API/bot$token/setWebhook\"
data-urlencode = \"url=$url\"${secret:+
data-urlencode = \"secret_token=$secret\"}"; then
      # The first one is the bot itself; a representative may have changed their token since.
      [ "$is_first" = 0 ] || die "Telegram did not accept starting the bot; run --undo again"
      say "Warning: Telegram did not accept one representative's bot; it has to be connected again by hand."
    fi
    is_first=0
  done <"$1/webhooks"
}

undo_stop() {
  local kind folder app user STATE
  choose_state
  IFS='|' read -r kind folder app <"$STATE/stopped"
  if [ "$kind" = web ]; then
    open_pages "$folder"
    for user in www-data root; do
      restore_cron "$user" "$STATE/lines.$user"
      restore_cron "$user" "$STATE/crontab.$user" # the name an earlier release used
    done
  elif [ -n "$app" ]; then docker start "$app" >/dev/null
  else systemctl enable --now pasarguardbot; fi
  restore_webhooks "$STATE"
  rm -f "$STATE/stopped" "$STATE/complete" "$STATE/webhooks" "$STATE"/lines.* "$STATE"/crontab.*
  [ "$STATE" = "$STATE_DIR" ] || rmdir "$STATE" || true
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
  EXPORTED_AT="$(date +%s)"
  dump_database; collect_files
  local file; file="$OUT_DIR/pgclock-export-$(date +%Y%m%d-%H%M%S).tar.gz"
  tar -czf "$file" -C "$WORK/files" .
  say "Saved: $file (it holds customer data and the bot token; delete it after the move)"
  if [ -n "$CODE" ]; then send_export "$file" || exit 1; else say "Upload this file in the setup page."; fi
}

main
