# NPCore monitoring ingress guard

On 2026-11-29 the operator applied and tested a temporary nftables
inet table named npcore_monitor_guard, dropping inbound TCP traffic
to ports 9090 and 9100 on eth0. Three local Prometheus targets
remained up, 13 services/timers were active, and the Browsec probe
returned ok. This was a local health check, not an independent
external reachability test.

The persistent configuration replaces only the owned table in a
single nft transaction. It covers IPv4 and IPv6 on eth0 and does not
restrict loopback, wg0 or tailscale0. Grafana (3000), Nginx (8080),
SSH and VPN ports are intentionally unchanged. Do not use global
ruleset flush, restart nftables.service or edit Tailscale/Fail2Ban
chains as part of this procedure.

Install firewall/npcore-monitor-guard.nft as
/etc/npcore/monitor-guard.nft (root:root 0644) and the unit as
/etc/systemd/system/npcore-monitor-guard.service (root:root 0644).
Validate with nft -c -f and systemd-analyze verify before loading.
After systemctl daemon-reload, start the unit, verify its table,
all local targets and services, then enable it for boot. Keep a
separate SSH session or provider console available.

The temporary rollback timer npcore-monitor-rollback-20261129.timer
must be stopped and its service confirmed not running before permanent
activation. If it has already expired, reapply the tested rule under
a fresh rollback timer. Do not leave a pending deletion of this table
after successful persistent activation.

Manual rollback (only the owned table):
    systemctl disable --now npcore-monitor-guard.service
    nft delete table inet npcore_monitor_guard

Stopping the oneshot alone deliberately does not delete the table.
The service does not continuously reconcile kernel rules; a global
flush by another administrator or service would remove protection.
Check the table after any firewall changes or reboot. Boot ordering
and actual persistence across reboot remain to be verified.
Review the interface name before using on a different host.
