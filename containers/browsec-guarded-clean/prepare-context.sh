#!/usr/bin/env bash
# Preparation only. No build, run, mount, profile access or service changes.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077
test "$(id -u)" = 0
test "$#" = 2
ref=$1
backup=$2
[[ "$ref" =~ ^[0-9a-f]{40}$ ]]
repo=/root/vps-infra
dir=containers/browsec-guarded-clean
expected=ce19edbca9282332f3daa1c9d562691e6179959c3bd801247361b96a3516e9ad
cd /var/lib/npcore-browsec
pb() {
    timeout 20s runuser -u npcore-browsec -- env -u DBUS_SESSION_BUS_ADDRESS \
        HOME=/var/lib/npcore-browsec XDG_RUNTIME_DIR=/run/user/997 \
        podman --cgroup-manager=cgroupfs "$@"
}
test "$(git -C "$repo" rev-parse "$ref^{commit}")" = "$ref"
test "$(pb info --format '{{.Store.GraphDriverName}}')" = vfs
image=localhost/npcore-browsec:1.5.3-gui
actual=$(pb image inspect --format '{{.Id}}' "$image")
test "$actual" = "$expected"
pb image inspect "$image" | python3 -c '
import json, sys
d = json.load(sys.stdin)[0]
assert d["RootFS"]["Layers"] == [
    "sha256:1d7b9dd8778ebc4d9bf2f64436dd358640718cb349f5640b33bebaea4ffd62c2",
    "sha256:c04d6cb299c7b8375f49643d4f731c09aeed89239382c05b4083ecc9d605c9e3",
    "sha256:c1432c2ef7a8cce2cce733b347da750b0e3587533298a812b08e948a1fdd0bb6",
    "sha256:fbfdf2f0f336d777baaba8d262469bc5d7d64565b1a00ed142cf49281f507609",
]
'
test -d "$backup"; test ! -L "$backup"
test "$(stat -c '%a %u:%g' "$backup")" = '700 0:0'
for f in browbox-guard browbox-original; do
    test -f "$backup/$f"; test ! -L "$backup/$f"
    test "$(stat -c '%a %u:%g' "$backup/$f")" = '600 0:0'
done
test "$(sha256sum "$backup/browbox-original" | cut -d ' ' -f 1)" = ddf3a5c6f7594b18992c1b374e1694d12fe0e3e37accef7b97c6f987dd7b7479
test "$(sha256sum "$backup/browbox-guard" | cut -d ' ' -f 1)" = d9e7ec9b748a0ec5de1acf1ba6d50d4a44554915efa46be97042d124caa9967f
context=$(mktemp -d /root/npcore-browsec-clean-context.XXXXXX)
trap 'rm -f -- "$context/Containerfile" "$context/pkill-wrapper" "$context/sudoers-npcore" "$context/browbox-guard"; rmdir -- "$context"' EXIT
for f in Containerfile pkill-wrapper sudoers-npcore; do
    git -C "$repo" show "$ref:$dir/$f" > "$context/$f"
done
install -m 600 "$backup/browbox-guard" "$context/browbox-guard"
test "$(sha256sum "$context/pkill-wrapper" | cut -d ' ' -f 1)" = d400839baec6b4749268f32d7d6d6996b16232ca249ce49f8819c6b10b8e590e
test "$(sha256sum "$context/browbox-guard" | cut -d ' ' -f 1)" = d9e7ec9b748a0ec5de1acf1ba6d50d4a44554915efa46be97042d124caa9967f
bash -n "$context/pkill-wrapper"
if command -v visudo >/dev/null 2>&1; then
    visudo -c -f "$context/sudoers-npcore"
else
    echo SUDOERS_SYNTAX=NOT_TESTED
fi
test "$(find "$context" -mindepth 1 -maxdepth 1 -type f | wc -l)" = 4
trap - EXIT
echo BASE_IMAGE_AND_LAYERS=PASS
echo PKILL_WRAPPER_HASH_AND_SYNTAX=PASS
echo "BUILD_CONTEXT=$context"
echo CONTEXT_FILES=4
echo PREPARE_ONLY=PASS
