# Browsec Compact V4 — SOCKS5 Fault-Recovery Verification

Date: 2026-12-01

## Scope

Controlled fault-injection test of the SOCKS5 master process managed by
`npcore-browsec-proxy.service`'s keeper.

Only the SOCKS5 master process was terminated. The production container,
keeper service, and other application services were not intentionally
restarted.

## Baseline

- Container: `npcore-browsec-gui-153-compact-20261130`
- Container ID: `020bf7f26a525d9655ce694cd3ab809a8206f8f165fce8af0081ea6a9827512e`
- Image ID: `756b37ed23c1be16e814ae6f5399ba32450972f696da014f6bb44bc66c2f03b2`
- Keeper PID before test: `701136`
- Keeper restart count before test: `0`
- SOCKS5 master PID before test: `3281`
- Listening Unix socket inode before test: `31246`
- Unique listener owner before test: confirmed
- Baseline Telegram request through SOCKS5: HTTP `302`
- Baseline noVNC response: HTTP `200`

## Fault injection and recovery

The original SOCKS5 master process (`3281`) received SIGTERM.

The keeper detected the missing listener and launched a replacement SOCKS5
master without restarting itself or the container.

- Old master termination: PASS
- Automatic recovery: PASS
- New SOCKS5 master PID: `743450`
- New listening Unix socket inode: `4245047`
- New process arguments: verified
- New process UID: `159999`
- Exactly one owner of the new listening socket: confirmed

## Existing connection handlers

Three child handlers were present at the beginning of the test. Two were
still running after master recovery. They were not explicitly terminated by
the test. This verifies that the master-only fault injection did not
intentionally kill those existing handler processes; it does not establish
that every pre-existing client connection remained usable.

## Post-recovery verification

- Keeper PID unchanged: `701136`
- Keeper restart count unchanged: `0`
- Container ID unchanged: PASS
- Image ID unchanged: PASS
- Container restart: NO
- Telegram HTTPS through SOCKS5: HTTP `302`
- noVNC HTTP: `200`
- `dashboard`: active
- `united_bot`: active
- `tg_userbot`: active
- `vk_bot`: active
- `npcore-browsec-stable.service`: active
- `npcore-browsec-proxy.service`: active
- `npcore-browsec-recovery.timer`: active
- Failed systemd units: none

## Diagnostic note

The final journal excerpt command did not run because `journalctl --since`
rejected the ISO timestamp containing the `T` separator and timezone
(`2026-12-01T20:35:31+03:00`). The command was guarded with
`|| true`, so this did not fail the fault-recovery test. The process-level
recovery and functional checks above were independently successful. Journal
event extraction remains a separate diagnostic item.

## Result

**SOCKS5 master automatic recovery: PASS**

The keeper recovered the SOCKS5 listener without a keeper restart, container
restart, or image change. No production service restart was performed by the
test.
