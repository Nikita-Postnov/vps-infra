# Nginx access log privacy

Validated on NPCore VPS on 2026-11-29. The live configuration was updated
in the http context of /etc/nginx/nginx.conf, replacing the sole default
access_log directive with the following format and directive:

```nginx
log_format npcore_safe '$remote_addr - $remote_user [$time_local] '
    '"$request_method $uri $server_protocol" '
    '$status $body_bytes_sent "-" "$http_user_agent"';

access_log /var/log/nginx/access.log npcore_safe;
```

This is an operational reference, not a complete nginx.conf and not an
automatically included configuration. Keep log_format in the http context.
Do not add a second access_log directive that uses combined format.
Inspect all active included configuration before applying on another host.

The access record deliberately omits the query string and Referer. It
retains client IP, remote user, timestamp, method, normalized URI,
protocol, status, response bytes and User-Agent. Do not put credentials
in paths or User-Agent; this format cannot redact arbitrary sensitive
content from them. Nginx error logging is independent.

Deployment was backed up, nginx -t passed, and nginx was reloaded
without restarting Dashboard or either bot. A loopback synthetic request
with a unique marker and fake credentials in query and Referer produced
an access record without the fake credentials. All four services and
the recovery timer remained active. The root-only backup of the original
configuration was recorded at /root/npcore-nginx-backup.6jdfuncj.

Dashboard PR 152 independently removes query strings from Uvicorn
access records. Neither change removes earlier records. Audit historical
logs and log readers before choosing retention, redaction or deletion;
rotate exposed reusable credentials in coordination with all consumers.
Never paste live keys, signed authorization data, or raw sensitive logs
into a ticket or repository. Preserve evidence until retention and
incident-response requirements are considered.

After any config change, test syntax, reload, send synthetic queries and
Referer with unique fake markers, and assert the record exists without
the fake credential. Test the actual virtual hosts as well as loopback
when feasible. Monitor error logging separately.
