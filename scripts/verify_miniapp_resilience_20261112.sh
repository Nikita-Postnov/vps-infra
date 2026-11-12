#!/usr/bin/env bash
# NPCore 2026-11-12: isolated MiniApp resilience regression. No production merge/deploy.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077
D=/root/dashboard
B=/root/telegram_bot
BASE=82bf3315e388ee4ab34a0790ad6399a738d01678
TARGET=1af570b9e2f65a525c8333070e0fc08f77d03827
BOT_HEAD=5c234f748955d09570c9903836f97394ebccffcf
REPORT=/root/npcore-regression-reports/miniapp-resilience-20261112-v1
mkdir -p "$REPORT"
printf 'started_at=%s\nfrom=%s\ntarget=%s\n' "$(date -Is)" "$BASE" "$TARGET" >"$REPORT/summary.txt"
[[ $(git -C "$D" rev-parse HEAD) == "$BASE" ]]
[[ $(cat /var/lib/npcore/deployments/dashboard.sha) == "$BASE" ]]
[[ $(git -C "$B" rev-parse HEAD) == "$BOT_HEAD" ]]
git -C "$D" diff --quiet
git -C "$D" diff --cached --quiet
for service in dashboard united_bot tg_userbot nginx; do systemctl is-active --quiet "$service"; done
[[ -d "$D/node_modules/jsdom" ]]
git -C "$D" fetch -q origin refs/heads/feature/miniapp-resilience-suite-20261112
[[ $(git -C "$D" rev-parse FETCH_HEAD) == "$TARGET" ]]
temp=$(mktemp -d /root/npcore-resilience-check.XXXXXX)
trap 'rm -rf -- "$temp"' EXIT
mkdir -p "$temp/dashboard" "$temp/telegram_bot"
git -C "$D" archive "$TARGET" | tar -xf - -C "$temp/dashboard"
git -C "$B" archive "$BOT_HEAD" | tar -xf - -C "$temp/telegram_bot"
ln -s "$D/node_modules" "$temp/dashboard/node_modules"
export PATH=/usr/local/bin:/usr/bin:/bin
export HOME="$temp"
export TMPDIR="$temp"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONNOUSERSITE=1
export PYTHONPATH="$temp/dashboard:$temp/telegram_bot:$temp"
export NODE_ENV=test
NODE=$(command -v node)
PY=/usr/local/bin/python3
[[ -x "$PY" ]] || PY=/usr/bin/python3
failures=0
checks=0
run() {
  local label="$1" limit="$2" rc=0
  shift 2
  checks=$((checks+1))
  local log="$REPORT/$(printf '%02d' "$checks")-$label.log"
  echo "=== $label ==="
  timeout --kill-after=10s "$limit"s "$@" >"$log" 2>&1 || rc=$?
  if (( rc )); then
    failures=$((failures+1))
    echo "FAIL $label exit=$rc" | tee -a "$REPORT/summary.txt"
    grep -n -A 18 -E '^not ok |^FAILED |^ERROR |^# fail ' "$log" | head -120 || true
    tail -n 25 "$log"
  else
    echo "PASS $label" | tee -a "$REPORT/summary.txt"
    grep -E '^# (tests|pass|fail) |^[0-9]+ passed|^Ran [0-9]+ tests' "$log" | tail -n 5 || true
  fi
}
cd "$temp/dashboard"
run js_syntax 30 "$NODE" --check miniapp_workspace.js
run js_diagnostics_syntax 30 "$NODE" --check miniapp_resilience.js
run python_syntax 30 "$PY" -m py_compile dashboard.py
run js_resilience_targeted 180 "$NODE" --test --test-concurrency=1 test_resilience.cjs
if (( failures )); then
  echo 'Targeted test failure: full regression deferred' | tee -a "$REPORT/summary.txt"
  echo "Проверок: $checks; ошибок: $failures" | tee -a "$REPORT/summary.txt"
  exit 1
fi
run js_workspace 720 env NP_WORKSPACE_FAST=1 "$NODE" --test --test-concurrency=2 \
  test_workspace.cjs test_memes_refresh.cjs test_today_cards_incremental.cjs \
  test_shared_incremental.cjs
run js_map_tabs 300 "$NODE" --test --test-concurrency=2 \
  test_map_saved_places.cjs test_map_place_unified_edit.cjs \
  test_tab_navigation_search.cjs test_currency_map.cjs
run js_shared_boot 300 "$NODE" --test --test-concurrency=2 \
  test_today_shared_widget_boot.cjs test_shared_widget.cjs \
  test_shared_groups.cjs test_shared_link_actions.cjs
run python_settings_and_auth 360 "$PY" -m pytest -q --tb=short \
  test_quick_tabs.py::test_voice_create_belongs_to_speaker \
  test_checklist_isolation.py::test_all_private_api_routes_reject_unsigned_requests \
  test_shared_widget_integration.py::test_two_users_widget_sync
run python_shared_links 360 "$PY" -m pytest -q --tb=short \
  test_shared_item_links.py test_shared_link_automation.py
run python_shared_fx 360 "$PY" -m pytest -q --tb=short \
  test_fx.py::test_currency_and_map_interactions
(
  cd "$temp/telegram_bot"
  export PYTHONPATH="$temp/telegram_bot"
  run telegram_delivery 180 "$PY" -m pytest -q --tb=short \
    test_delivery_retry_policy.py test_schema_fresh_db.py
)
original=$(sha256sum miniapp.html | awk '{print $1}')
run miniapp_asset_build 120 "$PY" build_miniapp_assets.py
new=$(sha256sum miniapp.html | awk '{print $1}')
if [[ "$original" == "$new" ]]; then
  echo 'PASS miniapp_asset_idempotent' | tee -a "$REPORT/summary.txt"
else
  failures=$((failures+1))
  echo 'FAIL miniapp_asset_idempotent' | tee -a "$REPORT/summary.txt"
fi
echo "Проверок: $checks; ошибок: $failures" | tee -a "$REPORT/summary.txt"
echo "Отчёт: $REPORT"
echo 'Production dashboard and bot were not deployed or restarted.'
(( failures == 0 ))
