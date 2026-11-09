#!/usr/bin/env bash
# НП: Проверяемое исправление фантомных черновиков ДР с автоматическим откатом.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH
umask 077

REPO=/root/dashboard
SAFE=/root/vps-infra/scripts/safe-deploy.sh
MARK=/var/lib/npcore/deployments/dashboard.sha
OLD=1b86756ec567c4cc90cd3e5e37dda43b70263a52
NEW=d5cef45a96cc10d3c9b6e8f0616b83360928552c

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
  node --check miniapp_workspace.js
  node --test test_birthday_phantom_drafts.cjs test_system_center_ui.cjs
  if [[ -d "$REPO/node_modules/jsdom" && -d "$REPO/node_modules/fake-indexeddb" ]]; then
    ln -s "$REPO/node_modules" "$tmp/code/node_modules"
    NP_WORKSPACE_FAST=1 node --test --test-name-pattern='birthday index zero|просмотр дня рождения' test_workspace.cjs
  else
    echo 'Полный тестовый браузер JSDOM не установлен; независимые тесты черновиков выполнены'
  fi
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

checkpoint=/var/lib/npcore/deployments/dashboard-before-birthday-drafts-20261109.sha
f=$(mktemp /var/lib/npcore/deployments/.dashboard-before-ui.XXXXXX)
printf '%s\n' "$OLD" > "$f"
mv -f "$f" "$checkpoint"

changed=0
echo '=== УСПЕХ: защита черновиков ДР установлена, Dashboard работает, точка отката сохранена ==='
