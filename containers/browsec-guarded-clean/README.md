# Clean Browsec image — review candidate, 2026-11-30

Do not build or deploy this candidate on the live VPS now. The older
working-image recipe is retained for historical reference only.
Production remains unchanged.

The audited fifth layer of the working image includes runtime files,
a sudo timestamp, temporary logs and APT list downloads. Avoid inheriting
it. The candidate instead uses the four-layer GUI image, recreates the
verified pkill wrapper and original pgrep-as-pkill executable, and installs
the native cache guard with the recorded hashes. The wrapper is copied
exactly from the audited 419-byte source. Do not copy the live container,
profile, volume contents, runtime logs, sudo timestamps or APT cache.

The sudo rules are a candidate restriction to the exact argument lists
accepted by the C guard and the two existing pkill invocations. They are
not yet validated against the actual application. Cache guard validates
cache metadata and privileged argv, not the contents of the configuration
file consumed by Browbox. Root inside the rootless container is still a
privileged container process. Review the writable configuration trust
boundary, inherited sudo grants, environment, mounts, capabilities and
network isolation before calling the image hardened. Do not broaden sudo
or bypass the fail-closed routing policy to make a test pass.

Remaining gates:
- GUI image ID recorded: `ce19edbca9282332f3daa1c9d562691e6179959c3bd801247361b96a3516e9ad`.
  Operator checked required paths, original Browbox and pgrep hashes,
  version 1.13.21, and absence of the profile directory. Recheck all
  four rootfs digests at staging and immediately before building.
  A full clean-provenance claim is not established.
- Verify expected base paths and permissions, original Browbox SHA-256,
  version, pgrep hash and original runtime configuration. The recipe
  intentionally fails on an unexpected layout; do not bypass checks.
- Review whether the observed home directory mode 1755 and mtab symlink
  are needed and verify the intended external volume mapping.
- Stage a new private context with only Containerfile, pkill-wrapper,
  sudoers-npcore and the verified local browbox-guard binary. No binary
  in Git. Use prepare-context.sh from this directory with the exact
  reviewed commit and root-only backup path. Do not use the historical
  two-file staging script. Staging is not authorization to build.
- Test syntax, sudo policy, native guard (synthetic cache only), pkill
  behavior, runtime metadata and clean layer content on an isolated
  compatible machine or during a suitable maintenance window.
- Build with --pull=never --network=none. No production profile, host
  mounts or --privileged. Previous SSH losses and VFS resource constraints
  make an immediate live-VPS build inappropriate.
- Separately plan replacement and rollback, preserve the current image,
  container, volume and recovery binding. Verify fail-closed VPN/SOCKS5,
  Userbot, notifications and reboot before any retirement.

No image built, no service restarted, no production deployment authorized
by this draft. The clean-base choice and stricter sudo policy are proposals.
