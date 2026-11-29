#!/usr/bin/env bash
# pi-monitor deploy script. Runs ON THE PI:
#
#   ~/dev/pi-monitor/production/deploy/deploy.sh production   # the live site: exactly the latest main
#   ~/dev/pi-monitor/dev/deploy/deploy.sh dev                 # the dev site: the latest dev branch
#
# Production: refuses if files in production were changed by hand or it has commits that aren't on
# main; backs up the database; moves to exactly the latest main; installs packages; applies database
# changes (new tables/indexes only, data kept); rewrites and restarts the systemd units; then checks
# the site answers and reports the deployed commit.
#
# Dev: moves to the latest dev; refreshes dev's database with a fresh, consistent copy of
# production's; applies database changes; restarts the dev site only (no pings, speed tests or
# other jobs); checks it answers with the deployed commit.
#
# Layout (see docs/workflow.md): ~/dev/pi-monitor/{production,dev,data,config,backups,logs}.
# Real settings: config/settings.toml (production) and config/settings-dev.toml (dev).
# Every run is logged to logs/deploy.log.

set -euo pipefail

main() {
  local env="${1:-}"
  local root="${PIMON_ROOT:-$HOME/dev/pi-monitor}"
  local repo="https://github.com/Marco375/raspberrypi.monitor"
  local branch dir settings
  case "$env" in
    production) branch=main; dir="$root/production"; settings="$root/config/settings.toml" ;;
    dev)        branch=dev;  dir="$root/dev";        settings="$root/config/settings-dev.toml" ;;
    *) echo "usage: deploy.sh production|dev" >&2; return 2 ;;
  esac
  mkdir -p "$root/data" "$root/config" "$root/backups" "$root/logs"
  exec > >(tee -a "$root/logs/deploy.log") 2>&1
  echo "===== $(date '+%Y-%m-%d %H:%M:%S') deploy $env ====="
  [ -f "$settings" ] || die "no settings file at $settings"

  if [ ! -d "$dir/.git" ]; then
    echo "first deploy: cloning $branch into $dir"
    timeout 300 git clone --quiet --branch "$branch" "$repo" "$dir"
  fi
  cd "$dir"

  # Never deploy over hand changes: production must only ever hold commits from main.
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    git status --short --untracked-files=no
    die "files in $dir were changed by hand; back them up and restore them first (nothing was deployed)"
  fi
  timeout 120 git fetch --quiet --tags --prune --force origin
  git checkout --quiet "$branch"
  if [ "$(git rev-list --count "origin/$branch..HEAD")" != 0 ]; then
    die "$dir has commits that aren't on $branch on GitHub (nothing was deployed)"
  fi
  local old new
  old=$(git rev-parse HEAD)
  git merge --quiet --ff-only "origin/$branch"
  new=$(git rev-parse HEAD)
  echo "code: ${old:0:7} -> ${new:0:7} ($(git describe --tags --always))"

  [ -x .venv/bin/python ] || python3 -m venv .venv
  .venv/bin/pip install --quiet --disable-pip-version-check -r requirements-dev.txt
  export PIMON_SETTINGS="$settings"
  .venv/bin/python -m collector check-settings
  local db port
  db=$(.venv/bin/python -c 'from collector import config; print(config.db_path(config.load()))')
  port=$(.venv/bin/python -c 'from collector import config; print(config.load()["web"]["port"])')

  if [ "$env" = production ]; then
    if [ -f "$db" ]; then
      local backup="$root/backups/pi-monitor-$(date +%Y%m%d-%H%M%S)-before-${new:0:7}.sqlite3"
      copy_db "$db" "$backup"
      echo "database backed up to $backup"
    fi
  else
    local prod_db
    prod_db=$(PIMON_SETTINGS="$root/config/settings.toml" .venv/bin/python -c \
      'from collector import config; print(config.db_path(config.load()))')
    [ -f "$prod_db" ] || die "production database $prod_db not found"
    copy_db "$prod_db" "$db.new"
    mv -f "$db.new" "$db"
    rm -f "$db-wal" "$db-shm"
    echo "dev database refreshed from production"
  fi
  .venv/bin/python -m collector migrate

  local tmp
  tmp=$(mktemp -d)
  .venv/bin/python -m collector render-units --out "$tmp" --app-dir "$dir" --settings-path "$settings" >/dev/null
  sudo -n install -m 0644 "$tmp"/pi-monitor-* /etc/systemd/system/
  local unit_list
  unit_list=$(cd "$tmp" && ls pi-monitor-* | grep -E '\.timer$|web\.service$' | tr '\n' ' ')
  rm -rf "$tmp"
  sudo -n systemctl daemon-reload
  sudo -n systemctl enable --quiet $unit_list
  # Restarting a timer never starts its service (Persistent=false), so this doesn't restart the Pi.
  sudo -n systemctl restart $unit_list
  echo "restarted: $unit_list"

  # Check: the site answers and runs exactly the commit just deployed.
  local got="" i
  for i in $(seq 1 20); do
    got=$(curl -fsS --max-time 5 "http://127.0.0.1:$port/api/version" 2>/dev/null \
      | .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["commit"])' 2>/dev/null || true)
    [ -n "$got" ] && break
    sleep 1
  done
  [ "$got" = "$new" ] || die "check failed: the $env site reports '${got:-no answer}', expected $new"
  echo "OK: $env site on port $port runs ${new:0:7} ($(git describe --tags --always))"
}

copy_db() {
  # A consistent copy, even while the jobs are writing (SQLite's online backup).
  "${PY:-python3}" - "$1" "$2" <<'PYCODE'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close(); src.close()
PYCODE
}

die() { echo "DEPLOY FAILED: $*" >&2; exit 1; }

main "$@"
exit
