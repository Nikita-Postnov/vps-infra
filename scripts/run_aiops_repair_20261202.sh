#!/bin/bash
# One-time repair runner. Execute as a file, not as an inline systemd command.
set -Eeuo pipefail
umask 077
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
export SYSTEMD_PAGER=cat
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
patch="$root/repair_aiops_canary_20261202.py"
timers=()
cleanup() {
    local rc=$? timer
    trap - EXIT
    set +e
    for timer in "${timers[@]}"; do
        if ! systemctl start "$timer" || ! systemctl is-active --quiet "$timer"; then
            echo "RESTORE_FAILED=$timer" >&2
            rc=1
        fi
    done
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
test "$EUID" -eq 0
test -f "$patch"
exec 9>/run/lock/npcore-aiops-repair.lock
flock -n 9
for timer in ai_ops.timer rem_canary.timer; do
    if systemctl is-active --quiet "$timer"; then
        timers+=("$timer")
        systemctl stop "$timer"
    fi
done
for service in ai_ops.service rem_canary.service; do
    test "$(systemctl show "$service" -p ActiveState --value)" = inactive
done
curl --noproxy "" --socks5-hostname 127.0.0.1:1086 -fsS --max-time 15 -o /dev/null https://api.telegram.org
/usr/bin/python3 -I "$patch" /root/ai_ops --apply
systemctl start rem_canary.service
echo REPAIR_BODY_COMPLETE
