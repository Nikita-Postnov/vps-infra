#!/usr/bin/env bash
# Постнов Никита
# Проверка Browsec с вложенным UID namespace: родитель готовит mount/NETNS, клиент запускается под UID 997.
set -Eeuo pipefail
unset LD_PRELOAD
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

[ "$(id -u)" -eq 0 ] || { echo 'Запускать от root' >&2; exit 1; }
for c in runuser unshare slirp4netns ip curl mount Xvfb xauth dbus-run-session timeout ps; do
    command -v "$c" >/dev/null || { echo "Не найдена утилита: $c" >&2; exit 2; }
done
id npcore-browsec >/dev/null
[ -x /opt/Browsec/browsec-desktop ] || { echo 'Browsec не установлен' >&2; exit 2; }
if systemctl is-active --quiet npcore-browsec-gui.service; then
    echo 'Штатная служба Browsec уже активна: тест запрещён' >&2
    exit 2
fi

before=$(ip -4 route show default)
host_ns=$(readlink /proc/self/ns/net)
install -d -m 0700 /root/npcore-browsec-diagnostics
report=$(mktemp -d /root/npcore-browsec-diagnostics/gui-nesteduid-20261116-XXXXXXXX)
echo "REPORT_DIR=$report"
work=$(mktemp -d /var/tmp/npcore-browsec-smoke.XXXXXXXX)
chmod 711 "$work"
: > "$work/gui.log"
mkdir -p "$work/home"
chown npcore-browsec:npcore-browsec "$work/home"
chmod 700 "$work/home"
ns_runner=''
slirp_runner=''
cleanup() {
    result=$?
    touch "$work/stop" 2>/dev/null || true
    [ -z "$slirp_runner" ] || kill "$slirp_runner" 2>/dev/null || true
    [ -z "$ns_runner" ] || kill "$ns_runner" 2>/dev/null || true
    [ -z "$slirp_runner" ] || wait "$slirp_runner" 2>/dev/null || true
    [ -z "$ns_runner" ] || wait "$ns_runner" 2>/dev/null || true
    if [ -f "$work/gui.log" ]; then
        cp "$work/gui.log" "$report/gui.log"
        chmod 600 "$report/gui.log"
        echo "GUI_LOG_BYTES=$(wc -c < "$report/gui.log")"
    fi
    if [[ "$work" == /var/tmp/npcore-browsec-smoke.* ]] && [ -d "$work" ]; then
        rm -rf --one-file-system -- "$work"
    fi
    echo '=== ОСНОВНОЙ МАРШРУТ ПОСЛЕ ПРОВЕРКИ ==='
    after=$(ip -4 route show default)
    printf '%s\n' "$after"
    if [ "$before" = "$after" ]; then echo 'HOST_ROUTE_UNCHANGED=YES'; else echo 'HOST_ROUTE_UNCHANGED=NO'; result=1; fi
    echo "EXIT_CODE=$result"
    echo "REPORT_DIR=$report"
    exit "$result"
}
trap cleanup EXIT

printf 'nameserver 10.0.2.3\n' > "$work/resolv.conf"
: > "$work/ns.pid"
cat > "$work/inside.sh" <<'INSIDE'
#!/usr/bin/env bash
set -Eeuo pipefail
unset LD_PRELOAD
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
work=$1
gui_pid=''
xvfb_pid=''
inside_cleanup() {
    [ -z "$gui_pid" ] || kill "$gui_pid" 2>/dev/null || true
    [ -z "$xvfb_pid" ] || kill "$xvfb_pid" 2>/dev/null || true
}
trap inside_cleanup EXIT

for ((i=0;i<150;i++)); do
    [ -f "$work/start" ] && break
    [ ! -f "$work/stop" ] || exit 1
    sleep 0.1
done
[ -f "$work/start" ] || { echo 'Не запущен slirp4netns' >&2; exit 1; }
for ((i=0;i<150;i++)); do
    ip -4 route show default | grep -q '^default ' && break
    sleep 0.1
done
ip -4 route show default | grep -q '^default ' || {
    echo 'Внутри NETNS нет доступа к шлюзу' >&2; exit 1;
}

# НП: Запрещаем распространение точек монтирования на хост и скрываем его IPC и D-Bus.
mount --make-rprivate /
mount -t tmpfs -o size=64m,mode=1777,nosuid,nodev tmpfs /tmp
mount -t tmpfs -o size=8m,mode=0755,nosuid,nodev tmpfs /run
mount -t tmpfs -o size=64m,mode=1777,nosuid,nodev tmpfs /dev/shm
mount --bind "$work/resolv.conf" /etc/resolv.conf
# Постнов Никита
# Скроем прежние данные и токены тестового пользователя от клиента с отключённой Chromium-песочницей.
if [ -d /var/lib/npcore-browsec ]; then
    mount -t tmpfs -o size=32m,mode=0700,nosuid,nodev tmpfs /var/lib/npcore-browsec
fi
[ ! -e /run/dbus/system_bus_socket ] || {
    echo 'Системный D-Bus неожиданно доступен' >&2; exit 1;
}
[ "$(cat /proc/1/comm)" != systemd ] || {
    echo 'PID namespace не изолирован' >&2; exit 1;
}

echo '=== СЕТЬ ПЕСОЧНИЦЫ ==='
ip -br link
ip -4 route show

groq_code() {
    env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/var/lib/npcore-browsec \
        /usr/bin/curl -4 -sS --noproxy '*' --max-time 12 \
        -o /dev/null -w '%{http_code}' \
        https://api.groq.com/openai/v1/models 2>/dev/null || true
}
echo "Groq до старта Browsec (без ключа): $(groq_code)"

# НП: X11 и пользовательская D-Bus существуют только внутри mount/PID/NETNS.
export HOME="$work/home"
export XDG_CONFIG_HOME="$HOME/.config"
export XDG_CACHE_HOME="$HOME/.cache"
export XDG_DATA_HOME="$HOME/.local/share"
export DISPLAY=:93
export XDG_RUNTIME_DIR=/run/npcore-browsec
export XAUTHORITY="$XDG_RUNTIME_DIR/Xauthority"
mkdir -m 0700 "$XDG_RUNTIME_DIR"
umask 077
touch "$XAUTHORITY"
cookie=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
xauth -f "$XAUTHORITY" add "$DISPLAY" MIT-MAGIC-COOKIE-1 "$cookie" >/dev/null
Xvfb "$DISPLAY" -screen 0 1024x768x24 -nolisten tcp -auth "$XAUTHORITY" \
    >/dev/null 2>&1 &
xvfb_pid=$!
sleep 2
kill -0 "$xvfb_pid" 2>/dev/null || {
    echo 'Xvfb завершился до запуска Browsec' >&2; exit 1;
}

echo '=== BROWSEC В ИЗОЛЯЦИИ (без VNC) ==='
# Постнов Никита
# Постнов Никита
# После монтирования под UID 0 запускаем клиент в дочернем userns: UID 997, без --no-sandbox.
# Одно-UID отображение выполняет unshare без newuidmap, наружный UID остаётся npcore-browsec.
unshare --user --map-user=997 --map-group=997 /bin/sh -c 'test "$(id -u)" = 997 && test "$(id -g)" = 997' || {
    echo 'NESTED_UID_MAPPING_FAILED' >&2
    exit 1
}
echo 'NESTED_GUI_UID=997'
nice -n 15 unshare --user --map-user=997 --map-group=997 \
    dbus-run-session -- /opt/Browsec/browsec-desktop \
    >"$work/gui.log" 2>&1 &
gui_pid=$!
sleep 20
gui_state=$(ps -o stat= -p "$gui_pid" 2>/dev/null | tr -d ' ' || true)
echo "GUI_PROCESS_STATE=$gui_state"
echo 'CHROMIUM_SANDBOX_DISABLED_IN_ISOLATED_PROBE=NO'
if grep -iq 'running as root without --no-sandbox' "$work/gui.log"; then echo 'ELECTRON_ROOT_SANDBOX_ERROR=YES'; fi
if [ -z "$gui_state" ] || [[ "$gui_state" == Z* ]]; then
    echo 'Browsec завершился до окончания проверки; это диагностическая ошибка' >&2
    exit 1
fi
echo 'Процесс Browsec выполняется в изолированном окружении'
echo "Groq после старта Browsec (без ключа): $(groq_code)"
echo '=== МАРШРУТЫ ПЕСОЧНИЦЫ ПОСЛЕ ПРОВЕРКИ ==='
ip -4 route show
echo 'VPN_CONNECT_ATTEMPTED=NO'
echo 'Пробный запуск завершён; соединение Browsec этим тестом НЕ подтверждается'
INSIDE
chown npcore-browsec:npcore-browsec "$work/resolv.conf" "$work/ns.pid" "$work/inside.sh" "$work/gui.log"
chmod 600 "$work/gui.log"
chmod 600 "$work/resolv.conf" "$work/ns.pid"
chmod 700 "$work/inside.sh"

echo '=== ОСНОВНОЙ МАРШРУТ ДО ПРОВЕРКИ ==='
printf '%s\n' "$before"
echo '=== СОЗДАНИЕ USER/NET/MOUNT/PID/IPC NAMESPACES ==='
runuser -u npcore-browsec -- /bin/bash -c '
    printf "%s\n" "$BASHPID" > "$1/ns.pid"
    exec unshare --user --map-root-user --net --mount --pid --ipc --uts \
        --mount-proc --fork --kill-child \
        /bin/bash "$1/inside.sh" "$1"
' bash "$work" >"$work/probe.log" 2>&1 &
ns_runner=$!
for ((i=0;i<120;i++)); do
    [ -s "$work/ns.pid" ] && break
    kill -0 "$ns_runner" 2>/dev/null || break
    sleep 0.1
done
[ -s "$work/ns.pid" ] || {
    cat "$work/probe.log"
    echo 'NETNS: не удалось создать песочницу' >&2
    exit 1
}
ns_pid=$(cat "$work/ns.pid")
case "$ns_pid" in ''|*[!0-9]*) echo 'Ошибка PID NETNS' >&2; exit 1;; esac
[ -e "/proc/$ns_pid/ns/net" ] || { echo 'NAMESPACE_PID_MISSING'; exit 1; }
actual_ns=$(readlink "/proc/$ns_pid/ns/net")
echo "TARGET_NETNS=$actual_ns"
[ "$actual_ns" != "$host_ns" ] || { echo 'HOST_NETNS_DETECTED'; exit 1; }

echo '=== ПОДКЛЮЧЕНИЕ SLIRP4NETNS ==='
runuser -u npcore-browsec -- slirp4netns --configure --disable-host-loopback \
    "$ns_pid" tap0 >"$work/slirp.log" 2>&1 &
slirp_runner=$!
touch "$work/start"

finished=0
for ((i=0;i<75;i++)); do
    runner_state=$(ps -o stat= -p "$ns_runner" 2>/dev/null | tr -d ' ' || true)
    if [ -z "$runner_state" ] || [[ "$runner_state" == Z* ]]; then
        finished=1
        break
    fi
    sleep 1
done
if [ "$finished" -ne 1 ]; then
    echo 'Таймаут пробного запуска' >&2
    tail -n 15 "$work/probe.log" || true
    exit 1
fi
if ! wait "$ns_runner"; then
    echo 'Процесс песочницы завершился с ошибкой' >&2
    cat "$work/probe.log" || true
    tail -n 15 "$work/slirp.log" || true
    exit 1
fi

echo '=== ДИАГНОСТИКА ПЕСОЧНИЦЫ ==='
cat "$work/probe.log"
echo '=== SLIRP4NETNS ==='
if grep -Eiq 'error|failed|fatal' "$work/slirp.log"; then
    tail -n 15 "$work/slirp.log"
fi
echo '=== КОНТРОЛЬ ШТАТНОЙ СЛУЖБЫ ==='
systemctl is-active npcore-browsec-gui.service || true
