# NPCore startup tuning

Date: 2026-12-01.

## Userbot

- Browsec TCP readiness timeout: 300 seconds.
- systemd startup timeout: 330 seconds.
- Proxy readiness checked at 127.0.0.1:1086.
- Existing Userbot process was preserved during configuration.

## Root Podman

The following root-level units are disabled:

- podman-auto-update.timer
- podman-auto-update.service
- podman-restart.service

Root Podman inventory was empty during the initial audit.
The rootless Browsec deployment is unaffected.

## Limitations

TCP readiness does not prove end-to-end SOCKS connectivity.
Cold startup with the new settings is not yet verified.

This is a configuration snapshot, not an automatic installer.
Do not apply the Podman disable policy to other hosts without
checking their container inventory.

No credentials, user data or VPN profiles are included.
