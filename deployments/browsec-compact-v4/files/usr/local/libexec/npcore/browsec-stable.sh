#!/bin/bash
set -Eeuo pipefail
cd /
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH

name=npcore-browsec-gui-153-compact-20261130

pb() {
  runuser -u npcore-browsec -- \
    env -u DBUS_SESSION_BUS_ADDRESS \
    HOME=/var/lib/npcore-browsec \
    XDG_RUNTIME_DIR=/run/user/997 \
    /usr/bin/podman --cgroup-manager=cgroupfs "$@"
}

case "${1:-}" in
  start)
    for i in $(seq 1 40); do
      test -d /run/user/997 && break
      sleep 1
    done

    test -d /run/user/997
    pb container exists "$name"

    running=$(pb inspect --format '{{.State.Running}}' "$name")

    if test "$running" != true; then
      echo "STARTING_EXISTING_BROWSEC"
      pb start "$name"
    else
      echo "ADOPTING_RUNNING_BROWSEC"
    fi

    test "$(pb inspect --format '{{.State.Running}}' "$name")" = true

    echo "BROWSEC_CONTAINER_MONITORING=YES"

    code=$(pb wait "$name")
    echo "BROWSEC_CONTAINER_EXIT=$code"
    exit 1
    ;;
  stop)
    if pb container exists "$name"; then
      if test "$(pb inspect --format '{{.State.Running}}' "$name")" = true; then
        pb stop --time 20 "$name"
      fi
    fi
    ;;
  *)
    echo "Usage: $0 start|stop" >&2
    exit 2
    ;;
esac
