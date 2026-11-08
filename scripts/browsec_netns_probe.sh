#!/usr/bin/env bash
# НП: Проверка пользовательского NETNS с slirp4netns. Browsec не запускается.
set -Eeuo pipefail
unset LD_PRELOAD
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

if [ "$(id -u)" -ne 0 ]; then
    echo 'ОШИБКА: запускать от root, тестовые процессы будут запущены от npcore-browsec' >&2
    exit 1
fi
for tool in runuser unshare slirp4netns ip curl mount; do
    command -v "$tool" >/dev/null || { echo "Нет утилиты: $tool" >&2; exit 2; }
done
id npcore-browsec >/dev/null

base_route=$(ip -4 route show default)
work=$(mktemp -d /tmp/npcore-browsec-netprobe.XXXXXXXX)
chmod 711 "$work"
ns_runner=''
slirp_runner=''

cleanup() {
    touch "$work/stop" 2>/dev/null || true
    if [ -n "$slirp_runner" ]; then
        kill "$slirp_runner" 2>/dev/null || true
    fi
    if [ -n "$ns_runner" ]; then
        kill "$ns_runner" 2>/dev/null || true
    fi
    [ -z "$slirp_runner" ] || wait "$slirp_runner" 2>/dev/null || true
    [ -z "$ns_runner" ] || wait "$ns_runner" 2>/dev/null || true
    if [ -d "$work" ] && [[ "$work" == /tmp/npcore-browsec-netprobe.* ]]; then
        rm -rf --one-file-system -- "$work"
    fi
    echo '=== МАРШРУТ ХОСТА ПОСЛЕ ПРОВЕРКИ ==='
    ip -4 route show default
    if [ "$base_route" = "$(ip -4 route show default)" ]; then
        echo 'OK: основной маршрут не изменился'
    else
        echo 'ВНИМАНИЕ: маршрут хоста отличается!'
    fi
}
trap cleanup EXIT

printf 'nameserver 10.0.2.3\n' > "$work/resolv.conf"
: > "$work/ns.pid"
cat > "$work/child.sh" <<'CHILD'
#!/usr/bin/env bash
set -Eeuo pipefail
unset LD_PRELOAD
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
work=$1
printf '%s\n' "$$" > "$work/ns.pid"
for ((i=0;i<100;i++)); do
    if [ -e "$work/start" ]; then break; fi
    if [ -e "$work/stop" ]; then exit 1; fi
    sleep 0.1
done
if [ ! -e "$work/start" ]; then echo 'Таймаут ожидания запуска slirp4netns'; exit 1; fi
for ((i=0;i<100;i++)); do
    if ip link show tap0 >/dev/null 2>&1 && ip -4 route show default | grep -q '^default '; then
        break
    fi
    sleep 0.1
done

echo '=== ИНТЕРФЕЙСЫ ВНУТРИ NETNS ==='
ip -br link
echo '=== МАРШРУТЫ ВНУТРИ NETNS ==='
ip -4 route show
if ! ip link show tap0 >/dev/null 2>&1; then
    echo 'ОШИБКА: tap0 не создан' >&2
    exit 1
fi
if ! mount --bind "$work/resolv.conf" /etc/resolv.conf; then
    echo 'ОШИБКА: не удалось изолированно установить DNS' >&2
    exit 1
fi
echo '=== ИНТЕРНЕТ ВНУТРИ NETNS (без Browsec и без API-ключей) ==='
env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/var/lib/npcore-browsec \
    /usr/bin/curl --ipv4 --noproxy '*' --silent --show-error \
    --connect-timeout 8 --max-time 18 \
    --output /dev/null --write-out 'HTTPS example.com: %{http_code}\n' \
    https://example.com/
CHILD
chown npcore-browsec:npcore-browsec "$work/resolv.conf" "$work/child.sh" "$work/ns.pid"
chmod 600 "$work/resolv.conf" "$work/ns.pid"
chmod 700 "$work/child.sh"

echo '=== МАРШРУТ ХОСТА ДО ПРОВЕРКИ ==='
printf '%s\n' "$base_route"
echo '=== ЗАПУСК ОДНОРАЗОВОГО NETNS ==='
runuser -u npcore-browsec -- unshare --user --map-root-user --net --mount --fork \
    /bin/bash "$work/child.sh" "$work" > "$work/probe.log" 2>&1 &
ns_runner=$!
for ((i=0;i<100;i++)); do
    [ -s "$work/ns.pid" ] && break
    kill -0 "$ns_runner" 2>/dev/null || break
    sleep 0.1
done
if [ ! -s "$work/ns.pid" ]; then
    cat "$work/probe.log"
    echo 'ОШИБКА: не удалось создать NETNS' >&2
    exit 1
fi
ns_pid=$(cat "$work/ns.pid")
case "$ns_pid" in ''|*[!0-9]*) echo 'ОШИБКА: недопустимый PID'; exit 1;; esac

echo '=== ПОДКЛЮЧЕНИЕ USERMODE TAP (только в NETNS) ==='
runuser -u npcore-browsec -- slirp4netns --configure --disable-host-loopback \
    "$ns_pid" tap0 > "$work/slirp.log" 2>&1 &
slirp_runner=$!
touch "$work/start"

if wait "$ns_runner"; then
    echo '=== РЕЗУЛЬТАТ ==='
    cat "$work/probe.log"
    echo 'NETNS: тест завершён успешно'
else
    echo '=== ОШИБКА ПРОВЕРКИ NETNS ==='
    cat "$work/probe.log"
    echo '=== ДИАГНОСТИКА SLIRP4NETNS ==='
    tail -n 30 "$work/slirp.log"
    exit 1
fi
