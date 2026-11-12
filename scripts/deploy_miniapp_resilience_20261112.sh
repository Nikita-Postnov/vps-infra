#!/usr/bin/env bash
# NPCore MiniApp resilience release: verified regressions, backup, guarded fast-forward, health and rollback.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077

D=/root/dashboard
BOT=/root/telegram_bot
SAFE=/root/vps-infra/scripts/safe-deploy.sh
MARK=/var/lib/npcore/deployments/dashboard.sha
HEALTH=http://127.0.0.1:8081/api/health
OLD=82bf3315e388ee4ab34a0790ad6399a738d01678
TARGET=83694151f901f472d741e7c820a6ab80de8be043
BOT_OLD=5c234f748955d09570c9903836f97394ebccffcf
BACKUP_ROOT=/root/npcore-backups
REPORT=/root/npcore-regression-reports/miniapp-resilience-20261112-v5/summary.txt
TEST_UNIT=npcore-resilience-bounded-20261112-v5.service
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

say 'GATE: VERIFIED REGRESSION V5'
[[ -r "$REPORT" ]] || { echo 'Missing v5 report' >&2; exit 1; }
grep -qx 'STATE=PASS' "$REPORT"
grep -qx 'CHECKS=14 FAILURES=0' "$REPORT"
grep -qx "base=$OLD" "$REPORT"
grep -qx "candidate=$TARGET" "$REPORT"
for test in js_workspace_syntax js_diagnostics_syntax dashboard_python_syntax \
  resilience_9_tests focused_six_regressions workspace_complete \
  shared_related_js map_and_tabs_js shared_widgets_js \
  auth_and_voice_python shared_links_python shared_fx_python \
  miniapp_build_idempotence miniapp_asset_idempotence telegram_delivery_python; do
  grep -qx "PASS $test" "$REPORT"
done
[[ $(systemctl show "$TEST_UNIT" -p ExecMainStatus --value) == 0 ]]
[[ $(systemctl show "$TEST_UNIT" -p Result --value) == success ]]
if systemctl is-active --quiet "$TEST_UNIT"; then
  echo 'Final regression service is still closing; retry after it stops' >&2
  exit 1
fi
echo 'PASS: full v5 regression (all suites)'
say 'PRE-DEPLOY CHECKS'
[[ $(git -C "$D" branch --show-current) == master ]]
[[ $(git -C "$D" rev-parse HEAD) == "$OLD" ]]
[[ $(git -C "$BOT" rev-parse HEAD) == "$BOT_OLD" ]]
git -C "$D" diff --quiet
git -C "$D" diff --cached --quiet
[[ -r "$SAFE" && -f "$MARK" ]]
[[ $(git hash-object "$SAFE") == ae4fc58912497f044ebe2fc989e2c05b28a4ac0a ]]
[[ -f "$BOT/Data/reminders.db" && -d "$D/Data" ]]
systemctl is-active --quiet united_bot
systemctl is-active --quiet tg_userbot
systemctl is-active --quiet nginx
health
if [[ -f "$MARK" ]]; then
  marker_existed=1
  marker_before=$(cat "$MARK")
  if [[ "$marker_before" != "$OLD" ]]; then
    echo "ERROR: unexpected Dashboard deployment marker: $marker_before" >&2
    exit 1
  fi
fi
free_kb=$(df -Pk /root | awk 'NR==2 {print $4}')
(( free_kb >= 2097152 ))
echo "From=$OLD To=$TARGET FreeKiB=$free_kb"

say 'VERIFY REMOTE RELEASE'
git -C "$D" fetch -q origin refs/heads/master:refs/remotes/origin/master
[[ $(git -C "$D" rev-parse origin/master) == "$OLD" ]]
git -C "$D" fetch -q origin refs/heads/feature/miniapp-resilience-suite-20261112
[[ $(git -C "$D" rev-parse FETCH_HEAD) == "$TARGET" ]]
git -C "$D" merge-base --is-ancestor "$OLD" "$TARGET"
[[ -z $(git -C "$D" status --porcelain --untracked-files=no) ]]

say 'PRIVATE SOURCE AND USER-DATA BACKUP'
mkdir -p -m 700 "$BACKUP_ROOT"
BACKUP_DIR=$(mktemp -d "$BACKUP_ROOT/npcore-resilience-20261112-XXXXXX")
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
timeout 180 env NP_WORKSPACE_FAST=1 node --test --test-concurrency=1 \
  test_resilience.cjs test_map_saved_places.cjs test_tab_navigation_search.cjs \
  >"$BACKUP_DIR/post-merge-js-tests.log" 2>&1
bash "$SAFE" dashboard "$OLD"
[[ $(cat "$MARK") == "$TARGET" ]]
health

say 'HTTP AND SERVICE CHECKS'
for path in /miniapp /miniapp/version /miniapp/resilience.js /miniapp/records.js /miniapp/today-shared-widget.js; do
  code=$(curl --noproxy '*' --silent --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:8081$path")
  [[ $code == 200 ]] || { echo "FAIL HTTP $code $path"; exit 1; }
  echo "PASS HTTP 200 $path"
done
systemctl is-active --quiet united_bot
systemctl is-active --quiet tg_userbot
systemctl is-active --quiet nginx
[[ $(git -C "$BOT" rev-parse HEAD) == "$BOT_OLD" ]]
curl --noproxy '*' --fail --silent --show-error --max-time 10 \
  http://127.0.0.1:8081/miniapp/resilience.js > "$BACKUP_DIR/served-resilience.js"
[[ $(sha256sum "$BACKUP_DIR/served-resilience.js" | awk '{print $1}') == \
   $(sha256sum "$D/miniapp_resilience.js" | awk '{print $1}') ]]
[[ $(git -C "$D" rev-parse HEAD) == "$TARGET" ]]
[[ $(cat "$MARK") == "$TARGET" ]]
git -C "$D" diff --quiet
git -C "$D" diff --cached --quiet
printf 'DEPLOY_OK: Dashboard=%s\n' "$TARGET"
printf 'BACKUP=%s\n' "$BACKUP_DIR"
echo 'Telegram-bot process and repository unchanged.'
