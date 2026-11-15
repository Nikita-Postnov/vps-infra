#!/usr/bin/env bash
# Постнов Никита
# Проверка сети в отдельном USER/NET/MOUNT/PID namespace; Browsec и службы NPCore не запускаются.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077

[ "$(id -u)" -eq 0 ] || { echo 'Требуется root' >&2; exit 2; }
for cmd in runuser unshare slirp4netns ip readlink mount curl ps; do
    command -v "$cmd" >/dev/null || { echo "Не найдена утилита: $cmd" >&2; exit 2; }
done
id npcore-browsec >/dev/null

base=/root/npcore-browsec-diagnostics
install -d -m 0700 "$base"
report=$(mktemp -d "$base/network-20261115-XXXXXXXX")
work=$(mktemp -d /var/tmp/npcore-browsec-preflight-XXXXXXXX)
chmod 711 "$work"
before=$(ip -4 route show default)
host_netns=$(readlink /proc/self/ns/net)
runner=''
slirp=''
cleanup() {
    local result=$?
    trap - EXIT INT TERM
    touch "$work/stop" 2>/dev/null || true
    if [ -n "$slirp" ]; then kill "$slirp" 2>/dev/null || true; wait "$slirp" 2>/dev/null || true; fi
    if [ -n "$runner" ]; then kill "$runner" 2>/dev/null || true; wait "$runner" 2>/dev/null || true; fi
    local after
    after=$(ip -4 route show default 2>/dev/null || true)
    echo "HOST_ROUTE_BEFORE=$before"
    echo "HOST_ROUTE_AFTER=$after"
    if [ "$before" = "$after" ]; then echo "HOST_ROUTE_UNCHANGED=YES"; else echo "HOST_ROUTE_UNCHANGED=NO"; result=1; fi
    echo "EXIT_CODE=$result"
    echo "REPORT_DIR=$report"
    if [[ "$work" == /var/tmp/npcore-browsec-preflight-* ]]; then rm -rf --one-file-system -- "$work"; fi
    exit "$result"
}
trap cleanup EXIT INT TERM

printf 'nameserver 10.0.2.3\n' > "$work/resolv.conf"
: > "$work/ns.pid"
cat > "$work/inside.sh" <<'INSIDE'
#!/usr/bin/env bash
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
work="$1"

echo "INSIDE_UID=$(id -u)"
echo "INSIDE_PID1=$(cat /proc/1/comm)"
echo "INSIDE_NETNS=$(readlink /proc/self/ns/net)"
for ((i=0;i<60;i++)); do
    [ ! -f "$work/stop" ] || exit 99
    [ -f "$work/start" ] && break
    sleep 0.2
done
[ -f "$work/start" ] || { echo 'SLIRP_START_TIMEOUT'; exit 1; }
for ((i=0;i<100;i++)); do
    [ ! -f "$work/stop" ] || exit 99
    [ -n "$(ip -4 route show default)" ] && break
    sleep 0.2
done
echo "INSIDE_ROUTES:"
ip -4 route show
if [ -z "$(ip -4 route show default)" ]; then echo 'NO_ISOLATED_DEFAULT_ROUTE'; exit 1; fi

# Постнов Никита
# Подмена DNS происходит только в новом mount namespace, не в сети сервера.
mount --make-rprivate /
if mount --bind "$work/resolv.conf" /etc/resolv.conf; then
    echo 'ISOLATED_DNS_BIND=YES'
else
    echo 'ISOLATED_DNS_BIND=NO'
fi

# Постнов Никита
# Проверяем доступ к публичному API без токенов, учётных данных и запуска Browsec.
http_code=$(curl --noproxy '*' -4 -sS -o /dev/null -w '%{http_code}' \
    --connect-timeout 6 --max-time 12 https://api.groq.com/openai/v1/models) || {
    echo 'ISOLATED_HTTPS=FAILED'
    exit 1
}
echo "ISOLATED_HTTPS_STATUS=$http_code"
[ "$http_code" != 000 ] || exit 1
echo 'ISOLATED_NETWORK_PASS=YES'
INSIDE
chown npcore-browsec:npcore-browsec "$work/resolv.conf" "$work/ns.pid" "$work/inside.sh"
chmod 600 "$work/resolv.conf" "$work/ns.pid"
chmod 700 "$work/inside.sh"

echo "REPORT_DIR=$report"
echo "HOST_NETNS=$host_netns"
echo "HOST_ROUTE=$before"
echo '=== START ISOLATED NETWORK NAMESPACE ==='
runuser -u npcore-browsec -- /bin/bash -c '
    printf "%s\n" "$BASHPID" > "$1/ns.pid"
    exec unshare --user --map-root-user --net --mount --pid --ipc --uts \
         --mount-proc --fork --kill-child /bin/bash "$1/inside.sh" "$1"
' bash "$work" > "$report/namespace.log" 2>&1 &
runner=$!

for ((i=0;i<60;i++)); do
    [ -s "$work/ns.pid" ] && break
    if ! kill -0 "$runner" 2>/dev/null; then break; fi
    sleep 0.2
done
if [ ! -s "$work/ns.pid" ]; then
    echo 'NAMESPACE_PID_NOT_WRITTEN'
    cat "$report/namespace.log"
    exit 1
fi
pid=$(cat "$work/ns.pid")
case "$pid" in ''|*[!0-9]*) echo "INVALID_PID=$pid"; exit 1;; esac
[ -e "/proc/$pid/ns/net" ] || { echo "NAMESPACE_PID_GONE=$pid"; cat "$report/namespace.log"; exit 1; }
target_netns=$(readlink "/proc/$pid/ns/net")
echo "TARGET_NETNS=$target_netns"
if [ "$target_netns" = "$host_netns" ]; then
    echo 'TARGET_NETNS_IS_HOST: refuse to start slirp4netns'
    cat "$report/namespace.log"
    exit 1
fi

echo '=== START SLIRP4NETNS FOR ISOLATED PID ==='
runuser -u npcore-browsec -- \
    slirp4netns --configure --disable-host-loopback "$pid" tap0 \
    > "$report/slirp.log" 2>&1 &
slirp=$!
touch "$work/start"

finished=no
for ((i=0;i<160;i++)); do
    state=$(ps -o stat= -p "$runner" 2>/dev/null | tr -d ' ' || true)
    if [ -z "$state" ] || [[ "$state" == Z* ]]; then
        finished=yes
        break
    fi
    sleep 0.25
done
if [ "$finished" != yes ]; then
    echo 'NETWORK_PREFLIGHT_TIMEOUT'
    tail -n 40 "$report/namespace.log" || true
    tail -n 30 "$report/slirp.log" || true
    exit 1
fi
status=0
wait "$runner" || status=$?
echo "NAMESPACE_EXIT=$status"
echo '=== NAMESPACE LOG ==='
tail -n 60 "$report/namespace.log" || true
echo '=== SLIRP LOG ==='
tail -n 40 "$report/slirp.log" || true
exit "$status"
