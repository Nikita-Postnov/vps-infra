#!/bin/bash
set -Eeuo pipefail
umask 077


echo "=== CONTAINER: BROWSEC 1.5.3 ==="

id nobody >/dev/null 2>&1

mkdir -p /home/browsec /tmp/browsec-runtime
runuser -u nobody -- test -w /home/browsec || { echo "PROFILE_NOT_WRITABLE"; exit 1; }
chown nobody:nogroup /tmp/browsec-runtime
runuser -u nobody -- chmod 0700 /tmp/browsec-runtime

# NPCORE_EXISTING_SUDOERS_V1
# Правила включены в сохранённый образ.
# Не перезаписываем защищённые файлы.
policy=/etc/sudoers.d/npcore-browsec-guarded

test -f "$policy"
test ! -L "$policy"
test "$(stat -c '%a %u:%g' "$policy")" = "440 0:0"

for obsolete in \
    /etc/sudoers.d/browsec-vpn \
    /etc/sudoers.d/npcore-browsec-pkill-realuid
do
    test ! -e "$obsolete"
    test ! -L "$obsolete"
done

visudo -c

echo GUARDED_SUDOERS=PASS

echo "=== X SERVER ==="
# NPCORE_STALE_X94_LOCK_FIX_V1
if [ -e /tmp/.X94-lock ] || [ -L /tmp/.X94-lock ]; then
  if pgrep -x Xvfb >/dev/null 2>&1; then
    echo "ERROR=XVFB_ALREADY_RUNNING" >&2
    exit 1
  fi

  lock_owner=$(stat -c %u /tmp/.X94-lock)

  case "$lock_owner" in
    0)
      rm -f /tmp/.X94-lock
      ;;
    65534)
      runuser -u nobody -- rm -f /tmp/.X94-lock
      ;;
    *)
      echo "ERROR=UNKNOWN_XVFB_LOCK_OWNER" >&2
      exit 1
      ;;
  esac

  if [ -e /tmp/.X94-lock ] || [ -L /tmp/.X94-lock ]; then
    echo "ERROR=XVFB_LOCK_NOT_REMOVED" >&2
    exit 1
  fi

  echo "STALE_X94_LOCK_REMOVED=YES"
fi

Xvfb :94 -screen 0 1280x800x24 \
  -ac -nolisten tcp >/tmp/xvfb.log 2>&1 &
xvfb_pid=$!

ready=0
for i in $(seq 1 120); do
  if ! kill -0 "$xvfb_pid"; then
    echo XVFB_PROCESS_EXITED
    exit 1
  fi

  if test -S /tmp/.X11-unix/X94; then
    ready=1
    break
  fi
  sleep 1
done

test "$ready" = 1

echo "=== VNC ==="
x11vnc -display :94 \
  -rfbport 5934 \
  -listen 0.0.0.0 \
  -rfbauth /run/browsec-vnc/rfbauth \
  -forever -shared -noxdamage \
  >/tmp/x11vnc.log 2>&1 &
vnc_pid=$!

trap 'kill "$vnc_pid" "$xvfb_pid" 2>/dev/null || true' EXIT

ready=0
started=$SECONDS

for i in $(seq 1 120); do
  listener=$(ss -H -ltn '( sport = :5934 )' 2>&1) || {
    echo SS_FAILED
    printf '%s\n' "$listener"
    exit 1
  }

  if test -n "$listener"; then
    ready=1
    echo "VNC_READY_SECONDS=$((SECONDS-started))"
    break
  fi

  if ! kill -0 "$vnc_pid"; then
    echo VNC_PROCESS_EXITED
    break
  fi

  if (( i % 10 == 0 )); then
    echo "VNC_WAIT_ATTEMPT=$i"
    ps -o pid,stat,wchan:24,comm \
      -p "$xvfb_pid,$vnc_pid" || true
  fi

  sleep 1
done

if test "$ready" != 1; then
  cat /tmp/x11vnc.log
  exit 1
fi

echo "VNC_READY=YES"
# NPCORE_CACHE_PERMISSIONS_V1
cache=/home/browsec/.config/browsec-desktop/browbox-cache.db

if test -L "$cache"; then
  echo "ERROR=UNEXPECTED_CACHE_SYMLINK" >&2
  exit 1
fi

if test -f "$cache"; then
  test "$(stat -c %u "$cache")" = 65534 || {
    echo "ERROR=UNEXPECTED_CACHE_OWNER" >&2
    exit 1
  }

  setpriv --reuid=65534 --regid=0 --clear-groups \
    chgrp 0 "$cache"

  setpriv --reuid=65534 --regid=0 --clear-groups \
    chmod 0660 "$cache"

  echo "CACHE_STARTUP_PERMISSIONS=OK"
fi

echo "=== START_BROWSEC_GUI ==="

runuser -u nobody -- \
  env HOME=/home/browsec \
  DISPLAY=:94 \
  LIBGL_ALWAYS_SOFTWARE=1 \
  GALLIUM_DRIVER=llvmpipe \
  XDG_RUNTIME_DIR=/tmp/browsec-runtime \
  dbus-run-session -- \
  /opt/Browsec/browsec-desktop
