"""Readiness, shared-watchdog ownership and short-lived false recoveries."""
import subprocess
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

_spec = importlib.util.spec_from_file_location('runtime_checks_test',
    Path(__file__).resolve().parents[1] / 'ai_ops' / 'runtime_checks.py')
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)


@pytest.mark.parametrize('service,body,code,rc,ok', [
    ('dashboard', '{"ok":true}', '200', 0, True),
    ('dashboard', '{"ok":false}', '200', 0, False),
    ('dashboard', '{"ok":"true"}', '200', 0, False),
    ('dashboard', '[]', '200', 0, False),
    ('dashboard', 'not-json', '200', 0, False),
    ('dashboard', '{"ok":true}', '302', 0, False),
    ('dashboard', '{"ok":true}', '200', 7, False),
    ('united_bot', '{"status":"ok"}', '200', 0, True),
    ('united_bot', 'unavailable', '503', 0, False),
    ('united_bot', '', '000', 124, False),
])
def test_http_health_checks_exact_status_and_dashboard_payload(monkeypatch, service, body, code, rc, ok):
    calls = []
    monkeypatch.setattr(R, 'command', lambda args, **kw: calls.append((args, kw)) or (rc, body + '\n' + code))
    assert R.http_health(service)[0] is ok
    args, kw = calls[0]
    assert args[args.index('--noproxy') + 1] == '*'
    assert args[-1] == R.ENDPOINTS[service][0] and kw['timeout'] == 5
    assert R.http_health(service + '.service')[0] is ok


def test_local_probes_have_bounded_timeout_and_no_proxychains(monkeypatch):
    monkeypatch.setenv('LD_PRELOAD', 'fixture-proxychains')
    calls = []
    monkeypatch.setattr(R.subprocess, 'run', lambda args, **kw: calls.append((args, kw)) or
                        SimpleNamespace(returncode=0, stdout='active\n'))
    assert R.service_state('dashboard') == 'active'
    args, kw = calls[0]
    assert args == ['systemctl', 'is-active', 'dashboard']
    assert 'LD_PRELOAD' not in kw['env'] and kw['timeout'] == 6
    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], 6)
    monkeypatch.setattr(R.subprocess, 'run', timeout)
    assert R.service_state('dashboard') == 'unknown'


@pytest.mark.parametrize('state,owner', [('active', 'cross_monitor'), ('inactive', None),
    ('failed', None), ('activating', 'cross_monitor (activating)'), ('unknown', 'cross_monitor (unknown)')])
def test_watchdog_ownership_is_conservative_on_unknown_state(monkeypatch, state, owner):
    monkeypatch.setattr(R, 'service_state', lambda *_: state)
    assert R.recovery_owner('united_bot') == R.recovery_owner('dashboard') == owner
    assert R.recovery_owner('dashboard.service') == owner
    assert R.recovery_owner('vk_bot') is None


@pytest.mark.parametrize('value,recent', [('1 2 9900 1', True), ('1 2 5000 1', False),
    ('0 0 0 0', False), ('broken state', True), ('1 2 11000 1', True)])
def test_bot_watchdog_cooldown_including_corrupted_and_future_state(tmp_path, monkeypatch, value, recent):
    monkeypatch.setattr(R.time, 'time', lambda: 10000)
    path = tmp_path / 'monitor.state'; path.write_text(value)
    assert R.recent_bot_restart(path=path) is recent
    assert not R.recent_bot_restart(path=tmp_path / 'missing')


@pytest.mark.parametrize('rc,value,age', [(0, '500000000', 500), (0, '0', None),
    (0, '1001000000', None), (1, '500000000', None), (0, 'bad', None)])
def test_restart_grace_uses_monotonic_service_start(monkeypatch, rc, value, age):
    monkeypatch.setattr(R.time, 'monotonic', lambda: 1000)
    monkeypatch.setattr(R, 'command', lambda *a, **kw: (rc, value))
    assert R.active_age('dashboard') == age


def test_verify_requires_two_consecutive_http_successes(monkeypatch):
    states = iter([True, False, True, True])
    calls = []
    monkeypatch.setattr(R, 'service_state', lambda *_: 'active')
    monkeypatch.setattr(R, 'http_health', lambda *_: (calls.append(1) or next(states), 'fixture'))
    monkeypatch.setattr(R.time, 'sleep', lambda *_: None)
    assert R.verify('dashboard') == (True, 'fixture')
    assert len(calls) == 4


def test_active_service_with_failed_health_is_not_recovered(monkeypatch):
    calls = []
    monkeypatch.setattr(R, 'service_state', lambda *_: 'active')
    monkeypatch.setattr(R, 'http_health', lambda *_: (calls.append(1) and False, 'HTTP 503'))
    monkeypatch.setattr(R.time, 'sleep', lambda *_: None)
    assert R.verify('dashboard') == (False, 'HTTP 503')
    assert len(calls) == 5
