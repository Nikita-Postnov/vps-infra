#!/usr/bin/env bash
# Stage exactly two verified files in a new root-only directory. No Podman call.
set -Eeuo pipefail
unset LD_PRELOAD LD_LIBRARY_PATH PYTHONPATH
umask 077
test "$(id -u)" = 0
test "$#" = 1
backup=$1
recipe=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)/containers/browsec-guarded/Containerfile
guard_sha=d9e7ec9b748a0ec5de1acf1ba6d50d4a44554915efa46be97042d124caa9967f
original_sha=ddf3a5c6f7594b18992c1b374e1694d12fe0e3e37accef7b97c6f987dd7b7479
test -d "$backup"
test ! -L "$backup"
test "$(stat -c '%a %u:%g' "$backup")" = '700 0:0'
for f in browbox-guard browbox-original; do
    test -f "$backup/$f"
    test ! -L "$backup/$f"
    test "$(stat -c '%a %u:%g' "$backup/$f")" = '600 0:0'
done
test "$(sha256sum "$backup/browbox-guard" | cut -d ' ' -f 1)" = "$guard_sha"
test "$(sha256sum "$backup/browbox-original" | cut -d ' ' -f 1)" = "$original_sha"
test -f "$recipe"
test ! -L "$recipe"
context=$(mktemp -d /root/npcore-browsec-context.XXXXXX)
trap 'rm -f -- "$context/Containerfile" "$context/browbox-guard"; rmdir -- "$context"' EXIT
install -m 600 "$recipe" "$context/Containerfile"
install -m 600 "$backup/browbox-guard" "$context/browbox-guard"
test "$(sha256sum "$context/browbox-guard" | cut -d ' ' -f 1)" = "$guard_sha"
test "$(find "$context" -mindepth 1 -maxdepth 1 -type f | wc -l)" -eq 2
trap - EXIT
echo "BUILD_CONTEXT=$context"
echo "GUARD_SHA256=$guard_sha"
echo "CONTEXT_FILES=2"
echo "PREPARE_ONLY=PASS"
