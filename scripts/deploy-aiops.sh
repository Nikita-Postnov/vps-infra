#!/usr/bin/env bash
# Install code only. Live config, incident state and reports remain in place.
set -euo pipefail
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../ai_ops" && pwd)
target_dir=${NPCORE_AIOPS_DIR:-/root/ai_ops}
timer_was_active=0
systemctl is-active --quiet ai_ops.timer && timer_was_active=1
systemctl stop ai_ops.timer
staging_dir=''
restore_timer() {
  [ -z "$staging_dir" ] || rm -rf -- "$staging_dir"
  if [ "$timer_was_active" = 1 ]; then systemctl start ai_ops.timer; fi
}
trap restore_timer EXIT
service_state=$(systemctl show ai_ops.service --property=ActiveState --value)
if [[ "$service_state" =~ ^(active|activating|deactivating)$ ]] || pgrep -f '/root/ai_ops/ai_ops[.]py' >/dev/null; then
  echo 'AI-Ops сейчас выполняет проверку. Дождись её завершения и повтори эту команду.' >&2
  exit 1
fi
mkdir -p -- "$target_dir"
exec 9>"$target_dir/run.lock"
flock -n 9 || { echo 'AI-Ops сейчас занят; обновление не выполнено.' >&2; exit 1; }
staging_dir=$(mktemp -d "$target_dir/.deploy.XXXXXX")
install -m 644 "$source_dir/ai_ops.py" "$source_dir/network_checks.py" "$source_dir/runtime_checks.py" "$staging_dir/"
python3 -m py_compile "$staging_dir/ai_ops.py" "$staging_dir/network_checks.py" "$staging_dir/runtime_checks.py"
backup_dir=$(mktemp -d "$target_dir/code-backup.XXXXXX")
for name in ai_ops.py network_checks.py runtime_checks.py; do
  if [ -f "$target_dir/$name" ]; then cp -p -- "$target_dir/$name" "$backup_dir/$name"; fi
done
# The timer is stopped and the shared lock is held through all replacements.
mv -f -- "$staging_dir/network_checks.py" "$target_dir/network_checks.py"
mv -f -- "$staging_dir/runtime_checks.py" "$target_dir/runtime_checks.py"
mv -f -- "$staging_dir/ai_ops.py" "$target_dir/ai_ops.py"
echo "AI-Ops обновлён. Предыдущий код: $backup_dir"
