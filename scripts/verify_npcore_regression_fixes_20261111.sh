#!/usr/bin/env bash
# NPCore: изолированная проверка исправлений регрессии без развёртывания.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077

DASH=/root/dashboard
BOT=/root/telegram_bot
DASH_HEAD=d15236e3097213288655a74ddaee3ede591b4691
TEST_HEAD=fc4ccef5ca0bc14647f228855e4a6c322e02cdff
BOT_HEAD=aba2c7a6e4ab351a6a271ee6e449117582e08f95
REPORT=/root/npcore-regression-reports/verify-fixes-20261111-v3
mkdir -p "$REPORT"
printf 'started_at=%s\n' "$(date -Is)" > "$REPORT/summary.txt"
temp=$(mktemp -d /root/npcore-verify.XXXXXX)
trap 'rm -rf "$temp"' EXIT
mkdir -p "$temp/dashboard" "$temp/telegram-bot" "$temp/home"

echo '=== ИСХОДНАЯ ВЕРСИЯ: БЕЗ ИЗМЕНЕНИЯ РАБОЧИХ ПАПОК ==='
for d in "$DASH" "$BOT"; do
  echo "$d $(git -C "$d" rev-parse HEAD)"
done

echo '=== ЗАГРУЗКА ПРОВЕРЯЕМЫХ ВЕТОК ==='
git -C "$DASH" fetch -q origin refs/heads/audit/repair-workspace-regression-tests-20261111
[[ $(git -C "$DASH" rev-parse FETCH_HEAD) == "$DASH_HEAD" ]]
git -C "$DASH" fetch -q origin refs/pull/75/head
[[ $(git -C "$DASH" rev-parse FETCH_HEAD) == "$TEST_HEAD" ]]
git -C "$BOT" fetch -q origin refs/pull/6/head
[[ $(git -C "$BOT" rev-parse FETCH_HEAD) == "$BOT_HEAD" ]]

echo '=== СБОРКА ИЗОЛИРОВАННЫХ КОПИЙ ==='
git -C "$DASH" archive "$DASH_HEAD" | tar -xf - -C "$temp/dashboard"
git -C "$BOT" archive "$BOT_HEAD" | tar -xf - -C "$temp/telegram-bot"

# PR75 меняет только три тестовых файла: объединяем фикстуры с кодом PR76
# в тестовой папке, не создавая дополнительных коммитов в мастер.
for file in test_shared_item_links.py test_quick_tabs.py test_checklist_isolation.py; do
  git -C "$DASH" show "$TEST_HEAD:$file" > "$temp/dashboard/$file"
done
ln -s "$temp/telegram-bot" "$temp/telegram_bot"
test -d "$DASH/node_modules/jsdom"
ln -s "$DASH/node_modules" "$temp/dashboard/node_modules"

PY=/usr/local/bin/python3
[[ -x "$PY" ]] || PY=/usr/bin/python3
NODE=$(command -v node)
export PATH=/usr/local/bin:/usr/bin:/bin
export HOME="$temp/home"
export TMPDIR="$temp"
export LANG=C.UTF-8
export LC_ALL=C.UTF-8
export PYTHONDONTWRITEBYTECODE=1
export PYTHONNOUSERSITE=1
export NODE_ENV=test
failures=0
checks=0
run_test() {
  local label="$1" limit="$2"
  shift 2
  checks=$((checks + 1))
  local file="$REPORT/$(printf '%02d' "$checks")-$label.log"
  echo
  echo "=== $label ==="
  local rc=0
  timeout --kill-after=5s "$limit"s "$@" > "$file" 2>&1 || rc=$?
  if (( rc )); then
    echo "FAIL $label (exit=$rc)" | tee -a "$REPORT/summary.txt"
    failures=$((failures + 1))
    tail -n 22 "$file"
  else
    echo "PASS $label" | tee -a "$REPORT/summary.txt"
    grep -E '^[0-9]+ passed|^[0-9]+ passed,|^# (tests|pass|fail)|^Ran [0-9]+ tests' "$file" | tail -n 4 || true
  fi
}
cd "$temp/dashboard"
export PYTHONPATH="$temp/dashboard:$temp/telegram-bot"
# Run every previously failing workspace scenario first, before the expensive full suite.
# A failing focused check stops the harness immediately and preserves its log.
run_test js_related_targeted 240 env NP_WORKSPACE_FAST=1 "$NODE" --test \
  --test-name-pattern='My Today screen|background refresh corrects|online Memes has|an opened image warms|slow image copying|first-click clipboard|video page previews|late video resolution|video file clipboard|video media is requested|online results are released|late feed responses|feed appends unique batches|personal settings merge|System owner badge|history safely previews' \
  test_workspace.cjs
if (( failures )); then
  echo "Targeted workspace tests failed; full regression deferred." | tee -a "$REPORT/summary.txt"
  exit 1
fi

run_test syntax_dashboard 30 "$PY" -m py_compile dashboard.py
run_test js_boot_widget 180 "$NODE" --test --test-concurrency=2 \
  test_today_shared_widget_boot.cjs test_shared_widget.cjs \
  test_shared_groups.cjs test_shared_link_actions.cjs
run_test js_map_fx 180 "$NODE" --test --test-concurrency=2 \
  test_map_saved_places.cjs test_map_place_unified_edit.cjs \
  test_tab_navigation_search.cjs test_currency_map.cjs
# The 195 workspace cases are DOM-heavy; their fixtures support a CSS-free mode.
run_test js_related 600 env NP_WORKSPACE_FAST=1 "$NODE" --test --test-concurrency=2 \
  test_shared_incremental.cjs test_today_cards_incremental.cjs \
  test_workspace.cjs test_memes_refresh.cjs
run_test python_auth_quick_voice 180 "$PY" -m pytest -q --tb=short \
  test_checklist_isolation.py::test_all_private_api_routes_reject_unsigned_requests \
  test_quick_tabs.py::test_voice_create_belongs_to_speaker
run_test python_shared_links 180 "$PY" -m pytest -q --tb=short \
  test_shared_item_links.py test_shared_link_automation.py
run_test python_shared_integration_fx 180 "$PY" -m pytest -q --tb=short \
  test_shared_widget_integration.py::test_two_users_widget_sync \
  test_fx.py::test_currency_and_map_interactions
original=$(sha256sum miniapp.html | awk '{print $1}')
run_test miniapp_asset_build 60 "$PY" build_miniapp_assets.py
actual=$(sha256sum miniapp.html | awk '{print $1}')
if [[ "$original" == "$actual" ]]; then
  echo "PASS miniapp_asset_idempotent" | tee -a "$REPORT/summary.txt"
else
  echo "FAIL miniapp_asset_idempotent" | tee -a "$REPORT/summary.txt"
  failures=$((failures + 1))
fi

cd "$temp/telegram-bot"
export PYTHONPATH="$temp/telegram-bot"
# Use the already installed Telegram bot test dependencies, not the system Python.
BOT_PY=''
for candidate in \
  "$BOT/.venv/bin/python" "$BOT/venv/bin/python" \
  "$BOT/.venv/bin/python3" "$BOT/venv/bin/python3" \
  /root/.venv/bin/python /root/venv/bin/python \
  /opt/telegram_bot/.venv/bin/python /opt/telegram_bot/venv/bin/python \
  /opt/telegram-bot/.venv/bin/python /opt/telegram-bot/venv/bin/python \
  /opt/npcore/.venv/bin/python /opt/npcore/venv/bin/python \
  "$PY"; do
  if [[ -x "$candidate" ]] && "$candidate" -c 'import pytest, telegram' >/dev/null 2>&1; then
    BOT_PY="$candidate"
    break
  fi
done
if [[ -n "$BOT_PY" ]]; then
  echo "Telegram test Python: $BOT_PY"
  run_test python_telegram_regression 180 "$BOT_PY" -m pytest -q --tb=short \
    test_delivery_retry_policy.py test_schema_fresh_db.py
else
  checks=$((checks + 1))
  failures=$((failures + 1))
  printf '%s\n' 'Missing Python with both pytest and python-telegram-bot installed' \
    > "$REPORT/$(printf '%02d' "$checks")-python_telegram_regression.log"
  echo 'FAIL python_telegram_regression (missing test dependencies)' | tee -a "$REPORT/summary.txt"
fi

echo
echo '=== ИТОГ ПРОВЕРКИ ==='
echo "Проверок: $checks; ошибок: $failures" | tee -a "$REPORT/summary.txt"
echo "Логи и отчёт: $REPORT"
echo "Изменений в работающем Dashboard и Telegram-боте нет."
if (( failures )); then exit 1; fi
