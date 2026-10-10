"""Local readiness probes with fixed targets and bounded, direct connections."""
import json
import os
import subprocess
import time
from pathlib import Path

ENDPOINTS = {
    'dashboard': ('http://127.0.0.1:8081/api/health', True),
    'united_bot': ('http://127.0.0.1:9102/healthz', False),
}


def unit_name(service):
    return service.removesuffix('.service')


def command(args, timeout=6):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
            env={k: v for k, v in os.environ.items() if k != 'LD_PRELOAD'})
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 124, ''


def http_health(service):
    target = ENDPOINTS.get(unit_name(service))
    if target is None:
        return True, 'not-applicable'
    url, json_ok = target
    rc, output = command(['curl', '--silent', '--max-time', '3', '--noproxy', '*',
        '--max-filesize', '65536', '--write-out', '\n%{http_code}', url], timeout=5)
    body, _, status = output.rpartition('\n')
    if rc or status != '200':
        return False, 'HTTP ' + (status if len(status) == 3 and status.isdigit() else '000')
    if json_ok:
        try:
            value = json.loads(body)
            if not isinstance(value, dict) or value.get('ok') is not True:
                return False, 'health: ok != true'
        except (ValueError, TypeError):
            return False, 'health: invalid JSON'
    return True, 'HTTP 200'


def service_state(service):
    rc, output = command(['systemctl', 'is-active', service])
    return output.splitlines()[0] if output else 'unknown'


def active_age(service):
    rc, output = command(['systemctl', 'show', service,
        '--property=ActiveEnterTimestampMonotonic', '--value'])
    try:
        started = int(output) / 1_000_000
        age = time.monotonic() - started
        return age if rc == 0 and started > 0 and age >= 0 else None
    except ValueError:
        return None


def recovery_owner(service):
    # cross_monitor already restores these services and has its own restart budget.
    if unit_name(service) in ENDPOINTS:
        status = service_state('cross_monitor')
        if status not in ('inactive', 'failed'):
            return 'cross_monitor' if status == 'active' else 'cross_monitor (' + status + ')'
    return None


def recent_bot_restart(window=1800, path=Path('/run/cross_monitor_tg.state')):
    """Honor the existing bot watchdog cooldown even when it has just stopped."""
    try:
        fields = path.read_text().split()
        if len(fields) != 4 or not all(value.isdigit() for value in fields):
            return True
        stamp = int(fields[2])
        return stamp > 0 and time.time() - stamp < window
    except FileNotFoundError:
        return False
    except OSError:
        return True


def verify(service, attempts=5, interval=2):
    """Two consecutive readiness results, so a briefly started process isn't success."""
    healthy = 0
    detail = 'not checked'
    for attempt in range(attempts):
        status = service_state(service)
        ok, detail = http_health(service) if status == 'active' else (False, status)
        healthy = healthy + 1 if ok else 0
        if healthy >= 2:
            return True, detail
        if attempt + 1 < attempts:
            time.sleep(interval)
    return False, detail
