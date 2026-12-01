# Browsec Compact V4 — SOCKS5 Fault-Recovery Verification

Date: 2026-12-01

## Scope

Controlled fault-injection tests of the SOCKS5 master process managed by
`npcore-browsec-proxy.service`'s keeper, followed by a Telegram Userbot
transport-recovery test.

Only the SOCKS5 master process was terminated during the fault-injection
tests. The production container, keeper service, and application services
were not intentionally restarted.

## Baseline

- Container: `npcore-browsec-gui-153-compact-20261130`
- Container ID: `020bf7f26a525d9655ce694cd3ab809a8206f8f165fce8af0081ea6a9827512e`
- Image ID: `756b37ed23c1be16e814ae6f5399ba32450972f696da014f6bb44bc66c2f03b2`
- Keeper PID before the initial test: `701136`
- Keeper restart count before the initial test: `0`
- Initial SOCKS5 master PID: `3281`
- Initial listening Unix socket inode: `31246`
- Unique listener owner: confirmed
- Baseline Telegram request through SOCKS5: HTTP `302`
- Baseline noVNC response: HTTP `200`

## Initial SOCKS5 master fault injection and recovery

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

### Existing connection handlers

Three child handlers were present at the beginning of the test. Two were
still running after master recovery. They were not explicitly terminated by
the test. This verifies that the master-only fault injection did not
intentionally kill those existing handler processes; it does not establish
that every pre-existing client connection remained usable.

### Post-recovery verification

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

## Follow-up: Userbot stability test

A 60-second observation was performed with six samples at 10-second
intervals. No service or container was restarted.

- Samples completed: 6/6
- Telegram HTTPS through SOCKS5: HTTP `302` in all six samples
- Established Telegram TCP connections: `3` at every sample
- Userbot PID: `814086`, unchanged
- Userbot restart count: `0`, unchanged
- Established Userbot connection to `127.0.0.1:1086`: present at every sample
- Reconnection errors in the inspected final log excerpt: none

Result: **60-second proxy and Userbot process stability: PASS**.

## Follow-up: Userbot integration fault injection

A second controlled fault injection was performed while the Telegram Userbot
and Browsec container remained running.

### Before fault injection

- SOCKS5 master PID: `743450`
- Listening Unix socket inode: `4245047`
- Keeper PID: `817840`
- Userbot PID: `814086`
- Userbot restart count: `0`
- Baseline Telegram HTTPS through SOCKS5: HTTP `302`

### Fault and automatic recovery

The SOCKS5 master (`743450`) received SIGTERM.

The keeper launched a replacement master and a new listening socket appeared:

- Old master termination: PASS
- New SOCKS5 master PID: `847365`
- New listening Unix socket inode: `4836059`
- New listener owner: verified
- Automatic master recovery: PASS
- Relay listener recovery on `127.0.0.1:1086`: PASS
- Telegram HTTPS through the recovered proxy: HTTP `302`

### Userbot transport reconnection

After the relay recovered:

- Userbot process PID remained `814086`
- Userbot restart count remained `0`
- An established Userbot TCP connection to `127.0.0.1:1086` was observed
- Established TCP connections from the Browsec container to Telegram DC
  endpoints: `2`
- Userbot transport reconnection check: PASS

### Production integrity

- Keeper PID remained `817840`
- Keeper restart count remained unchanged
- Container ID remained unchanged
- Image ID remained unchanged
- Userbot service restart: NO
- Keeper service restart: NO
- Container restart: NO

Result: **SOCKS5 master recovery and Userbot transport reconnection: PASS**.

## Verification limits

The integration test verifies process preservation, SOCKS5 listener recovery,
proxy functionality, and renewed TCP connectivity from the Userbot through
the proxy to Telegram DC endpoints.

It does not independently verify end-to-end delivery of a new incoming
Telegram message to the Userbot handler and onward notification delivery to
the configured destination. That requires a separate application-level
message-delivery test.

## Diagnostic note from the initial test

The initial final journal excerpt command did not run because
`journalctl --since` rejected the ISO timestamp containing the `T`
separator and timezone (`2026-12-01T20:35:31+03:00`). The command was
guarded with `|| true`, so this did not fail the fault-recovery test.
Process-level recovery and functional checks were independently successful.
Journal event extraction remains a separate diagnostic item.

## Overall result

- **SOCKS5 master automatic recovery: PASS**
- **Browsec relay recovery: PASS**
- **60-second proxy stability: PASS**
- **Userbot process preservation: PASS**
- **Userbot transport reconnection: PASS**
- **Container and image preservation: PASS**

The keeper recovered the SOCKS5 listener without a keeper restart, container
restart, or image change. The Telegram Userbot process remained running and
re-established transport connectivity through the recovered proxy.

No production service restart was performed by the fault-injection tests.
