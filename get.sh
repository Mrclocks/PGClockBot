#!/usr/bin/env bash
# PGClockBot bootstrap — clone if missing, update if present, then open the menu.
#
# Default channel is main (stable 0.9). Development builds use PGCLOCK_CHANNEL=dev.
#
# Fresh or existing server (from any directory):
#   bash <(curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/main/get.sh)
#   PGCLOCK_CHANNEL=dev bash <(curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/dev/get.sh)
#
# Also works (TTY is reattached automatically):
#   curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/main/get.sh | bash
#
# Or locally (inside / next to the repo):
#   bash get.sh
#   bash get.sh update
#   bash get.sh install-main
#
set -euo pipefail

REPO_URL="${PGCLOCK_REPO:-https://github.com/Mrclocks/PGClockBot.git}"
DIR_NAME="${PGCLOCK_DIR:-PGClockBot}"
# Channel: main (stable) or dev. PGCLOCK_CHANNEL aliases PGCLOCK_BRANCH.
CHANNEL_FROM_ENV=0
if [[ -n "${PGCLOCK_CHANNEL:-${PGCLOCK_BRANCH:-}}" ]]; then
  CHANNEL_FROM_ENV=1
fi
_raw_branch="${PGCLOCK_CHANNEL:-${PGCLOCK_BRANCH:-main}}"
case "$(printf '%s' "$_raw_branch" | tr '[:upper:]' '[:lower:]')" in
  dev|develop|development|unstable) REMOTE_BRANCH="dev" ;;
  *) REMOTE_BRANCH="main" ;;
esac
unset _raw_branch
# Only export when the operator set a channel — otherwise keep the interactive prompt.
if [[ "$CHANNEL_FROM_ENV" -eq 1 ]]; then
  export PGCLOCK_CHANNEL="$REMOTE_BRANCH"
fi
# Optional pin: a release tag or full commit SHA. When set, sync checks out
# this ref instead of tracking the branch tip — prefer for production installs.
# Exported so pgclock.sh install/update keep the pin instead of moving to the tip.
REMOTE_REF="${PGCLOCK_REF:-}"
if [[ -n "$REMOTE_REF" ]]; then
  export PGCLOCK_REF="$REMOTE_REF"
fi

info() { echo "  > $*"; }
ok()   { echo "  + $*"; }
warn() { echo "  ! $*"; }
err()  { echo "  x $*" >&2; }

# Resolve project root
if [[ -f "./pgclock.sh" || -f "./install.sh" || -f "./run.py" ]]; then
  ROOT="$(pwd)"
else
  ROOT="$(pwd)/${DIR_NAME}"
fi

backup_runtime() {
  # Preserve config + DB outside of git reset
  RUNTIME_BAK="$(mktemp -d "${TMPDIR:-/tmp}/pgclock-runtime.XXXXXX")"
  # Never copy .venv — it can be hundreds of MB and slows force-sync badly.
  local item copied=1
  shopt -s nullglob
  for item in .env data .env.bak.*; do
    if [[ -e "$item" ]] && ! cp -a "$item" "$RUNTIME_BAK/"; then
      copied=0
      break
    fi
  done
  shopt -u nullglob
  # A partial copy must never be restored over the real files later.
  if [[ "$copied" -eq 0 ]]; then
    rm -rf "$RUNTIME_BAK"
    err "Could not copy .env and data/ aside (is the disk full?) — nothing was changed"
    return 1
  fi
  ok "Runtime backup → ${RUNTIME_BAK}"
}

restore_runtime() {
  local bak_dir="${1:-}"
  [[ -n "$bak_dir" && -d "$bak_dir" ]] || return 0
  local copy_failed=0
  if [[ -e "${bak_dir}/.env" && ! -e .env ]]; then
    cp -a "${bak_dir}/.env" .env || copy_failed=1
    ok "Restored .env"
  elif [[ -e "${bak_dir}/.env" && -e .env ]]; then
    # Prefer existing .env in tree; keep backup copy nearby
    cp -a "${bak_dir}/.env" ".env.restored.from.backup" || copy_failed=1
  fi
  if [[ -d "${bak_dir}/data" ]]; then
    mkdir -p data
    cp -a "${bak_dir}/data/." data/ || copy_failed=1
    ok "Restored data/"
  fi
  shopt -s nullglob
  local bak
  for bak in "${bak_dir}"/.env.bak.*; do
    cp -a "$bak" . || copy_failed=1
  done
  shopt -u nullglob
  # The copy holds secrets, so drop it once everything is back in the tree.
  if [[ "$copy_failed" -eq 0 ]]; then
    rm -rf "$bak_dir"
  else
    warn "Some runtime files were not restored — copy kept at ${bak_dir}"
  fi
}

force_sync_to_remote() {
  local target="${REMOTE_REF:-origin/${REMOTE_BRANCH}}"
  info "Syncing hard to ${target} (keeps .env + data)..."
  backup_runtime || return 1
  local bak="$RUNTIME_BAK"

  git remote set-url origin "$REPO_URL" 2>/dev/null || git remote add origin "$REPO_URL" 2>/dev/null || true
  # Targeted fetch (no tags / no --all) — much faster on weak VPS links.
  # Explicit refspec is required: a single-branch clone only tracks main, so
  # `git fetch origin dev` succeeds onto FETCH_HEAD but never creates origin/dev.
  if [[ -n "$REMOTE_REF" ]]; then
    if [[ "$REMOTE_REF" == -* ]]; then
      err "PGCLOCK_REF is not a valid tag or commit: ${REMOTE_REF}"
      return 1
    fi
    # The ref lands on FETCH_HEAD; a --no-tags clone has no local tag to check out.
    git fetch --no-tags origin "$REMOTE_REF"
    local pinned
    if ! pinned="$(git rev-parse --verify -q 'FETCH_HEAD^{commit}')"; then
      err "${REMOTE_REF} does not point at a commit"
      return 1
    fi
    git checkout -f --detach "$pinned"
    git reset --hard "$pinned"
  else
    if ! git config --get-all remote.origin.fetch 2>/dev/null \
        | grep -qx "+refs/heads/${REMOTE_BRANCH}:refs/remotes/origin/${REMOTE_BRANCH}"; then
      git config --add remote.origin.fetch \
        "+refs/heads/${REMOTE_BRANCH}:refs/remotes/origin/${REMOTE_BRANCH}" 2>/dev/null || true
    fi
    git fetch --no-tags origin \
      "+refs/heads/${REMOTE_BRANCH}:refs/remotes/origin/${REMOTE_BRANCH}" \
      || git fetch --no-tags origin '+refs/heads/*:refs/remotes/origin/*'
    if ! git rev-parse --verify "origin/${REMOTE_BRANCH}" >/dev/null 2>&1; then
      err "origin/${REMOTE_BRANCH} missing after fetch"
      return 1
    fi
    # Detach local dirty state safely
    git checkout -f -B "$REMOTE_BRANCH" "origin/${REMOTE_BRANCH}"
    git reset --hard "origin/${REMOTE_BRANCH}"
  fi
  git clean -fd --exclude=.env --exclude=data --exclude=.venv --exclude='.env.bak.*' --exclude='.env.restored.*'

  restore_runtime "$bak"
  ok "Code synced to ${target}"
}

git_update() {
  if [[ ! -d .git ]]; then
    warn "Not a git repo — skipping pull"
    return 0
  fi

  info "Updating from GitHub..."
  git remote set-url origin "$REPO_URL" 2>/dev/null || true

  # Explicit channel/branch env → hard-sync to that tip (install/update to dev).
  if [[ "$CHANNEL_FROM_ENV" -eq 1 || -n "$REMOTE_REF" ]]; then
    force_sync_to_remote
    return 0
  fi

  local branch
  branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "$REMOTE_BRANCH")"
  if [[ "$branch" == "HEAD" ]]; then
    branch="$REMOTE_BRANCH"
  fi

  git fetch --no-tags --prune origin "$branch" 2>/dev/null \
    || git fetch --no-tags --prune origin "$REMOTE_BRANCH" 2>/dev/null \
    || true

  if git pull --ff-only "origin" "$branch" 2>/dev/null \
    || git pull --ff-only 2>/dev/null; then
    ok "Code updated (branch: ${branch})"
    return 0
  fi

  warn "Fast-forward failed (local changes or divergent history)."
  force_sync_to_remote
}

# Changing files under a live panel mixes old and new code (lazy imports,
# templates). pgclock.sh update stops the service before it syncs.
panel_service_running() {
  command -v systemctl >/dev/null 2>&1 \
    && systemctl is-active --quiet pgclockbot 2>/dev/null
}

# A running panel keeps its code, but the manager script must be current: an
# old pgclock.sh has no backup or rollback. Only that one file is replaced; the
# update itself later syncs the rest. Offline or unreachable: keep the file.
refresh_manager_script() {
  local target="${REMOTE_REF:-$REMOTE_BRANCH}" fresh
  [[ "$target" == -* ]] && return 0
  if ! timeout 60 git fetch --no-tags -q "$REPO_URL" "$target" 2>/dev/null; then
    warn "Could not fetch the latest pgclock.sh — using the installed one"
    return 0
  fi
  fresh="$(mktemp "${TMPDIR:-/tmp}/pgclock-manager.XXXXXX")"
  if git show FETCH_HEAD:pgclock.sh >"$fresh" 2>/dev/null && bash -n "$fresh" 2>/dev/null; then
    cat "$fresh" >pgclock.sh.new && mv -f pgclock.sh.new pgclock.sh
    ok "pgclock.sh refreshed (rollback-safe updater)"
  else
    warn "Fetched pgclock.sh is not usable — using the installed one"
  fi
  rm -f "$fresh" pgclock.sh.new
}

clone_repo() {
  # One commit is enough to run and to update from; the history only costs time.
  git clone -b "$REMOTE_BRANCH" --single-branch --depth 1 "$REPO_URL" "$1"
}

# Runtime files keep their place on disk (a rename, not a copy), so nothing is
# lost when the disk is full or the terminal closes.
move_runtime_files() {
  local from="$1" to="$2" item
  shopt -s nullglob dotglob
  for item in "$from"/.env "$from"/data "$from"/.venv "$from"/.env.bak.* "$from"/.env.restored.*; do
    [[ -e "$item" || -L "$item" ]] || continue
    if [[ "${item##*/}" == "data" && -d "$to/data" ]]; then
      # The repository may ship an empty data/ placeholder.
      rm -rf "$to/data"
    fi
    if ! mv "$item" "$to/"; then
      shopt -u nullglob dotglob
      return 1
    fi
  done
  shopt -u nullglob dotglob
}

# A folder without .git cannot be updated in place. The new clone is made and
# checked next to it first; the old folder is renamed, never deleted.
replace_folder_with_clone() {
  local fresh="${ROOT}.new.$$" previous
  previous="${ROOT}.old.$(date +%Y%m%d%H%M%S)"
  if ! clone_repo "$fresh" || [[ ! -f "$fresh/pgclock.sh" || ! -f "$fresh/run.py" ]]; then
    rm -rf "$fresh"
    err "Could not download the code — ${ROOT} was not changed"
    return 1
  fi
  cd ..
  if ! mv "$ROOT" "$previous"; then
    rm -rf "$fresh"
    err "Could not rename ${ROOT} — it was not changed"
    return 1
  fi
  if ! mv "$fresh" "$ROOT"; then
    mv "$previous" "$ROOT"
    err "Could not put the new code in place — ${ROOT} was put back"
    return 1
  fi
  if ! move_runtime_files "$previous" "$ROOT"; then
    err "Could not move .env and data/ into the new folder. Your files are in:"
    err "  ${previous}  and  ${ROOT}"
    return 1
  fi
  cd "$ROOT"
  ok "Previous folder kept at ${previous}"
}

ensure_repo() {
  if [[ -d "$ROOT" ]]; then
    cd "$ROOT"
    ok "Found existing folder: ${ROOT}"

    if [[ -d .git ]]; then
      if panel_service_running; then
        info "Panel service is running — code left as is (Update in the menu applies new code safely)"
        refresh_manager_script
      else
        git_update
      fi
    elif [[ ! -f pgclock.sh && ! -f run.py ]]; then
      err "Folder exists but is empty/incomplete and has no .git: ${ROOT}"
      err "Remove or rename it, then re-run:"
      err "  mv ${DIR_NAME} ${DIR_NAME}.bak.\$(date +%Y%m%d)"
      err "  bash <(curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/main/get.sh)"
      exit 1
    else
      warn "Folder exists without .git — re-cloning into place"
      replace_folder_with_clone || exit 1
      ok "Re-cloned; .env and data/ kept (branch: ${REMOTE_BRANCH})"
    fi
    return 0
  fi

  info "Cloning ${REPO_URL} (${REMOTE_BRANCH}) → ${ROOT}"
  clone_repo "$ROOT"
  cd "$ROOT"
  ok "Clone complete (branch: ${REMOTE_BRANCH})"
  if [[ -n "$REMOTE_REF" ]]; then
    force_sync_to_remote
  fi
}

ensure_repo

# Final safety: if manager still missing, force sync once more
if [[ ! -f pgclock.sh ]]; then
  warn "pgclock.sh missing after update — forcing sync to origin/${REMOTE_BRANCH}"
  if [[ -d .git ]]; then
    force_sync_to_remote
  fi
fi

if [[ ! -f pgclock.sh ]]; then
  err "pgclock.sh still missing in ${ROOT}"
  err "Manual fix:"
  err "  cd ~ && mv ${DIR_NAME} ${DIR_NAME}.bak.\$(date +%Y%m%d)"
  err "  bash <(curl -fsSL https://raw.githubusercontent.com/Mrclocks/PGClockBot/main/get.sh)"
  exit 1
fi

chmod +x pgclock.sh get.sh install.sh update.sh 2>/dev/null || true

# When the operator set PGCLOCK_CHANNEL=dev|main, rewrite bare install/update
# so pgclock.sh does not fall back to main and undo the channel sync above.
_args=("$@")
if [[ "$CHANNEL_FROM_ENV" -eq 1 && ${#_args[@]} -ge 1 ]]; then
  case "${_args[0]}" in
    update|u)   _args[0]="update-${REMOTE_BRANCH}" ;;
    install|i)  _args[0]="install-${REMOTE_BRANCH}" ;;
  esac
fi

# Pass through optional subcommand (install/update/...), default = menu
# Re-attach TTY so the menu can read keyboard even when launched via curl|bash
# (/dev/tty can exist without a controlling terminal, e.g. under cron: probe it.)
if [[ ! -t 0 ]] && { : </dev/tty; } 2>/dev/null; then
  exec bash pgclock.sh "${_args[@]}" </dev/tty
fi
exec bash pgclock.sh "${_args[@]}"
