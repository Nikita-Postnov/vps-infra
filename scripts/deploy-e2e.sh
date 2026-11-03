#!/usr/bin/env bash
# Replace checker code only, between runs; preserve credentials and reports.
set -euo pipefail
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../ai_ops" && pwd)
target_dir=${NPCORE_E2E_DIR:-/root/ai_ops}
timer_was_active=0
systemctl is-active --quiet e2e_nightly.timer && timer_was_active=1
systemctl stop e2e_nightly.timer
staging_dir=''
restore_timer() {
  [ -z "$staging_dir" ] || rm -rf -- "$staging_dir"
  if [ "$timer_was_active" = 1 ]; then systemctl start e2e_nightly.timer; fi
}
trap restore_timer EXIT
service_state=$(systemctl show e2e_nightly.service --property=ActiveState --value)
if [[ "$service_state" =~ ^(active|activating|deactivating)$ ]] || pgrep -f '/root/ai_ops/(vk_e2e|e2e_nightly)[.]py' >/dev/null; then
  echo 'E2E сейчас выполняется. Дождись завершения и повтори обновление.' >&2
  exit 1
fi
mkdir -p -- "$target_dir"
exec 9>"$target_dir/e2e-run.lock"
flock -n 9 || { echo 'E2E занят; обновление не выполнено.' >&2; exit 1; }
staging_dir=$(mktemp -d "$target_dir/.e2e-deploy.XXXXXX")
install -m 644 "$source_dir/e2e_reporting.py" "$staging_dir/"
install -m 755 "$source_dir/vk_e2e.py" "$source_dir/e2e_nightly.py" "$staging_dir/"
python3 -m py_compile "$staging_dir/vk_e2e.py" "$staging_dir/e2e_reporting.py" "$staging_dir/e2e_nightly.py"
backup_dir=$(mktemp -d "$target_dir/e2e-code-backup.XXXXXX")
for name in vk_e2e.py e2e_reporting.py e2e_nightly.py; do
  if [ -f "$target_dir/$name" ]; then cp -p -- "$target_dir/$name" "$backup_dir/$name"; fi
done
mv -f -- "$staging_dir/e2e_reporting.py" "$target_dir/e2e_reporting.py"
mv -f -- "$staging_dir/vk_e2e.py" "$target_dir/vk_e2e.py"
mv -f -- "$staging_dir/e2e_nightly.py" "$target_dir/e2e_nightly.py"
echo "E2E обновлён. Предыдущий код: $backup_dir"
#НП: Сохранённый e2e_status.json относится к прежнему коду и не должен
#НП: оставаться единственным источником данных внешнего сторожа до завтра.
#НП: После окончания записи освобождаем lock перед запуском новой проверки.
flock -u 9
recheck="${NPCORE_E2E_VERIFY_AFTER_DEPLOY:-$timer_was_active}"
if [ "$recheck" = 1 ]; then
  if ! systemctl start --no-block e2e_nightly.service; then
    echo "E2E обновлён, но повторная проверка НЕ запущена: e2e_status.json пока прежний" >&2
    exit 1
  fi
  echo "Новая E2E-проверка запущена через systemd. e2e_status.json изменится после полного прогона."
  echo "Проверка результата: systemctl status e2e_nightly.service --no-pager; cat /root/ai_ops/e2e_status.json"
else
  echo "Автопроверка отключена; e2e_status.json пока хранит предыдущий результат."
fi
