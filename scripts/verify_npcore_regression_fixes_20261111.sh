#!/usr/bin/env bash
# NPCore: изолированная проверка исправлений регрессии без развёртывания.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077

DASH=/root/dashboard
BOT=/root/telegram_bot
DASH_HEAD=d2e1fa6d2358e0226c404954b5d0e9d6fc69d2a4
TEST_HEAD=fc4ccef5ca0bc14647f228855e4a6c322e02cdff
BOT_HEAD=aba2c7a6e4ab351a6a271ee6e449117582e08f95
REPORT=/root/npcore-regression-reports/verify-fixes-20261111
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
git -C "$DASH" fetch -q origin refs/pull/76/head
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
run_test syntax_dashboard 30 "$PY" -m py_compile dashboard.py
run_test js_boot_widget 180 "$NODE" --test --test-concurrency=2 \
  test_today_shared_widget_boot.cjs test_shared_widget.cjs \
  test_shared_groups.cjs test_shared_link_actions.cjs
run_test js_map_fx 180 "$NODE" --test --test-concurrency=2 \
  test_map_saved_places.cjs test_map_place_unified_edit.cjs \
  test_tab_navigation_search.cjs test_currency_map.cjs
run_test js_related 180 "$NODE" --test --test-concurrency=2 \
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
run_test python_telegram_regression 180 "$PY" -m pytest -q --tb=short \
  test_delivery_retry_policy.py test_schema_fresh_db.py

echo
echo '=== ИТОГ ПРОВЕРКИ ==='
echo "Проверок: $checks; ошибок: $failures" | tee -a "$REPORT/summary.txt"
echo "Логи и отчёт: $REPORT"
echo "Изменений в работающем Dashboard и Telegram-боте нет."
if (( failures )); then exit 1; fi
