#!/usr/bin/env bash
# НП: Единый редактор сохранённых мест и три действия на вкладке «Карта».
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH
umask 077

REPO=/root/dashboard
SAFE=/root/vps-infra/scripts/safe-deploy.sh
MARK=/var/lib/npcore/deployments/dashboard.sha
OLD=b4eceecf4eb530a04bb209e6a9ceee9cf7282f41
NEW=6d5c4f191c7542aaa9a8d1c4a95f81f39dbc6c40

[[ $(id -u) == 0 ]] || { echo 'ОШИБКА: требуется root' >&2; exit 1; }
exec 9>/run/lock/npcore-dashboard-deploy.lock
flock -n 9 || { echo 'ОШИБКА: выполняется другое обновление Dashboard' >&2; exit 1; }

health() {
  systemctl is-active --quiet dashboard &&
  [[ $(curl --noproxy '*' -sS -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8081/api/health 2>/dev/null || true) == 200 ]]
}
head_is() { [[ $(git -C "$REPO" rev-parse HEAD) == "$1" ]]; }
recorded() { [[ -f "$MARK" && $(cat "$MARK") == "$1" ]]; }
save_mark() {
  local f
  f=$(mktemp /var/lib/npcore/deployments/.dashboard-memes.XXXXXX)
  printf '%s\n' "$1" > "$f"
  chmod 644 "$f"
  mv -f "$f" "$MARK"
}

tmp=''
changed=0
finish() {
  local rc=$?
  trap - EXIT
  if (( rc != 0 && changed == 1 )); then
    set +e
    echo '=== ОТКАТ ПРИ ОШИБКЕ ===' >&2
    if head_is "$NEW"; then
      git -C "$REPO" reset --hard "$OLD"
      systemctl restart dashboard
      for _ in $(seq 1 15); do health && break; sleep 2; done
    fi
    if head_is "$OLD" && health; then
      save_mark "$OLD"
      echo 'Предыдущая версия восстановлена, HTTP 200 подтверждён' >&2
    else
      echo 'КРИТИЧНО: откат и здоровье Dashboard требуют проверки' >&2
    fi
  fi
  if [[ -n "$tmp" ]]; then
    git -C "$REPO" worktree remove --force "$tmp/code" 2>/dev/null || true
    rmdir "$tmp" 2>/dev/null || true
  fi
  exit "$rc"
}
trap finish EXIT

echo '=== СОСТОЯНИЕ ==='
[[ $(git -C "$REPO" branch --show-current) == master ]]
git -C "$REPO" diff --quiet
git -C "$REPO" diff --cached --quiet
[[ -f "$SAFE" && -f "$MARK" ]]
health
if head_is "$NEW" && recorded "$NEW"; then
  echo 'УЖЕ УСТАНОВЛЕНО'
  exit 0
fi
head_is "$OLD" && recorded "$OLD" || {
  echo 'ОШИБКА: текущая версия или маркер отличаются от ожидаемых; изменений нет' >&2
  exit 1
}
echo '=== ПОЛУЧЕНИЕ КОДА ==='
git -C "$REPO" fetch origin master
[[ $(git -C "$REPO" rev-parse origin/master) == "$NEW" ]]
git -C "$REPO" merge-base --is-ancestor "$OLD" "$NEW"

echo '=== ТЕСТИРОВАНИЕ В ОТДЕЛЬНОЙ КОПИИ ==='
tmp=$(mktemp -d /root/npcore-memes-check.XXXXXX)
git -C "$REPO" worktree add --detach "$tmp/code" "$NEW"
(
  cd "$tmp/code"
  PY=/usr/local/bin/python3
  [[ -x "$PY" ]] || PY=/usr/bin/python3
  "$PY" -m py_compile meme_search.py meme_feed.py dashboard.py
  PYTHONPATH=. "$PY" -m pytest -q test_meme_search.py test_meme_kind_filter.py test_meme_feed.py
  PYTHONPATH=. "$PY" -m unittest -q test_map_place_rename test_map_place_location test_map_place_unified_edit
  [[ -d "$REPO/node_modules/jsdom" ]] || {
    echo 'ОШИБКА: jsdom отсутствует; изменения не устанавливаются' >&2
    exit 1
  }
  ln -s "$REPO/node_modules" "$tmp/code/node_modules"
  node --check miniapp_records.js
  node --test test_map_place_unified_edit.cjs test_tab_navigation_search.cjs test_memes_incremental.cjs test_memes_refresh.cjs test_memes_error_retention.cjs
  "$PY" build_miniapp_assets.py
  git diff --exit-code -- miniapp.html
)
health

echo '=== УСТАНОВКА ==='
changed=1
git -C "$REPO" merge --ff-only "$NEW"
bash "$SAFE" dashboard "$OLD"
head_is "$NEW" && recorded "$NEW" && health
[[ $(curl --noproxy '*' -sS -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8081/api/memes/intro-image 2>/dev/null || true) == 200 ]]
changed=0
echo '=== УСПЕХ: единое редактирование карты установлено, Dashboard работает, Git и маркер согласованы ==='
