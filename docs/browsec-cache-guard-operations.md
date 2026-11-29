# Browsec 1.5.3 cache guard — operational record

## Validated on the NPCore VPS on 2026-11-29

The rootless container uses Browbox 1.13.21. A cache file with mode 0660,
UID 65534 and GID 65534 was incompatible with the reduced-capability
root invocation. The native wrapper checks the cache directory and known
SQLite filenames, rejects unexpected metadata and repairs group ownership
before the original privileged run command. It does not grant capabilities,
change sudoers, change routing, or start the VPN itself.

Installed source: `2b31975cb02c7c9a7c896bb360cb2281d933b991`.
Validated installer: `68bd1f5fe1b7b12c260d4834c7a46599c3f6cf1c`.

Operator-observed checks:
- Native isolated container tests: repair, idempotence, symlink rejection,
  hardlink rejection; all passed.
- Original executable and wrapper version output matched via existing sudo.
- Manual reconnections succeeded without manual cache ownership changes.
- SOCKS5 listener on loopback port 1086 and Telegram HTTPS returned HTTP 302.
- Reminder delivery canary succeeded at 10:42:29 MSK.

The Python guard is an earlier prototype, not the installed implementation.
The deployed implementation is the native C wrapper.

## Operational limitations

The wrapper lives in the existing container writable layer; container
recreation or software upgrades can remove it. Reboot and fresh container
installation have not been validated. The installer is for the exact existing,
disconnected container and version; it is not a generic upgrade procedure
and must not be rerun over an already installed wrapper.

Cache group ownership can still change during operation. The wrapper repairs
it on a subsequent privileged launch; it is not a tunnel keepalive.
Repeated disconnects were observed, including network check failures.
Do not claim autonomous VPN recovery or infer a single proven cause.

When the VPN is down the protected proxy must remain unavailable; do not
remove blackhole routes or redirect the Userbot to direct networking.

## Host memory configuration

During a concurrent browser E2E run, observed memory pressure was severe,
with vm.swappiness=0 and unused 1 GiB swap. The operator applied
vm.swappiness=30 and observed lower PSI and active swap usage. The E2E
workload also varied during the observation, so causality is not established.

The persistent configuration is `/etc/sysctl.d/99-npcore-memory.conf`,
with `vm.swappiness = 30`. The prior conflicting value in
`/etc/sysctl.conf` (also exposed via `99-sysctl.conf`) was changed to 30.
This documents the host-specific change; do not automatically overwrite
other machines' sysctl configuration. Reboot persistence has not yet been
verified. Monitor memory pressure and swap I/O before further tuning.

## Read-only verification

Confirm the expected wrapper and saved original exist, verify their hashes
against the installation record, and inspect the actual protected SOCKS5
path. An active systemd keeper or a running Userbot alone is not evidence
of VPN readiness. Do not deliberately disconnect a working VPN during
other live tests.

Recorded SHA-256 hashes from the validated installation:

- Original: `ddf3a5c6f7594b18992c1b374e1694d12fe0e3e37accef7b97c6f987dd7b7479`
- Wrapper: `d9e7ec9b748a0ec5de1acf1ba6d50d4a44554915efa46be97042d124caa9967f`

These are installation-specific verification values, not generic build
hashes. If they differ, investigate before replacing any executable.
