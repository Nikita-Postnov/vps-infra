#!/usr/bin/env bash
# НП: Безопасное развёртывание редактирования адресов и координат сохранённых мест карты.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH
umask 077

REPO=/root/dashboard
SAFE=/root/vps-infra/scripts/safe-deploy.sh
MARK=/var/lib/npcore/deployments/dashboard.sha
OLD=bdfabdc4e932332b6312a24fcc7733d435878dc1
NEW=f89210b4c920b22b10307ff06b3f261cc8f55cae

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
  # НП: Проверяем Python-API без использования настоящих данных мест.
  PY=/usr/local/bin/python3
  [[ -x "$PY" ]] || PY=/usr/bin/python3
  "$PY" -m py_compile dashboard.py test_map_place_rename.py test_map_place_location.py
  PYTHONPATH=. "$PY" -m unittest -v test_map_place_rename test_map_place_location
  PYTHONPATH=. "$PY" test_birthdays.py
  # НП: Проверяем реальную разметку кнопок и клавиатурные действия через JSDOM.
  [[ -d "$REPO/node_modules/jsdom" ]] || {
    echo 'ОШИБКА: для UI-тестов нужен установленный JSDOM; рабочая версия не меняется' >&2
    exit 1
  }
  ln -s "$REPO/node_modules" "$tmp/code/node_modules"
  node - <<'NODE'
const fs = require('node:fs');
const html = fs.readFileSync('miniapp.html','utf8');
const start = html.indexOf('async function _placesLoad() {');
const end = html.indexOf('window.mapSave = async function (i) {', start);
if (start < 0 || end <= start) throw new Error('Не найдена секция сохранённых мест');
new Function(html.slice(start,end));
console.log('Карта: синтаксис JavaScript — OK');
NODE
  node --test test_map_saved_places.cjs test_map_live.cjs test_birthday_phantom_drafts.cjs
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

checkpoint=/var/lib/npcore/deployments/dashboard-before-map-place-address-20261110.sha
f=$(mktemp /var/lib/npcore/deployments/.dashboard-before-ui.XXXXXX)
printf '%s\n' "$OLD" > "$f"
mv -f "$f" "$checkpoint"

changed=0
echo '=== УСПЕХ: редактирование адресов сохранённых мест установлено, Dashboard работает, точка отката сохранена ==='
