#!/usr/bin/env bash
# НП: Исправление генерации подарков с изолированными тестами и автоматическим откатом.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH
umask 077

REPO=/root/dashboard
SAFE=/root/vps-infra/scripts/safe-deploy.sh
MARK=/var/lib/npcore/deployments/dashboard.sha
OLD=fbbedb4a97604c08b36a24993d55e3a56f914a12
NEW=51d78823d88fb549a63be92344d26f50c55c32cf

[[ $(id -u) == 0 ]] || { echo 'ОШИБКА: требуется root' >&2; exit 1; }
exec 9>/run/lock/npcore-dashboard-deploy.lock
flock -n 9 || { echo 'ОШИБКА: другое обновление Dashboard уже выполняется' >&2; exit 1; }

health() {
  systemctl is-active --quiet dashboard &&
  [[ $(curl --noproxy '*' -sS -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8081/api/health 2>/dev/null || true) == 200 ]]
}
head_is() { [[ $(git -C "$REPO" rev-parse HEAD) == "$1" ]]; }
recorded() { [[ -f "$MARK" && $(cat "$MARK") == "$1" ]]; }

tmp=''
changed=0
finish() {
  local code=$?
  trap - EXIT
  if (( code != 0 && changed == 1 )); then
    set +e
    echo '=== ОШИБКА: восстановление Dashboard ===' >&2
    if head_is "$NEW"; then
      git -C "$REPO" reset --hard "$OLD"
      systemctl restart dashboard
    fi
    if head_is "$OLD" && health; then
      f=$(mktemp /var/lib/npcore/deployments/.dashboard-ui-restore.XXXXXX)
      printf '%s\n' "$OLD" > "$f"
      mv -f "$f" "$MARK"
      echo 'Предыдущая версия и HTTP 200 восстановлены' >&2
    else
      echo 'КРИТИЧНО: автоматическое восстановление не подтверждено' >&2
    fi
  fi
  if [[ -n $tmp ]]; then
    git -C "$REPO" worktree remove --force "$tmp/code" 2>/dev/null || true
    rmdir "$tmp" 2>/dev/null || true
  fi
  exit "$code"
}
trap finish EXIT

echo '=== ИСХОДНОЕ СОСТОЯНИЕ ==='
[[ $(git -C "$REPO" branch --show-current) == master ]]
git -C "$REPO" diff --quiet
git -C "$REPO" diff --cached --quiet
[[ -f "$SAFE" ]] && [[ -f "$MARK" ]]
health
if head_is "$NEW" && recorded "$NEW"; then
  echo 'УЖЕ УСТАНОВЛЕНО: обновление повторять не нужно'
  exit 0
fi
head_is "$OLD" && recorded "$OLD" || {
  echo 'ОШИБКА: неизвестная текущая версия или маркер. Ничего не изменено.' >&2
  exit 1
}

echo '=== ПОЛУЧЕНИЕ ВЕРСИИ ==='
git -C "$REPO" fetch origin master
[[ $(git -C "$REPO" rev-parse origin/master) == "$NEW" ]]
git -C "$REPO" merge-base --is-ancestor "$OLD" "$NEW"

echo '=== ИЗОЛИРОВАННЫЕ ТЕСТЫ ==='
tmp=$(mktemp -d /root/npcore-ui-check.XXXXXX)
git -C "$REPO" worktree add --detach "$tmp/code" "$NEW"
(
  cd "$tmp/code"
  # НП: Используем тот же Python, что установлен для /usr/local/bin/uvicorn.
  PY=/usr/local/bin/python3
  [[ -x "$PY" ]] || PY=/usr/bin/python3
  "$PY" -m py_compile dashboard.py test_birthday_gift_ai.py
  PYTHONPATH=. "$PY" -m unittest -v test_birthday_gift_ai
  PYTHONPATH=. "$PY" test_birthdays.py
  # НП: Независимые интерфейсные регрессии запускаются без сетевых запросов.
  node --test test_birthday_phantom_drafts.cjs test_vault_notes.cjs
  PYTHONPATH=. /usr/bin/python3 -m unittest discover -s tests -p 'test_system_center.py' -v
)
health

echo '=== ОБНОВЛЕНИЕ ==='
changed=1
git -C "$REPO" merge --ff-only "$NEW"
bash "$SAFE" dashboard "$OLD"
head_is "$NEW"
recorded "$NEW"
health

checkpoint=/var/lib/npcore/deployments/dashboard-before-gift-ai-fix-20261109.sha
f=$(mktemp /var/lib/npcore/deployments/.dashboard-before-ui.XXXXXX)
printf '%s\n' "$OLD" > "$f"
mv -f "$f" "$checkpoint"

changed=0
echo '=== УСПЕХ: генерация подарков исправлена, Dashboard работает, точка отката сохранена ==='
