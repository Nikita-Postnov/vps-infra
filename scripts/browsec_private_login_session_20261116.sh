#!/usr/bin/env bash
# Постнов Никита
# Временный GUI-сеанс Browsec с VNC только через localhost хоста; действующие VPN и службы не затрагиваются.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
[ "$(id -u)" -eq 0 ] || { echo ROOT_REQUIRED; exit 2; }
for cmd in runuser unshare slirp4netns ip mount Xvfb xauth dbus-run-session x11vnc python3 ps ss; do
    command -v "$cmd" >/dev/null || { echo "MISSING=$cmd"; exit 2; }
done
[ -x /opt/Browsec/browsec-desktop ] || { echo BROWSEC_MISSING; exit 2; }
id npcore-browsec >/dev/null
systemctl is-active --quiet npcore-browsec-gui.service && { echo EXISTING_BROWSEC_SERVICE_ACTIVE; exit 2; }
if ss -H -lnt '( sport = :5993 )' | grep -q .; then echo HOST_VNC_PORT_BUSY; exit 2; fi

# Постнов Никита
# Отдельный профиль нужен для сохранения Premium-входа между проверками; права доступа ограничены.
install -d -o npcore-browsec -g npcore-browsec -m 0700 /var/lib/npcore-browsec-premium
install -d -m 0700 /root/npcore-browsec-diagnostics
report=$(mktemp -d /root/npcore-browsec-diagnostics/login-20261116-XXXXXXXX)
work=$(mktemp -d /var/tmp/npcore-browsec-login-XXXXXXXX)
chmod 711 "$work"
# Постнов Никита
# Журналы создаём заранее с правами пользователя npcore-browsec: каталог остаётся закрытым для записи посторонним.
for name in inside vnc gui xvfb slirp; do
    : > "$work/$name.log"
    chown npcore-browsec:npcore-browsec "$work/$name.log"
    chmod 600 "$work/$name.log"
done
# Постнов Никита
# UNIX-сокет slirp4netns создаётся пользователем npcore-browsec в отдельной закрытой директории.
install -d -o npcore-browsec -g npcore-browsec -m 0700 "$work/slirp-api"
# Постнов Никита
# Сигнал готовности создаётся внутри закрытого каталога, доступного пользователю Browsec.
install -d -o npcore-browsec -g npcore-browsec -m 0700 "$work/signals"
route_before=$(ip -4 route show default)
netns_host=$(readlink /proc/self/ns/net)
rpid=''
spid=''
cleanup() {
    rc=$?
    trap - EXIT INT TERM
    touch "$work/stop" 2>/dev/null || true
    if [ -n "$spid" ]; then kill "$spid" 2>/dev/null || true; wait "$spid" 2>/dev/null || true; fi
    if [ -n "$rpid" ]; then kill "$rpid" 2>/dev/null || true; wait "$rpid" 2>/dev/null || true; fi
    for n in inside vnc gui xvfb slirp; do
        [ -f "$work/$n.log" ] && cp "$work/$n.log" "$report/$n.log" || true
        [ -f "$report/$n.log" ] && chmod 600 "$report/$n.log" || true
    done
    [ -f "$work/vnc_pass" ] && cp "$work/vnc_pass" "$report/vnc_password" || true
    [ -f "$report/vnc_password" ] && chmod 600 "$report/vnc_password" || true
    [ -d "$work" ] && rm -rf --one-file-system -- "$work"
    route_after=$(ip -4 route show default 2>/dev/null || true)
    if [ "$route_before" = "$route_after" ]; then echo HOST_ROUTE_UNCHANGED=YES; else echo HOST_ROUTE_UNCHANGED=NO; rc=1; fi
    echo "SESSION_EXIT=$rc"
    echo "REPORT_DIR=$report"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 124' INT TERM

# Постнов Никита
# VNC-пароль не выводим в журнал: получить его можно приватно через SSH.
python3 -c 'import secrets;print(secrets.token_hex(4))' > "$work/vnc_pass"
printf 'nameserver 10.0.2.3\n' > "$work/resolv.conf"
: > "$work/ns.pid"
chown npcore-browsec:npcore-browsec "$work/vnc_pass" "$work/resolv.conf" "$work/ns.pid"
chmod 600 "$work/vnc_pass" "$work/resolv.conf" "$work/ns.pid"

cat > "$work/inside.sh" <<'INSIDE'
#!/usr/bin/env bash
# Постнов Никита
# Сеть, mount и PID изолированы до запуска графического клиента и VNC.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
work=$1
gui=''
xvfb=''
vnc=''
inner_cleanup() {
    for pid in "$vnc" "$gui" "$xvfb"; do
        if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
    done
}
trap inner_cleanup EXIT
for ((i=0;i<100;i++)); do
    [ -f "$work/start" ] && break
    [ -f "$work/stop" ] && exit 99
    sleep 0.1
done
[ -f "$work/start" ] || { echo NO_SLIRP_START; exit 1; }
for ((i=0;i<150;i++)); do
    [ -n "$(ip -4 route show default)" ] && break
    sleep 0.1
done
[ -n "$(ip -4 route show default)" ] || { echo NO_GUEST_NETWORK; exit 1; }
echo "GUEST_ROUTE=$(ip -4 route show default)"

# Постнов Никита
# Скрываем системную шину D-Bus, X11 и /tmp хоста в новом mount namespace.
mount --make-rprivate /
mount -t tmpfs -o size=64m,mode=1777,nosuid,nodev tmpfs /tmp
mount -t tmpfs -o size=8m,mode=0755,nosuid,nodev tmpfs /run
mount -t tmpfs -o size=64m,mode=1777,nosuid,nodev tmpfs /dev/shm
mount --bind "$work/resolv.conf" /etc/resolv.conf
[ ! -S /run/dbus/system_bus_socket ] || { echo HOST_DBUS_VISIBLE; exit 1; }
[ "$(cat /proc/1/comm)" != systemd ] || { echo HOST_PID_NAMESPACE_VISIBLE; exit 1; }
if [ -d /var/lib/npcore-browsec ]; then
    mount -t tmpfs -o size=32m,mode=0700,nosuid,nodev tmpfs /var/lib/npcore-browsec
fi

export HOME=/var/lib/npcore-browsec-premium
export XDG_CONFIG_HOME="$HOME/.config"
export XDG_CACHE_HOME="$HOME/.cache"
export XDG_DATA_HOME="$HOME/.local/share"
export DISPLAY=:93
export XDG_RUNTIME_DIR=/run/npcore-browsec
export XAUTHORITY="$XDG_RUNTIME_DIR/Xauthority"
mkdir -m 0700 "$XDG_RUNTIME_DIR"
touch "$XAUTHORITY"
cookie=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
xauth -f "$XAUTHORITY" add "$DISPLAY" MIT-MAGIC-COOKIE-1 "$cookie" >/dev/null
Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp -auth "$XAUTHORITY" > "$work/xvfb.log" 2>&1 &
xvfb=$!
sleep 2
kill -0 "$xvfb" 2>/dev/null || { echo XVFB_FAILED; exit 1; }

# Постнов Никита
# VNC слушает только изолированный интерфейс; на хосте forward ограничен 127.0.0.1.
x11vnc -display "$DISPLAY" -auth "$XAUTHORITY" \
    -rfbport 5933 -listen 10.0.2.100 -no6 \
    -passwdfile "$work/vnc_pass" -forever -shared -noxdamage \
    > "$work/vnc.log" 2>&1 &
vnc=$!
sleep 2
kill -0 "$vnc" 2>/dev/null || { echo X11VNC_FAILED; tail -n 25 "$work/vnc.log"; exit 1; }
echo VNC_GUEST_LISTENER=10.0.2.100:5933
echo VNC_PASSWORD_PROTECTED=YES

# Постнов Никита
# Непривилегированный UID и отсутствие --no-sandbox подтверждаются перед длительным сеансом.
unshare --user --map-user=997 --map-group=997 /bin/sh -c 'test "$(id -u)" = 997 && test "$(id -g)" = 997' || {
    echo NESTED_UID_FAILED
    exit 1
}
echo BROWSEC_UID=997
nice -n 15 unshare --user --map-user=997 --map-group=997 \
    dbus-run-session -- /opt/Browsec/browsec-desktop > "$work/gui.log" 2>&1 &
gui=$!
sleep 12
state=$(ps -o stat= -p "$gui" 2>/dev/null | tr -d ' ' || true)
if [ -z "$state" ] || [[ "$state" == Z* ]]; then
    echo BROWSEC_EXITED_EARLY
    tail -n 15 "$work/gui.log"
    exit 1
fi
echo BROWSEC_GUI_RUNNING=YES
echo GUEST_ROUTE_AFTER_START="$(ip -4 route show default)"
touch "$work/signals/gui-ready"
while [ ! -f "$work/stop" ]; do
    state=$(ps -o stat= -p "$gui" 2>/dev/null | tr -d ' ' || true)
    if [ -z "$state" ] || [[ "$state" == Z* ]]; then echo BROWSEC_GUI_EXITED; exit 1; fi
    sleep 3
done
INSIDE
chown npcore-browsec:npcore-browsec "$work/inside.sh"
chmod 700 "$work/inside.sh"

echo "REPORT_DIR=$report"
echo "HOST_ROUTE=$route_before"
echo "HOST_NETNS=$netns_host"
runuser -u npcore-browsec -- /bin/bash -c '
    printf "%s\n" "$BASHPID" > "$1/ns.pid"
    exec unshare --user --map-root-user --net --mount --pid --ipc --uts \
        --mount-proc --fork --kill-child /bin/bash "$1/inside.sh" "$1"
' bash "$work" > "$work/inside.log" 2>&1 &
rpid=$!
for ((i=0;i<120;i++)); do
    [ -s "$work/ns.pid" ] && break
    kill -0 "$rpid" 2>/dev/null || break
    sleep 0.1
done
[ -s "$work/ns.pid" ] || { echo NAMESPACE_LAUNCH_FAILED; cat "$work/inside.log"; exit 1; }
pid=$(cat "$work/ns.pid")
case "$pid" in ''|*[!0-9]*) echo INVALID_NS_PID; exit 1;; esac
[ -e "/proc/$pid/ns/net" ] || { echo MISSING_NS_PID; exit 1; }
netns_guest=$(readlink "/proc/$pid/ns/net")
echo "GUEST_NETNS=$netns_guest"
[ "$netns_guest" != "$netns_host" ] || { echo HOST_NETWORK_EXPOSED; exit 1; }
runuser -u npcore-browsec -- slirp4netns \
    --configure --disable-host-loopback --api-socket "$work/slirp-api/control.sock" \
    "$pid" tap0 > "$work/slirp.log" 2>&1 &
spid=$!
touch "$work/start"

for ((i=0;i<150;i++)); do
    [ -f "$work/signals/gui-ready" ] && break
    state=$(ps -o stat= -p "$rpid" 2>/dev/null | tr -d ' ' || true)
    if [ -z "$state" ] || [[ "$state" == Z* ]]; then break; fi
    sleep 0.2
done
if [ ! -f "$work/signals/gui-ready" ]; then
    echo GUI_NOT_READY
    tail -n 55 "$work/inside.log" || true
    tail -n 20 "$work/slirp.log" || true
    exit 1
fi
echo GUI_READY=YES

# Постнов Никита
# slirp API публикует VNC исключительно на loopback хоста; никаких 0.0.0.0:5993.
python3 - "$work/slirp-api/control.sock" <<'PY'
import socket, json, sys, time
path = sys.argv[1]
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(5)
for i in range(40):
    try:
        s.connect(path)
        break
    except (FileNotFoundError, ConnectionRefusedError):
        time.sleep(.2)
else:
    raise SystemExit("SLIRP_API_UNAVAILABLE")
request = {"execute":"add_hostfwd","arguments":{
    "proto":"tcp","host_addr":"127.0.0.1","host_port":5993,
    "guest_addr":"10.0.2.100","guest_port":5933}}
s.sendall(json.dumps(request).encode())
s.shutdown(socket.SHUT_WR)
data = bytearray()
while True:
    chunk = s.recv(4096)
    if not chunk:
        break
    data.extend(chunk)
s.close()
answer = json.loads(data.decode())
if "return" not in answer:
    raise SystemExit("SLIRP_HOSTFWD_ERROR: "+str(answer))
print("SLIRP_LOCALHOST_FORWARD=YES",flush=True)
PY
if ss -H -lnt '( sport = :5993 )' | grep -q '0.0.0.0:5993'; then
    echo UNSAFE_PUBLIC_LISTENER
    exit 1
fi
if ! ss -H -lnt '( sport = :5993 )' | grep -q '127.0.0.1:5993'; then
    echo LOCALHOST_VNC_NOT_LISTENING
    exit 1
fi
echo "VNC_READY=YES"
echo "HOST_VNC=127.0.0.1:5993"
echo "VNC_PASSWORD_FILE=$work/vnc_pass"
echo "BROWSEC_PROFILE=/var/lib/npcore-browsec-premium"
echo "VPN_CONNECTED=NOT_YET_TESTED"
echo "SESSION_LIFETIME=UNTIL_SERVICE_STOP"
while [ ! -f "$work/stop" ]; do
    state=$(ps -o stat= -p "$rpid" 2>/dev/null | tr -d ' ' || true)
    if [ -z "$state" ] || [[ "$state" == Z* ]]; then echo GUI_NAMESPACE_EXITED; tail -n 30 "$work/inside.log"; exit 1; fi
    sleep 3
done
