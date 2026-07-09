#!/bin/bash
# Pre-push smoke-тесты: TG и VK независимо гейтят свои пуши.
SMOKE_OK=1
echo "=== SMOKE TG (pre-push) ==="
if /root/telegram_bot/venv/bin/python /root/telegram_bot/smoke_test.py; then
  echo "✅  TG smoke OK"
  # --- regress tests (pytest) in the same TG gate ---
  echo "=== PYTEST TG (pre-push) ==="
  if cd /root/telegram_bot && /root/telegram_bot/venv/bin/python -m pytest -q --tb=short; then
    echo "TG pytest OK"
    if /root/telegram_bot/venv/bin/python /root/telegram_bot/help_coverage.py; then
      echo "✅   help coverage OK"
    else
      echo "🚫 help coverage FAILED — есть недокументированные команды"; SMOKE_OK=0
    fi
  else
    SMOKE_OK=0
    echo "TG PYTEST FAILED - telegram_bot NOT pushed (fix tests and retry)"
  fi
else
  SMOKE_OK=0
  echo "❌  TG SMOKE FAILED — telegram_bot НЕ будет запушен (почини и повтори)"
fi
echo ""

VK_OK=1
if /root/vk_bot/venv/bin/python /root/vk_bot/smoke_vk.py; then
  echo "✅  VK smoke OK"
  echo "=== PYTEST VK (pre-push) ==="
  if cd /root/vk_bot && /root/vk_bot/venv/bin/python -m pytest -q; then
    echo "✅  VK pytest OK"
  else
    VK_OK=0
    echo "❌  VK PYTEST FAILED — vk_bot НЕ будет запушен (почини и повтори)"
  fi
else
  VK_OK=0
  echo "❌  VK SMOKE FAILED — vk_bot НЕ будет запушен (почини и повтори)"
fi
echo ""

for d in ~/telegram_bot ~/vk_bot /var/www/nprunner; do
  if [ "$d" = "$HOME/telegram_bot" ] && [ "$SMOKE_OK" -eq 0 ]; then
    echo "=== $d === ⏭ ПРОПУЩЕН (TG smoke failed)"
    continue
  fi
  if [ "$d" = "$HOME/vk_bot" ] && [ "$VK_OK" -eq 0 ]; then
    echo "=== $d === ⏭ ПРОПУЩЕН (VK smoke failed)"
    continue
  fi
  echo "=== $d ==="
  cd "$d" || continue
  git add -A
  if ! python3 /root/vps-infra/scripts/secret_scan.py; then
    echo "=== $d === 🚫 ПРОПУЩЕН (secret scan)"; cd - >/dev/null; continue
  fi
  git commit -m "$(date +%Y-%m-%d)" 2>/dev/null  # OK если нечего коммитить
  git push origin master
done

echo ""
# Дамп справки /help в help.json (для вкладки Команды в Mini App) — актуализация при каждом деплое
cd /root/telegram_bot && ./venv/bin/python3 -c "import bot_commands, json; json.dump(bot_commands._build_help_pages(), open('Data/help.json','w'), ensure_ascii=False, indent=2)" 2>/dev/null && echo "help.json обновлён" || echo "help.json dump failed (не критично)"

echo "=== SMOKE DASHBOARD (pre-push) ==="
DASH_OK=1
if cd /root/dashboard && python3 -m pytest -q >/dev/null 2>&1; then
  if bash /root/vps-infra/scripts/js_check.sh /root/dashboard/miniapp.html >/dev/null 2>&1; then
    echo "DASHBOARD OK (pytest + js-check)"
  else
    DASH_OK=0
    echo "DASHBOARD FAILED - miniapp JS синтаксис (fix and retry)"
  fi
else
  DASH_OK=0
  echo "DASHBOARD FAILED - pytest (fix tests and retry)"
fi
echo ""
echo "=== /root/dashboard ==="
if [ "$DASH_OK" -eq 0 ]; then
  echo "SKIPPED (dashboard pytest failed)"
else
  cd /root/dashboard || true
  if [ -n "$(git status --porcelain)" ]; then
    git add -A
    git commit -m "dashboard $(date +%Y-%m-%d)" 2>/dev/null
  fi
  if git remote | grep -q origin; then
    git push origin master
  else
    echo "(нет remote — только локальный коммит)"
  fi
fi
echo ""
echo "=== /root/vps-infra ==="
if [ "$DASH_OK" -eq 0 ]; then
  echo "SKIPPED (DASHBOARD smoke failed)"
  exit 1
fi
if [ -x /root/vps-infra/infra_collect.sh ]; then
  bash /root/vps-infra/infra_collect.sh >/dev/null 2>&1  # пересобрать копии (маскирует секреты)
  cd /root/vps-infra || true
  if [ -n "$(git status --porcelain)" ]; then
    git add -A
    if ! python3 /root/vps-infra/scripts/secret_scan.py; then
      echo "🚫 vps-infra ПРОПУЩЕН (secret scan)"; exit 1
    fi
    git commit -m "infra sync $(date +%Y-%m-%d)" 2>/dev/null
  fi
  git push origin master  # пушит и уже-сделанные коммиты
else
  echo "infra_collect.sh не найден — пропуск"
fi
if [ "$SMOKE_OK" -eq 0 ] || [ "$VK_OK" -eq 0 ]; then
  echo ""
  [ "$SMOKE_OK" -eq 0 ] && echo "⚠️ telegram_bot пропущен из-за smoke. Запусти /smoke для деталей."
  [ "$VK_OK" -eq 0 ] && echo "⚠️ vk_bot пропущен из-за smoke. Запусти: /root/vk_bot/venv/bin/python /root/vk_bot/smoke_vk.py"
fi
exit 0
