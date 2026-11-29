# Browsec guarded image preparation

## Current production state (2026-11-29)

Production Browsec 1.5.3 remains running with the native cache guard.
The original Browbox and guard were copied from their exact executable
paths, not from the user's profile. Both matched the known SHA-256 hashes.
The root-only local backup is /root/npcore-browbox-recovery.7hlmjQ.
It contains the two executables, SHA256SUMS and the guard C source;
its reported disk usage is 57 MiB. This is a local recovery copy, not
a disaster-recovery backup.

The rootless Podman 4.3.1 storage driver is VFS. Two attempted isolated
podman run checks coincided with lost SSH connections. Subsequent checks
found no reboot or reported kernel OOM, no extra containers, and working
production services. The cause is not established. Do not repeat those
runs or build an image on the live VPS until a suitable maintenance
window and resource monitoring are available.

## Preparation (no container changes)

Run the staging script from reviewed source:

    bash scripts/prepare_browsec_guarded_context.sh /root/npcore-browbox-recovery.7hlmjQ

It verifies the known executables and creates a new root-only build context
containing only Containerfile and browbox-guard. No Podman operation,
network access, profile copy or service restart is performed. Keep the
backup and build context private; do not commit either executable to Git.

## Deferred build and validation

The proposed Containerfile derives from the original local tag
localhost/npcore-browsec:1.5.3-working-20261123, expected image ID
b626a37fbf61f6fa63ae4e833d3169591b9eb70f8b75ddcc13d4793bb13f61d5.
Before building, confirm that tag resolves to that exact ID in the
npcore-browsec rootless image store, and verify the provenance of the base
image and its contents for absence of user data. A matching ID alone
does not establish clean provenance. Do not use podman commit on the
live container. The recipe has not been executed against the base image.

During maintenance, use a temporary private context accessible only to
the rootless build user, with the two staged files and no profile,
credentials or host mounts. Build with --pull=never and --network=none.
Do not use --privileged or weaken existing security policies. Account
for VFS copying full layers and reserve disk space and memory. Confirm
that the resulting image preserves the existing entrypoint, command,
user and runtime expectations. Check hashes and metadata, then perform
isolated version and synthetic cache-guard tests without the real profile.

Only after those tests pass, prepare the replacement container and its
rollback plan separately. Do not start two containers on the same
profile. Preserve original container, image, volume and fail-closed
proxy configuration. Recovery currently pins the production container
ID; review and update that binding only after the replacement is
validated. Verify VPN, SOCKS5, Userbot and notifications before retiring
the old container. Do not auto-patch an unknown Browbox version.

The staged context is not a built image and does not by itself make
protection survive container recreation. Full persistence and reboot
tests remain open.
