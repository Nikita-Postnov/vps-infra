# Bounded recovery of Browsec on the existing NPCore VPS

On 29 November 2026 the operator tested a controlled restart of
npcore-browsec-stable.service. The same Podman container ID and both
Browbox executable hashes were retained. Automatic connection restored
the loopback SOCKS5 listener and the Telegram HTTPS probe succeeded.
Userbot was still waiting for its next scheduled restart at the time
of that check.

The recovery service is host-specific. It is not an installer for a new
container. It does not rewrite the profile, create containers or alter
network rules. It must not be enabled until offline tests and live
read-only preflight pass. The config must pin the reviewed lifecycle
script and the complete systemd unit (including drop-ins) SHA-256 hashes.
A changed lifecycle, container ID or binary hash requires manual review.

The default invocation of the script is read-only; --apply is used
only by the timer after installation. Three consecutive observations
of absent loopback listener, absent Browbox process and absent tunnel
interface allow a restart. A listener, active Browbox, unexpected
probe output or probe failure does not permit a restart. The existing
Watchdog separately verifies Telegram HTTPS. A live but hung core or
a broken proxy while the tunnel remains active requires diagnosis.
This deliberately favors avoiding disruption over aggressive recovery.

Persisted state reserves at most two requests per rolling hour,
with at least 300 seconds between requests. The timer runs 60 seconds
after completion of the last check. Restart requests are asynchronous;
the next checks observe whether the listener returns. A successful
request is not proof of restored connectivity. The existing external
Watchdog handles notifications; the new controller does not send
messages or introduce another notification channel.

Before automatic actions, the script checks the E2E and canary units,
acquires their shared locks and repeats the outage probe. This reduces
interference but cannot make all independent manual operations atomic
with the restart request. Use maintenance pause before intentional
disconnects, application changes or tests:

    touch /etc/npcore/browsec-recovery.pause

Disable the timer for extended maintenance:

    systemctl disable --now npcore-browsec-recovery.timer

Remove the pause file only when maintenance is finished. Do not reset
the persisted attempt history to bypass the limit. No automatic reboot,
country change, GUI automation, direct-network fallback or container
recreation is performed. Full unattended recovery remains to be tested.
