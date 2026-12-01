# Browsec Compact V4 — Release Verification

Date: 2026-12-01T19:15:50+03:00

## Image

- Tag: localhost/npcore-browsec:1.5.3-guarded-compact-20261130
- Image ID: 756b37ed23c1be16e814ae6f5399ba32450972f696da014f6bb44bc66c2f03b2
- Created: 2026-11-30 18:18:21.157938931 +0000 UTC
- Size: 994569879

## Running container

- Name: npcore-browsec-gui-153-compact-20261130
- Container ID: 020bf7f26a525d9655ce694cd3ab809a8206f8f165fce8af0081ea6a9827512e
- Status: running

## Transfer archive

- File: candidate.tar
- Size: 994588672 bytes
- SHA256: 2b58835233236d15f1feae8bfa6d2992488e74fb3ba4af8ca483426bb02e9e77
- Image ID verification: PASS
- Archive checksum: PASS

## Functional verification

- SOCKS5 proxy: PASS
- Telegram HTTPS through SOCKS5: HTTP 302
- noVNC HTTP: 200
- Production services: PASS

## Safety

- Existing container was not recreated.
- Existing container was not restarted.
- Existing images were not removed.
- Existing volumes were not modified.
- Transfer archive remains available for recovery.
- No credentials or environment variables recorded.

## Rollback

Previous image tags remain preserved in rootless Podman.
No rollback operation was performed.
