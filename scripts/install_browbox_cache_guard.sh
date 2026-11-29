#!/usr/bin/env bash
# Install only in the existing, disconnected Browsec 1.5.3 container.
# Does not start/stop services, change routing, sudoers, or profile data.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077
cd /
repo=/root/vps-infra
source=2b31975cb02c7c9a7c896bb360cb2281d933b991
container=npcore-browsec-gui-153-failed-20261123
binary=/opt/Browsec/resources/xray/browbox
backup=/opt/Browsec/resources/xray/.npcore-original/browbox
pb() {
    timeout 30s runuser -u npcore-browsec -- env -u DBUS_SESSION_BUS_ADDRESS \
        HOME=/var/lib/npcore-browsec XDG_RUNTIME_DIR=/run/user/997 \
        podman --cgroup-manager=cgroupfs "$@"
}
exec 9>/run/lock/npcore-browbox-install.lock
flock -n 9
work=$(mktemp -d /var/tmp/npcore-browbox-install.XXXXXX)
trap 'rm -rf -- "$work"' EXIT
echo "=== PRECHECK ==="
systemctl is-active --quiet dashboard
systemctl is-active --quiet united_bot
test "$(pb inspect --format '{{.State.Status}}' "$container")" = running
test -z "$(ss -H -lnt 'sport = :1086')"
pb exec --user 0 "$container" sh -ec '
    if pgrep -x browbox >/dev/null; then echo BROWBOX_ALREADY_RUNNING >&2; exit 1; fi
    test "$(cat /opt/Browsec/resources/xray/browbox.version)" = 1.13.21
    for p in /opt /opt/Browsec /opt/Browsec/resources /opt/Browsec/resources/xray; do
        test ! -L "$p"
        test "$(stat -c "%a %u:%g" "$p")" = "755 0:0"
    done
    test ! -L "$1"
    test "$(stat -c "%a %u:%g" "$1")" = "755 0:0"
    test "$(stat -c "%s" "$1")" = 58163456
    test ! -e "${2%/*}"
    test ! -L "${2%/*}"
    test "$(stat -c "%a %u:%g" /home/browsec/.config/browsec-desktop/browbox-cache.db)" = "660 65534:0"
' sh "$binary" "$backup"
echo "=== BUILD PINNED SOURCE ==="
git -C "$repo" show "$source:scripts/browbox_cache_guard.c" > "$work/guard.c"
gcc -static -O2 -Wall -Wextra -Werror -D_FORTIFY_SOURCE=2 \
    -fstack-protector-strong -o "$work/guard" "$work/guard.c"
guard_sha=$(sha256sum "$work/guard" | cut -d ' ' -f 1)
old_sha=$(pb exec --user 0 "$container" sha256sum "$binary" | cut -d ' ' -f 1)
pb exec --user 65534:65534 "$container" sudo -n -- "$binary" version >"$work/before"
echo "=== ATOMIC INSTALL ==="
pb exec -i --user 0 "$container" sh -ec '
    umask 077
    original=$1
    saved=$2
    expected=$3
    old=$4
    dir=${saved%/*}
    test ! -e "$dir"
    test ! -L "$dir"
    if pgrep -x browbox >/dev/null; then echo BROWBOX_ALREADY_RUNNING >&2; exit 1; fi
    test "$(sha256sum "$original" | cut -d " " -f 1)" = "$old"
    stage=$(mktemp "${original%/*}/.npcore-guard.XXXXXX")
    made=0
    committed=0
    cleanup() {
        rc=$?
        trap - EXIT
        if [ "$committed" -eq 0 ] && [ "$made" -eq 1 ]; then
            if [ -f "$saved" ]; then
                if [ "$(sha256sum "$original" | cut -d " " -f 1)" = "$expected" ]; then
                    mv -f -- "$saved" "$original" || exit 1
                else
                    rm -f -- "$saved"
                fi
            fi
            rmdir -- "$dir" || :
        fi
        rm -f -- "$stage"
        exit "$rc"
    }
    trap cleanup EXIT
    trap "exit 1" HUP INT TERM
    cat > "$stage"
    test "$(sha256sum "$stage" | cut -d " " -f 1)" = "$expected"
    chmod 755 "$stage"
    mkdir "$dir"
    made=1
    chmod 755 "$dir"
    ln -- "$original" "$saved"
    test "$(sha256sum "$saved" | cut -d " " -f 1)" = "$old"
    if pgrep -x browbox >/dev/null; then echo BROWBOX_ALREADY_RUNNING >&2; exit 1; fi
    mv -f -- "$stage" "$original"
    test "$(sha256sum "$original" | cut -d " " -f 1)" = "$expected"
    test "$("$original" version)" = "$("$saved" version)"
    committed=1
' sh "$binary" "$backup" "$guard_sha" "$old_sha" < "$work/guard"
echo "=== SUDO SMOKE TEST ==="
if pb exec --user 65534:65534 "$container" sudo -n -- "$binary" version >"$work/after" &&
    cmp -s "$work/before" "$work/after"
then
    echo SUDO_VERSION_SMOKE=PASS
else
    echo SUDO_VERSION_SMOKE=FAIL
    pb exec --user 0 "$container" sh -ec '
        test "$(sha256sum "$1" | cut -d " " -f 1)" = "$3"
        test "$(sha256sum "$2" | cut -d " " -f 1)" = "$4"
        mv -f -- "$2" "$1"
        rmdir -- "${2%/*}"
    ' sh "$binary" "$backup" "$guard_sha" "$old_sha"
    echo ORIGINAL_RESTORED=YES
    exit 1
fi
echo "ORIGINAL_SHA256=$old_sha"
echo "GUARD_SHA256=$guard_sha"
echo CACHE_GUARD_INSTALLED=YES
systemctl is-active --quiet dashboard
systemctl is-active --quiet united_bot
echo "=== COMPLETE ==="
