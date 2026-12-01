#!/usr/bin/env bash
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
cd /

name=npcore-browsec-gui-153-compact-20261130
profile=npcore-browsec-profile-153-compact-20261130
inner=/home/browsec/.npcore-socks
shortdir=/run/npcore-browsec-proxy
shortsock=$shortdir/socks5.sock
relay=/usr/local/libexec/npcore/browsec-socks-relay.py
bridge_pid=

pb() {
  runuser -u npcore-browsec -- env -u DBUS_SESSION_BUS_ADDRESS \
    HOME=/var/lib/npcore-browsec XDG_RUNTIME_DIR=/run/user/997 \
    podman --cgroup-manager=cgroupfs "$@"
}

stop_bridge() {
  if [[ -n "$bridge_pid" ]]; then
    kill "$bridge_pid" 2>/dev/null || :
    wait "$bridge_pid" 2>/dev/null || :
    bridge_pid=
  fi
}
trap stop_bridge EXIT
trap 'exit 0' TERM INT

ensure_rules() {
  local family pref expected existing
  for family in 4 6; do
    for pref in 8801 8800; do
      existing=$(pb exec --user 0 "$name" ip -"$family" rule show) || return 1
      if [[ "$pref" == 8801 ]]; then
        expected='^8801:.*uidrange 60000-60000 blackhole'
      else
        expected='^8800:.*uidrange 60000-60000 lookup 2022'
      fi
      if grep -Eq "$expected" <<< "$existing"; then
        continue
      fi
      if grep -Eq "^${pref}:" <<< "$existing"; then
        echo "RULE_CONFLICT IPv${family} pref=${pref}" >&2
        return 1
      fi
      if [[ "$pref" == 8801 ]]; then
        pb exec --user 0 "$name" ip -"$family" rule add \
          pref 8801 uidrange 60000-60000 blackhole || return 1
      else
        pb exec --user 0 "$name" ip -"$family" rule add \
          pref 8800 uidrange 60000-60000 lookup 2022 || return 1
      fi
      echo "RESTORED IPv${family} rule ${pref}"
    done
  done
}

vpn_ready() {
  pb exec --user 0 "$name" pgrep -x browbox >/dev/null 2>&1 || return 1
  local route4 route6
  route4=$(pb exec --user 60000:60000 "$name" ip -4 route get 1.1.1.1) || return 1
  route6=$(pb exec --user 60000:60000 "$name" ip -6 route get 2606:4700:4700::1111) || return 1
  [[ "$route4" == *'dev browbox-tun'* && "$route6" == *'dev browbox-tun'* ]]
}

perl_alive() {
  pb exec --user 0 "$name" ps -eo uid=,args= 2>/dev/null |
    awk '$1==60000 && index($0,"/usr/bin/perl /home/browsec/.npcore-socks/socks5.pl") {found=1} END {exit !found}'
}

probe_socket() {
  python3 - "$shortsock" <<'PY'
import socket, sys
try:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(sys.argv[1])
        s.sendall(b'\x05\x01\x00')
        assert s.recv(2) == b'\x05\x00'
except (OSError, AssertionError):
    sys.exit(1)
PY
}

ensure_socket() {
  local mount original
  mount=$(pb volume inspect "$profile" --format '{{.Mountpoint}}') || return 1
  original=$mount/.npcore-socks/socks5.sock
  install -d -m 0700 "$shortdir" || return 1
  [[ ! -L "$shortdir" && $(stat -c '%u:%a' "$shortdir") == 0:700 ]] || return 1
  if [[ ! -L "$shortsock" && ! -e "$shortsock" ]]; then
    ln -s "$original" "$shortsock" || return 1
  fi
  [[ -L "$shortsock" && $(readlink "$shortsock") == "$original" ]] || return 1

  if ! perl_alive; then
    pb exec --user 60000:60000 "$name" /bin/sh -ec '
      path=/home/browsec/.npcore-socks/socks5.sock
      if test -S "$path"; then rm -f "$path"; fi
      test ! -e "$path"
    ' || return 1
    pb exec --detach --user 60000:60000 "$name" \
      /usr/bin/perl "$inner/socks5.pl" "$inner/socks5.sock" >/dev/null || return 1
    echo 'SOCKS_SERVER_STARTED'
  fi

  local i
  for i in 1 2 3 4 5; do
    if [[ -S "$shortsock" ]] && probe_socket; then return 0; fi
    sleep 1
  done
  return 1
}

[[ -f "$relay" && -f /usr/local/libexec/npcore/browsec-socks-relay.py ]] || exit 1
python3 -m py_compile "$relay"
grep -Fq "$shortsock" "$relay" || { echo 'RELAY_SOCKET_MISMATCH' >&2; exit 1; }

echo 'PROXY_KEEPER_STARTED'
while :; do
  if ! pb inspect -f '{{.State.Running}}' "$name" 2>/dev/null | grep -qx true; then
    stop_bridge
    sleep 10
    continue
  fi
  if ! ensure_rules || ! vpn_ready || ! ensure_socket; then
    stop_bridge
    sleep 10
    continue
  fi
  if [[ -z "$bridge_pid" ]] || ! kill -0 "$bridge_pid" 2>/dev/null; then
    stop_bridge
    /usr/bin/python3 "$relay" &
    bridge_pid=$!
    echo 'PROXY_BRIDGE_STARTED'
  fi
  sleep 10
done
