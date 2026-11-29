# NPCore monitoring ingress guard

On 2026-11-29 the operator applied and tested a temporary nftables
inet table named npcore_monitor_guard, dropping inbound TCP traffic
to ports 9090 and 9100 on eth0. Three local Prometheus targets
remained up, 13 services/timers were active, and the Browsec probe
returned ok. This was a local health check, not an independent
external reachability test.

The persistent configuration replaces only the owned table in a
single nft transaction. It covers IPv4 and IPv6 on eth0 and does not
restrict loopback, wg0 or tailscale0. Grafana (3000) is now included.
Nginx (8080) is also included. SSH and VPN ports are intentionally unchanged. Do not use global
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

## Grafana extension (2026-11-29)

A separate temporary table npcore_grafana_guard blocked TCP 3000 on
eth0. Local Grafana and Nginx health requests passed, all 14 checked
services/timers remained active, and Browsec returned ok. HTTPS requests
from the VPS to the Tailscale DNS name returned 200 for Grafana health,
401 for Grafana user and 401 for Dashboard. The temporary drop counter
reported 36 packets. This is not an external client or authenticated
browser test. Verify the actual operator access route before deployment.
Tailscale Funnel is enabled; Grafana is not thereby private. Funnel
publication remains a separate review item.

For the extension, preserve the prior rule file (9090 and 9100) and
schedule a rollback to that file, not deletion of the entire monitoring
table. Validate the new rule, install it, reload the existing service,
check monitoring and HTTPS, and cancel the extension rollback only after
successful checks. The temporary Grafana-only table can then be removed
and its timer cancelled. Do not disturb other firewall tables. The
existing enabled service provides boot-time application; reboot testing
remains outstanding.

## Nginx direct HTTP extension (2026-11-29)

A temporary npcore_http_guard table blocked direct TCP 8080 ingress on
eth0. All five HTTPS route checks passed (Telegram MiniApp, VK MiniApp,
Grafana health, unauthorized Dashboard and public health API); 14 units
and timers were active and Browsec returned ok. The operator subsequently
confirmed both MiniApps work on the phone. The rule does not restrict
loopback, wg0 or tailscale0. Keep Funnel and Nginx configuration unchanged.

Before extending the persistent table, validate the new nft transaction.
Preserve the previous three-port rule file and schedule a rollback to it.
After successful reload, cancel the temporary HTTP rollback and delete
only npcore_http_guard if present. Check HTTPS routes, local Prometheus
targets and VPN again before cancelling the extension rollback. The
existing enabled service applies the four-port rule at boot. Direct
external reachability and actual reboot persistence remain unverified.
Funnel remains public; blocking 8080 alone does not restrict the routes
that Funnel publishes.
