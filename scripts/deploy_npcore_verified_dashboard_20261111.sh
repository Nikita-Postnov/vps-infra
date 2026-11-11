#!/usr/bin/env bash
# NPCore verified Dashboard release: backup, guarded fast-forward, health, rollback.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077

D=/root/dashboard
BOT=/root/telegram_bot
SAFE=/root/vps-infra/scripts/safe-deploy.sh
MARK=/var/lib/npcore/deployments/dashboard.sha
HEALTH=http://127.0.0.1:8081/api/health
OLD=6d5c4f191c7542aaa9a8d1c4a95f81f39dbc6c40
TARGET=82bf3315e388ee4ab34a0790ad6399a738d01678
BOT_OLD=95c3f2755340ac737fda1553712135c06abf8e44
BACKUP_ROOT=/root/npcore-backups
KNOWN_STALE_MARKER=200333ccf55f3366e21f24602d836beee27a37bc
changed=0
BACKUP_DIR=''
marker_before=''
marker_existed=0

say() { printf '\n=== %s ===\n' "$*"; }
health() {
  systemctl is-active --quiet dashboard &&
  curl --noproxy '*' --fail --silent --show-error --max-time 8 "$HEALTH" |
    /usr/bin/python3 -c 'import json,sys; assert json.load(sys.stdin).get("ok") is True'
}
rollback() {
  say 'ОШИБКА: ПРОВЕРКА ОТКАТА'
  if [[ $(git -C "$D" rev-parse HEAD) == "$TARGET" ]]; then
    git -C "$D" reset --hard "$OLD" || return 1
    systemctl restart dashboard || return 1
  fi
  [[ $(git -C "$D" rev-parse HEAD) == "$OLD" ]] || return 1
  local marker_now=''
  [[ ! -f "$MARK" ]] || marker_now=$(cat "$MARK")
  if [[ -n "$marker_now" && "$marker_now" != "$TARGET" && "$marker_now" != "$marker_before" ]]; then
    echo "CRITICAL: marker changed unexpectedly during rollback: $marker_now" >&2
    return 1
  fi
  if (( marker_existed )); then
    local temp
    temp=$(mktemp /var/lib/npcore/deployments/.dashboard-rollback.XXXXXX)
    printf '%s\n' "$marker_before" > "$temp"
    chmod 644 "$temp"
    mv -f "$temp" "$MARK"
  elif [[ -f "$MARK" ]]; then
    rm -f "$MARK"
  fi
  health || return 1
  echo 'ROLLBACK_OK: Dashboard restored, HTTP 200'
}
on_exit() {
  local rc=$?
  trap - EXIT
  if (( rc != 0 && changed == 1 )); then
    set +e
    rollback
    local rolled=$?
    set -e
    if (( rolled != 0 )); then
      echo 'CRITICAL: manual Dashboard recovery needed' >&2
    fi
  fi
  if (( rc != 0 )); then echo "DEPLOY_FAIL: rc=$rc backup=$BACKUP_DIR" >&2; fi
  exit "$rc"
}
trap on_exit EXIT

[[ $(id -u) -eq 0 ]]
exec 9>/run/lock/npcore-dashboard-deploy.lock
flock -n 9

say 'PRE-DEPLOY CHECKS'
[[ $(git -C "$D" branch --show-current) == master ]]
[[ $(git -C "$D" rev-parse HEAD) == "$OLD" ]]
[[ $(git -C "$BOT" rev-parse HEAD) == "$BOT_OLD" ]]
git -C "$D" diff --quiet
git -C "$D" diff --cached --quiet
[[ -r "$SAFE" ]]
[[ $(git hash-object "$SAFE") == ae4fc58912497f044ebe2fc989e2c05b28a4ac0a ]]
[[ -f "$BOT/Data/reminders.db" && -d "$D/Data" ]]
systemctl is-active --quiet united_bot
systemctl is-active --quiet tg_userbot
systemctl is-active --quiet nginx
health
if [[ -f "$MARK" ]]; then
  marker_existed=1
  marker_before=$(cat "$MARK")
  if [[ "$marker_before" != "$OLD" && "$marker_before" != "$KNOWN_STALE_MARKER" ]]; then
    echo "ERROR: unexpected Dashboard deployment marker: $marker_before" >&2
    exit 1
  fi
  if [[ "$marker_before" == "$KNOWN_STALE_MARKER" ]]; then
    echo "WARN: known stale deployment marker will be preserved and reconciled: $marker_before"
  fi
fi
free_kb=$(df -Pk /root | awk 'NR==2 {print $4}')
(( free_kb >= 2097152 ))
echo "From=$OLD To=$TARGET FreeKiB=$free_kb"

say 'VERIFY REMOTE RELEASE'
git -C "$D" fetch -q origin master
[[ $(git -C "$D" rev-parse origin/master) == "$TARGET" ]]
git -C "$D" merge-base --is-ancestor "$OLD" "$TARGET"
[[ -z $(git -C "$D" status --porcelain --untracked-files=no) ]]

say 'PRIVATE SOURCE AND USER-DATA BACKUP'
mkdir -p -m 700 "$BACKUP_ROOT"
BACKUP_DIR=$(mktemp -d "$BACKUP_ROOT/npcore-20261111-XXXXXX")
chmod 700 "$BACKUP_DIR"
printf '%s\n' "$OLD" > "$BACKUP_DIR/dashboard-before.sha"
printf '%s\n' "$TARGET" > "$BACKUP_DIR/dashboard-target.sha"
if (( marker_existed )); then
  cp -p -- "$MARK" "$BACKUP_DIR/dashboard-marker-before.sha"
else
  printf '%s\n' 'MISSING' > "$BACKUP_DIR/dashboard-marker-before.sha"
fi
git -C "$D" archive "$OLD" | gzip -1 > "$BACKUP_DIR/dashboard-source.tar.gz"
git -C "$BOT" archive "$BOT_OLD" | gzip -1 > "$BACKUP_DIR/telegram-bot-source.tar.gz"
git -C "$D" ls-files --others --exclude-standard -z |
  tar -C "$D" --null -T - -czf "$BACKUP_DIR/dashboard-untracked.tar.gz"
# SQLite database files are saved separately using their online backup API.
tar -C / --exclude='*.db' --exclude='*.db-*' \
  --exclude='*.sqlite' --exclude='*.sqlite-*' \
  --exclude='*.sqlite3' --exclude='*.sqlite3-*' \
  -czf "$BACKUP_DIR/user-files.tar.gz" \
  root/dashboard/Data root/telegram_bot/Data var/lib/npcore

BACKUP_DIR="$BACKUP_DIR" /usr/bin/python3 - <<'PY'
import os
from pathlib import Path
import sqlite3
from contextlib import closing
base = Path(os.environ["BACKUP_DIR"]) / "sqlite"
roots = [Path("/root/dashboard/Data"), Path("/root/telegram_bot/Data"), Path("/var/lib/npcore")]
count = 0
for root in roots:
    for src in root.rglob("*"):
        if not src.is_file() or src.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
            continue
        if "backups" in src.parts or "backup" in src.parts:
            continue
        with src.open("rb") as fh:
            if fh.read(16) != b"SQLite format 3\x00":
                from shutil import copy2
                dst = base / src.relative_to("/")
                dst.parent.mkdir(parents=True, exist_ok=True)
                copy2(src, dst)
                print("NON_SQLITE_DB_BACKUP_OK:", src)
                continue
        dst = base / src.relative_to("/")
        dst.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=30)) as source:
            with closing(sqlite3.connect(dst)) as target:
                source.backup(target, pages=256, sleep=0.1)
                outcome = target.execute("PRAGMA quick_check").fetchone()
                if outcome != ("ok",):
                    raise RuntimeError(f"SQLite snapshot invalid: {src}: {outcome}")
        print("DB_BACKUP_OK:", src)
        count += 1
if count == 0:
    raise RuntimeError("No SQLite snapshots created")
print("SQLite snapshots:", count)
PY

for archive in "$BACKUP_DIR"/*.tar.gz; do tar -tzf "$archive" >/dev/null; done
(cd "$BACKUP_DIR" && sha256sum *.tar.gz > SHA256SUMS && sha256sum -c SHA256SUMS)
echo "BACKUP_OK: $BACKUP_DIR"

say 'DEPLOY DASHBOARD'
git -C "$D" merge --ff-only "$TARGET"
changed=1
[[ $(git -C "$D" rev-parse HEAD) == "$TARGET" ]]
/usr/bin/python3 -m py_compile "$D/dashboard.py"
cd "$D"
timeout 180 node --test --test-concurrency=2 \
  test_today_shared_widget_boot.cjs test_currency_map.cjs \
  test_map_saved_places.cjs test_shared_widget.cjs \
  >"$BACKUP_DIR/post-merge-js-tests.log" 2>&1
bash "$SAFE" dashboard "$OLD"
[[ $(cat "$MARK") == "$TARGET" ]]
health

say 'HTTP AND SERVICE CHECKS'
for path in /miniapp /miniapp/version /miniapp/today-shared-widget.js /miniapp/voice-silence.js; do
  code=$(curl --noproxy '*' --silent --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:8081$path")
  [[ $code == 200 ]] || { echo "FAIL HTTP $code $path"; exit 1; }
  echo "PASS HTTP 200 $path"
done
systemctl is-active --quiet united_bot
systemctl is-active --quiet tg_userbot
systemctl is-active --quiet nginx
[[ $(git -C "$BOT" rev-parse HEAD) == "$BOT_OLD" ]]
echo "DEPLOY_OK: Dashboard=$TARGET"
echo "BACKUP=$BACKUP_DIR"
echo 'Telegram-bot process and repository unchanged.'
