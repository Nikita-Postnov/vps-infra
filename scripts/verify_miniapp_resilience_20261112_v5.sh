#!/usr/bin/env bash
# NPCore: bounded full regression; worktrees and production data remain unchanged.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077

D=/root/dashboard
BOT=/root/telegram_bot
BASE=82bf3315e388ee4ab34a0790ad6399a738d01678
TARGET=83694151f901f472d741e7c820a6ab80de8be043
BOT_SHA=5c234f748955d09570c9903836f97394ebccffcf
REPORT=/root/npcore-regression-reports/miniapp-resilience-20261112-v5

exec 9>/run/lock/npcore-resilience-v5.lock
flock -n 9
[[ $(id -u) == 0 ]]
[[ ! -f "$REPORT/summary.txt" ]] || {
  echo "Existing test report: $REPORT/summary.txt"
  exit 4
}
mkdir -p -m 700 "$REPORT"
printf 'STATE=RUNNING\nstarted=%s\nbase=%s\ncandidate=%s\n' \
  "$(date -Is)" "$BASE" "$TARGET" >"$REPORT/summary.txt"
failures=0
checks=0
temp=''
on_exit() {
  local rc=$?
  trap - EXIT
  if [[ -n "$temp" ]]; then
    rm -rf -- "$temp"
  fi
  if (( rc != 0 )); then
    printf 'STATE=FAILED_OR_INTERRUPTED\nexit_code=%s\n' "$rc" >>"$REPORT/summary.txt"
  fi
  exit "$rc"
}
trap on_exit EXIT

echo '=== WAIT FOR PRIOR BOUNDED TEST SERVICE TO FINISH ==='
previous=npcore-resilience-bounded-20261112-v4.service
for attempt in $(seq 1 300); do
  if ! systemctl is-active --quiet "$previous"; then break; fi
  sleep 10
done
if systemctl is-active --quiet "$previous"; then
  echo 'Previous regression is still running; avoiding competing CPU/memory usage.'
  exit 6
fi
echo '=== READ-ONLY PRODUCTION PREFLIGHT ==='
[[ $(git -C "$D" rev-parse HEAD) == "$BASE" ]]
[[ $(cat /var/lib/npcore/deployments/dashboard.sha) == "$BASE" ]]
[[ $(git -C "$BOT" rev-parse HEAD) == "$BOT_SHA" ]]
git -C "$D" diff --quiet
git -C "$D" diff --cached --quiet
git -C "$BOT" diff --quiet
git -C "$BOT" diff --cached --quiet
for service in dashboard united_bot tg_userbot nginx; do
  systemctl is-active --quiet "$service"
done
[[ -d "$D/node_modules/jsdom" ]]
available=$(awk '/MemAvailable:/ {print $2}' /proc/meminfo)
(( available >= 650000 )) || {
  echo "Insufficient memory to run even a cgroup-limited regression: $available KiB"
  exit 5
}
df -Pk /root | awk 'NR==2 {if ($4 < 1048576) exit 1}'
printf 'mem_available_kib=%s\n' "$available" >> "$REPORT/summary.txt"
echo '=== FETCH PINNED CANDIDATE ==='
git -C "$D" fetch -q origin refs/heads/feature/miniapp-resilience-suite-20261112
[[ $(git -C "$D" rev-parse FETCH_HEAD) == "$TARGET" ]]
git -C "$D" merge-base --is-ancestor "$BASE" "$TARGET"

temp=$(mktemp -d /root/npcore-regression-v3.XXXXXX)
mkdir -p "$temp/dashboard" "$temp/telegram-bot" "$temp/home"
git -C "$D" archive "$TARGET" | tar -xf - -C "$temp/dashboard"
git -C "$BOT" archive "$BOT_SHA" | tar -xf - -C "$temp/telegram-bot"
ln -s "$temp/telegram-bot" "$temp/telegram_bot"
ln -s "$D/node_modules" "$temp/dashboard/node_modules"

export HOME="$temp/home"
export TMPDIR="$temp"
export PATH=/usr/local/bin:/usr/bin:/bin
export LANG=C.UTF-8 LC_ALL=C.UTF-8
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
export NODE_ENV=test
export NODE_OPTIONS=--max-old-space-size=512
export PYTHONPATH="$temp/dashboard:$temp/telegram-bot"
PY=/usr/local/bin/python3
[[ -x "$PY" ]] || PY=/usr/bin/python3
NODE=$(command -v node)

run() {
  local label=$1 seconds=$2 rc=0
  shift 2
  checks=$((checks+1))
  local logfile="$REPORT/$(printf '%02d' "$checks")-$label.log"
  echo
  echo "=== $label ==="
  # The systemd unit also enforces CPU, memory, swap and task limits.
  timeout --kill-after=8s "$seconds"s nice -n 12 ionice -c 3 "$@" >"$logfile" 2>&1 || rc=$?
  if ((rc)); then
    failures=$((failures+1))
    printf 'FAIL %-34s exit=%s\n' "$label" "$rc" | tee -a "$REPORT/summary.txt"
    grep -n -A 12 -E '^not ok |^FAILED |^ERROR |^# fail ' "$logfile" | head -70 || true
    tail -n 15 "$logfile"
  else
    printf 'PASS %s\n' "$label" | tee -a "$REPORT/summary.txt"
    grep -E '^# (tests|pass|fail) |^[0-9]+ passed|^Ran [0-9]+ tests' "$logfile" | tail -n 5 || true
  fi
}

cd "$temp/dashboard"
run js_workspace_syntax 25 "$NODE" --check miniapp_workspace.js
run js_diagnostics_syntax 25 "$NODE" --check miniapp_resilience.js
run dashboard_python_syntax 25 "$PY" -m py_compile dashboard.py
run resilience_9_tests 120 "$NODE" --test --test-concurrency=1 test_resilience.cjs
run focused_six_regressions 240 env NP_WORKSPACE_FAST=1 "$NODE" --test --test-concurrency=1 \
  --test-name-pattern='training timeout also covers a stalled response body|background refresh preserves a newer scroll|background refresh corrects a passive layout|overlapping foreground sync requests|a changed server record needs explicit restoration|online results are released when leaving the tab' \
  test_workspace.cjs
if (( failures )); then
  echo "Focused tests failed; heavier regression cancelled." | tee -a "$REPORT/summary.txt"
  echo "CHECKS=$checks FAILURES=$failures" | tee -a "$REPORT/summary.txt"
  exit 1
fi

# Keep each DOM-heavy test file in a separate Node process.
run workspace_complete 2400 env NP_WORKSPACE_FAST=1 "$NODE" \
  --test --test-concurrency=1 test_workspace.cjs
run shared_related_js 240 env NP_WORKSPACE_FAST=1 "$NODE" \
  --test --test-concurrency=1 test_shared_incremental.cjs \
  test_today_cards_incremental.cjs test_memes_refresh.cjs
run map_and_tabs_js 240 "$NODE" --test --test-concurrency=1 \
  test_map_saved_places.cjs test_map_place_unified_edit.cjs \
  test_tab_navigation_search.cjs test_currency_map.cjs
run shared_widgets_js 240 "$NODE" --test --test-concurrency=1 \
  test_today_shared_widget_boot.cjs test_shared_widget.cjs \
  test_shared_groups.cjs test_shared_link_actions.cjs
run auth_and_voice_python 180 "$PY" -m pytest -q --tb=short \
  test_checklist_isolation.py::test_all_private_api_routes_reject_unsigned_requests \
  test_quick_tabs.py::test_voice_create_belongs_to_speaker
run shared_links_python 180 "$PY" -m pytest -q --tb=short \
  test_shared_item_links.py test_shared_link_automation.py
run shared_fx_python 180 "$PY" -m pytest -q --tb=short \
  test_shared_widget_integration.py::test_two_users_widget_sync \
  test_fx.py::test_currency_and_map_interactions

original=$(sha256sum miniapp.html | awk '{print $1}')
run miniapp_build_idempotence 90 "$PY" build_miniapp_assets.py
actual=$(sha256sum miniapp.html | awk '{print $1}')
if [[ "$original" == "$actual" ]]; then
  echo 'PASS miniapp_asset_idempotence' | tee -a "$REPORT/summary.txt"
else
  failures=$((failures+1))
  echo 'FAIL miniapp_asset_idempotence' | tee -a "$REPORT/summary.txt"
fi

cd "$temp/telegram-bot"
export PYTHONPATH="$temp/telegram-bot"
BOT_PY=''
for candidate in \
  "$BOT/.venv/bin/python" "$BOT/venv/bin/python" \
  "$BOT/.venv/bin/python3" "$BOT/venv/bin/python3" \
  /root/.venv/bin/python /root/venv/bin/python \
  /opt/telegram_bot/.venv/bin/python /opt/telegram_bot/venv/bin/python \
  /opt/telegram-bot/.venv/bin/python /opt/telegram-bot/venv/bin/python \
  /opt/npcore/.venv/bin/python /opt/npcore/venv/bin/python \
  "$PY"; do
  if [[ -x "$candidate" ]] &&
     "$candidate" -c 'import pytest, telegram' >/dev/null 2>&1; then
    BOT_PY="$candidate"
    break
  fi
done
if [[ -n "$BOT_PY" ]]; then
  run telegram_delivery_python 240 "$BOT_PY" -m pytest -q --tb=short \
    test_delivery_retry_policy.py test_schema_fresh_db.py
else
  checks=$((checks+1))
  failures=$((failures+1))
  echo 'FAIL telegram_delivery_python (pytest+telegram environment missing)' | tee -a "$REPORT/summary.txt"
fi

echo
echo "=== RESULT ==="
echo "CHECKS=$checks FAILURES=$failures" | tee -a "$REPORT/summary.txt"
printf 'finished=%s\n' "$(date -Is)" | tee -a "$REPORT/summary.txt"
if (( failures )); then
  echo 'STATE=COMPLETED_WITH_FAILURES' | tee -a "$REPORT/summary.txt"
  exit 1
fi
echo 'STATE=PASS' | tee -a "$REPORT/summary.txt"
echo "REPORT=$REPORT"
echo 'Production files and services were not changed.'
