"""Repeated timer processes preserve incident state and do not spam Telegram."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / 'ai_ops'


@pytest.fixture
def ops(tmp_path, monkeypatch):
    (tmp_path / 'config.json').write_text('{}')
    monkeypatch.setenv('NPCORE_AIOPS_DIR', str(tmp_path))
    monkeypatch.syspath_prepend(str(ROOT))
    spec = importlib.util.spec_from_file_location('ops_test', ROOT / 'ai_ops.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, 'argv', ['ai_ops.py'])
    sent, reports, repairs = [], [], []
    module.original_save_report = module._save_report
    monkeypatch.setattr(module, 'tg_send', lambda text: sent.append(text) or True)
    monkeypatch.setattr(module, 'read_file', lambda *_: '')
    monkeypatch.setattr(module, '_save_report', lambda *args: reports.append(args))
    module.original_first_aid = module.first_aid
    monkeypatch.setattr(module, 'first_aid', lambda *args: repairs.append(args[0]))
    monkeypatch.setattr(module.time, 'sleep', lambda *_: None)
    clock = [10000]
    monkeypatch.setattr(module.time, 'time', lambda: clock[0])
    monkeypatch.setattr(module.runtime_checks, 'command', lambda *a, **kw: (124, ''))

    def run(*codes, advance=180):
        clock[0] += advance
        monkeypatch.setattr(module, 'detect', lambda: (
            [{'code': c, 'text': c} for c in codes], {'groq': '000'}))
        module.main()
        return module.load_state()
    return module, run, sent, reports, repairs


def test_alternating_symptoms_do_not_restart_cooldown(ops):
    _, run, sent, reports, repairs = ops
    run('vpn:down'); run('vpn:down')
    run('vpn:down', 'errors:spike'); run('vpn:down', 'errors:spike')
    run('vpn:down'); run('vpn:down', 'errors:spike'); run('vpn:down', 'errors:spike')
    assert len(sent) == len(reports) == len(repairs) == 2
    # Repair can retry after cooldown; repeating outage produces no new message/report.
    run('vpn:down', advance=2000)
    assert len(repairs) == 3 and len(sent) == len(reports) == 2


def test_transient_healthy_run_does_not_announce_recovery(ops):
    _, run, sent, _, _ = ops
    run('vpn:down'); run('vpn:down'); run(); run('vpn:down'); run('vpn:down')
    assert len(sent) == 1
    run(); state = run()
    assert len(sent) == 2 and 'восстановлено' in sent[-1] and state['incident'] is None
    run('vpn:down'); run('vpn:down')
    assert len(sent) == 3


def test_legacy_state_migrates_without_repeat(ops):
    module, run, sent, _, _ = ops
    module.STATE_F.write_text(json.dumps({'pending': ['vpn:down'],
        'incident': {'sig': 'vpn:down', 'ts': 9900}}))
    run('vpn:down'); run('vpn:down', advance=2000)
    assert sent == []
    assert module.load_state()['incident']['seen'] == ['vpn:down']


def test_failed_delivery_retried_with_cooldown(ops, monkeypatch):
    module, run, sent, _, _ = ops
    monkeypatch.setattr(module, 'tg_send', lambda text: sent.append(text) or False)
    run('vpn:down'); run('vpn:down'); run('vpn:down')
    assert len(sent) == 1
    run('vpn:down', advance=2000)
    assert len(sent) == 2
    monkeypatch.setattr(module, 'tg_send', lambda text: sent.append(text) or True)
    run('vpn:down', advance=2000); run('vpn:down', advance=2000)
    assert len(sent) == 3


def test_external_groq_errors_do_not_restart_vpn(ops, monkeypatch):
    module, *_ = ops
    actions = []
    monkeypatch.setattr(module, 'act_vpn_repick', lambda *args: actions.append('repick'))
    monkeypatch.setattr(module, 'act_restart', lambda *args: actions.append('restart'))
    for code in ('groq:401', 'groq:429', 'groq:500', 'groq:000', 'groq:no-key'):
        module.original_first_aid([{'code': code}], {}, [], {'local_adguard': True})
    module.original_first_aid([{'code': 'vpn:down'}, {'code': 'groq:403'}], {}, [], {'local_adguard': False})
    assert actions == []
    module.original_first_aid([{'code': 'groq:403'}], {}, [], {'local_adguard': True})
    assert actions == ['repick']


def test_concurrent_timer_and_audit_do_not_run_twice(ops):
    import fcntl
    module, run, sent, *_ = ops
    with (module.BASE / 'run.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run('vpn:down')
    assert not module.STATE_F.exists() and sent == []


def test_missing_geolocation_is_not_vpn_failure(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module, 'sh', lambda *a, **k: (0, 'active'))
    monkeypatch.setattr(module, 'recent_errors', lambda *_: [])
    monkeypatch.setattr(module.runtime_checks, 'http_health', lambda *_: (True, 'HTTP 200'))
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **k: {
        'country': None, 'ip': None, 'reachable': True, 'local_adguard': False, 'telegram': '302', 'groq': '403'})
    problems, facts = module.detect()
    assert [p['code'] for p in problems] == ['groq:403']
    assert 'геолокация недоступна' in facts['vpn']


def test_ai_cannot_repick_unused_local_vpn(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module.network_checks, 'proxy_args', lambda **kw: ([], False))
    monkeypatch.setattr(module, 'sh', lambda *a, **kw: pytest.fail('must not restart unused VPN'))
    actions = []
    result = module.act_vpn_repick({}, actions)
    assert 'отказ' in result and actions == []
