# NPCore Browsec Compact V4

Deployment date: 2026-12-01.

## Production container

- Browsec 1.5.3 guarded compact image.
- Container: npcore-browsec-gui-153-compact-20261130.
- Rootless Podman.
- Local SOCKS5: 127.0.0.1:1086.
- Local VNC: 127.0.0.1:5994.

## Verified

- Production migration V4.
- Guard and sudo command restrictions.
- IPv4 and IPv6 VPN routing.
- Isolated kernel fail-closed routing tests.
- Different direct and VPN public egress addresses.
- Configured DNS server routes through VPN.
- Controlled container outage and restoration.
- Userbot proxy connectivity.
- Recovery decision logic and mocked restart execution.
- VPN availability after a Browbox stop signal.
- Original container and profile preserved.

## Limitations

- Forced native Recovery restart was not observed:
  the live test returned INCONCLUSIVE.
- DNS routes were checked, but not all DNS leak scenarios.
- Tunnel-only failure isolation is not fully demonstrated.
- GUI-writable Browbox JSON is consumed by a privileged
  process inside the rootless container.
- Full semantic JSON validation remains outstanding.
- Cold VPS startup remains to be verified.

## Repository scope

This directory records deployed management files only.
It is not an automatic installer.

Profiles, credentials, VNC authentication, VPN configuration,
and profile backups are intentionally excluded.
