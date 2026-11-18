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

    def run(*codes, advance=180, facts=None):
        clock[0] += advance
        monkeypatch.setattr(module, 'detect', lambda: (
            [{'code': c, 'text': c} for c in codes], {'groq': '000', **(facts or {})}))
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
    assert [p['code'] for p in problems] == ['ai:unavailable']
    assert 'геолокация недоступна' in facts['vpn']


def test_ai_cannot_repick_unused_local_vpn(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module.network_checks, 'proxy_args', lambda **kw: ([], False))
    monkeypatch.setattr(module, 'sh', lambda *a, **kw: pytest.fail('must not restart unused VPN'))
    actions = []
    result = module.act_vpn_repick({}, actions)
    assert 'отказ' in result and actions == []


def test_groq_payload_is_bounded_and_keeps_system_policy(ops, monkeypatch):
    module, *_ = ops
    import json
    from types import SimpleNamespace
    captured = []

    def fake_run(args, **kwargs):
        captured.append(json.loads(kwargs['input']))
        return SimpleNamespace(returncode=0, stdout=json.dumps({'choices': [
            {'message': {'role': 'assistant', 'content': 'OK'}}]})
            + '\n__NPCORE_HTTP_STATUS__:200')

    monkeypatch.setattr(module.subprocess, 'run', fake_run)
    monkeypatch.setattr(module, 'read_file', lambda *_: 'test-groq-key')
    original_system = module.SYSTEM
    large_context = 'ИНЦИДЕНТ GROQ 403 ' + 'лог события ' * 1200 + 'ПОСЛЕДНЯЯ ПРОВЕРКА 200'
    result = module.groq_chat([
        {'role': 'system', 'content': original_system},
        {'role': 'user', 'content': large_context}], module.TOOLS)

    assert result['content'] == 'OK'
    body = captured[0]
    assert body['max_tokens'] == 800
    assert body['tools'] == module.TOOLS
    assert module._groq_message_size(body['messages']) <= 4600
    assert body['messages'][0]['content'] == original_system
    assert 'ИНЦИДЕНТ GROQ 403' in body['messages'][1]['content']
    assert 'ПОСЛЕДНЯЯ ПРОВЕРКА 200' in body['messages'][1]['content']


def test_groq_history_compaction_keeps_valid_tool_pairs(ops):
    module, *_ = ops
    messages = [{'role': 'system', 'content': module.SYSTEM},
                {'role': 'user', 'content': 'Инцидент: Groq 403'}]
    for index in range(4):
        call_id = 'call' + str(index)
        messages.extend([
            {'role': 'assistant', 'content': '', 'tool_calls': [
                {'id': call_id, 'type': 'function', 'function': {
                    'name': 'read_log', 'arguments': '{"source":"bot"}'}}]},
            {'role': 'tool', 'tool_call_id': call_id, 'content': 'строка журнала ' * 250}])
    bounded = module._bounded_groq_messages(messages, budget=3100)
    assert module._groq_message_size(bounded) <= 3100
    assert bounded[0] == messages[0]
    calls = [tc['id'] for m in bounded for tc in m.get('tool_calls', [])]
    replies = [m['tool_call_id'] for m in bounded if m['role'] == 'tool']
    assert calls == replies
    assert calls and calls[-1] == 'call3'
    assert len(calls) < 4


def test_groq_tpm_oversize_retries_once_with_smaller_context(ops, monkeypatch):
    module, *_ = ops
    sizes = []

    def fake_raw(messages, tools, choice):
        sizes.append(module._groq_message_size(messages))
        if len(sizes) == 1:
            raise RuntimeError('Groq: Request too large for model on tokens per minute (TPM): Limit 8000, Requested 8569')
        return {'content': 'OK'}

    monkeypatch.setattr(module, '_groq_chat_raw', fake_raw)
    messages = [{'role': 'system', 'content': module.SYSTEM},
                {'role': 'user', 'content': 'инцидент ' + 'логи ' * 6000}]
    assert module.groq_chat(messages, module.TOOLS)['content'] == 'OK'
    assert len(sizes) == 2 and sizes[1] < sizes[0] <= 4600
    assert sizes[1] <= 3000


def test_groq_tpm_oversize_does_not_loop_indefinitely(ops, monkeypatch):
    module, *_ = ops
    calls = []

    def fake_raw(*args):
        calls.append(1)
        raise RuntimeError('Groq: Request too large for model on tokens per minute (TPM), rate limit reached')

    monkeypatch.setattr(module, '_groq_chat_raw', fake_raw)
    with pytest.raises(RuntimeError, match='Request too large'):
        module.groq_chat([{'role': 'system', 'content': module.SYSTEM},
                          {'role': 'user', 'content': 'incident ' * 1000}], module.TOOLS)
    assert len(calls) == 2


def test_groq_short_rate_limit_retry_still_works(ops, monkeypatch):
    module, *_ = ops
    calls = []

    def fake_raw(*args):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('Groq: rate limit, try again in 2.8s')
        return {'content': 'OK'}

    monkeypatch.setattr(module, '_groq_chat_raw', fake_raw)
    assert module.groq_chat([{'role': 'system', 'content': module.SYSTEM},
                             {'role': 'user', 'content': 'Инцидент'}])['content'] == 'OK'
    assert len(calls) == 2


def test_groq_oversize_recognition_is_not_a_vpn_problem(ops):
    module, *_ = ops
    assert module._groq_tpm_oversize('Request too large for model on tokens per minute (TPM)')
    assert not module._groq_tpm_oversize('Groq: HTTP 403')
    assert not module._groq_tpm_oversize('Rate limit reached, try again in 3s')

def test_groq_403_with_authenticated_openrouter_is_warning_not_incident(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module, 'sh', lambda *a, **k: (0, 'active'))
    monkeypatch.setattr(module, 'recent_errors', lambda *_: [])
    monkeypatch.setattr(module.runtime_checks, 'http_health', lambda *_: (True, 'HTTP 200'))
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **k: {
        'country': 'NL', 'ip': '1.1.1.1', 'reachable': True,
        'local_adguard': True, 'telegram': '302', 'groq': '403', 'openrouter': '200'})
    problems, facts = module.detect()
    assert problems == []
    assert facts['ai_provider'] == 'openrouter'
    assert facts['external_warnings'] == ['Groq: HTTP 403 — внешний отказ в доступе']


def test_provider_snapshot_saved_when_only_external_warning_remains(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module, 'detect', lambda: ([], {
        'groq': '403', 'openrouter': '200', 'ai_provider': 'openrouter',
        'external_warnings': ['Groq: HTTP 403 — внешний отказ в доступе']}))
    module.main()
    state = module.load_state()
    assert state['pending'] == []
    assert state['providers']['groq_http'] == '403'
    assert state['providers']['openrouter_http'] == '200'
    assert state['providers']['active'] == 'openrouter'
    assert state['providers']['checked_at'] > 0

def test_groq_recovery_selects_primary_again(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module, 'sh', lambda *a, **k: (0, 'active'))
    monkeypatch.setattr(module, 'recent_errors', lambda *_: [])
    monkeypatch.setattr(module.runtime_checks, 'http_health', lambda *_: (True, 'HTTP 200'))
    status = {'groq': '403'}
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **k: {
        'country': 'NL', 'ip': '1.1.1.1', 'reachable': True,
        'local_adguard': True, 'telegram': '302',
        'groq': status['groq'], 'openrouter': '200'})
    _, first = module.detect()
    assert first['ai_provider'] == 'openrouter'
    status['groq'] = '200'
    problems, recovered = module.detect()
    assert not problems
    assert recovered['ai_provider'] == 'groq'
    assert recovered['external_warnings'] == []


def test_unavailable_primary_and_fallback_is_real_issue(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module, 'sh', lambda *a, **k: (0, 'active'))
    monkeypatch.setattr(module, 'recent_errors', lambda *_: [])
    monkeypatch.setattr(module.runtime_checks, 'http_health', lambda *_: (True, 'HTTP 200'))
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **k: {
        'country': 'NL', 'ip': '1.1.1.1', 'reachable': True,
        'local_adguard': True, 'telegram': '302',
        'groq': '403', 'openrouter': '401'})
    problems, facts = module.detect()
    assert [p['code'] for p in problems] == ['ai:unavailable']
    assert facts['ai_provider'] == 'unavailable'
