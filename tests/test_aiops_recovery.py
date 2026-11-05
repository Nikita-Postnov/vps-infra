"""Real action gates, durable budgets and incident flows; no VPS/network mutations."""
import json
import sys

import pytest

from test_aiops_incidents import ops  # noqa: F401 -- shared isolated module fixture


def prepare(ops, monkeypatch, service='dashboard', status='failed', health=False, age=1000):
    module, *_ = ops
    module.CONFIRMED = {'svc:' + service, 'health:' + service}
    monkeypatch.setattr(module.runtime_checks, 'recovery_owner', lambda *_: None)
    monkeypatch.setattr(module.runtime_checks, 'recent_bot_restart', lambda *_: False)
    monkeypatch.setattr(module.runtime_checks, 'service_state', lambda *_: status)
    monkeypatch.setattr(module.runtime_checks, 'http_health', lambda *_: (health, 'fixture'))
    monkeypatch.setattr(module.runtime_checks, 'active_age', lambda *_: age)
    monkeypatch.setattr(module.runtime_checks, 'verify', lambda *_: (True, 'HTTP 200'))
    commands = []
    monkeypatch.setattr(module, 'sh', lambda command, **kw: commands.append(command) or (0, ''))
    return module, commands


def test_restart_budget_is_durable_before_command_and_verified_after(ops, monkeypatch):
    module, _ = prepare(ops, monkeypatch)
    state, actions = {}, []
    def execute(command, **kw):
        saved = module.load_state()
        assert len(saved['actions']) == len(saved['restarts']['dashboard']) == 1
        assert saved['history'][-1]['status'] == 'started'
        return 0, ''
    monkeypatch.setattr(module, 'sh', execute)
    result = module.act_restart('dashboard', state, actions)
    assert 'восстановление подтверждено' in result
    record = module.load_state()['history'][-1]
    assert record['verified'] and record['status'] == 'verified'
    assert actions == [result]


@pytest.mark.parametrize('status,health,age', [
    ('active', True, 1000), ('activating', False, 1000), ('deactivating', False, 1000),
    ('unknown', False, 1000), ('active', False, 30), ('active', False, None),
])
def test_no_restart_when_recovered_transitioning_or_starting(ops, monkeypatch, status, health, age):
    module, commands = prepare(ops, monkeypatch, status=status, health=health, age=age)
    assert 'отказ' in module.act_restart('dashboard', {}, [])
    assert commands == [] and not module.STATE_F.exists()


def test_running_but_unresponsive_dashboard_can_be_recovered(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch, status='active')
    assert 'подтверждено' in module.act_restart('dashboard', {}, [])
    assert commands == ['systemctl restart dashboard']


def test_existing_watchdog_owns_recovery_and_retains_cooldown(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch, 'united_bot')
    monkeypatch.setattr(module.runtime_checks, 'recovery_owner', lambda *_: 'cross_monitor')
    assert 'cross_monitor' in module.act_restart('united_bot', {}, [])
    monkeypatch.setattr(module.runtime_checks, 'recovery_owner', lambda *_: None)
    monkeypatch.setattr(module.runtime_checks, 'recent_bot_restart', lambda *_: True)
    assert 'интервал' in module.act_restart('united_bot', {}, [])
    assert commands == []


def test_unconfirmed_llm_requests_arbitrary_services_and_doctor_are_rejected(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch)
    module.CONFIRMED = {'errors:spike'}
    for service in ('dashboard', 'ssh', 'dashboard; touch /tmp/bad', '--user'):
        result = module.act_restart(service, {}, [])
        assert 'отказ' in result or 'запрещено' in result
    assert 'отказ' in module.run_tool('run_doctor', {}, {}, [], [0])
    assert 'run_doctor' not in [tool['function']['name'] for tool in module.TOOLS]
    assert commands == []


def test_failed_state_write_prevents_any_action(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch)
    monkeypatch.setattr(module, 'save_state', lambda *_: False)
    assert 'не удалось сохранить' in module.act_restart('dashboard', {}, [])
    assert commands == []


@pytest.mark.parametrize('rc,healthy', [(0, False), (1, True), (124, False)])
def test_failed_restart_never_claims_success_or_repeats_in_same_run(ops, monkeypatch, rc, healthy):
    module, _ = prepare(ops, monkeypatch)
    calls = []
    monkeypatch.setattr(module, 'sh', lambda *a, **kw: calls.append(a) or (rc, ''))
    monkeypatch.setattr(module.runtime_checks, 'verify', lambda *_: (healthy, 'fixture'))
    state, actions = {}, []
    assert 'не подтверждено' in module.act_restart('dashboard', state, actions)
    assert 'уже пробовали' in module.act_restart('dashboard', state, actions)
    record = module.load_state()['history'][-1]
    assert record['status'] == 'failed' and not record['verified'] and len(calls) == 1


def test_hour_and_per_service_limits_survive_new_process_state(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch)
    state = {'actions': [module.time.time()] * module.MAX_ACTIONS_HOUR}
    assert 'лимит' in module.act_restart('dashboard', state, [])
    state = {'restarts': {'dashboard': [module.time.time()] * module.MAX_RESTARTS_SVC_HOUR}}
    assert 'лимит' in module.act_restart('dashboard', state, [])
    assert commands == []


def test_maximum_actions_per_check_covers_first_aid_and_ai_together(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch)
    state = {}
    for service in ('dashboard', 'vk_bot', 'nginx', 'tg_userbot'):
        module.CONFIRMED.add('svc:' + service)
        module.act_restart(service, state, [])
    assert len(commands) == module.MAX_CHECK_ACTIONS == 3


def test_force_is_a_readonly_audit_even_without_dry_flag(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch)
    original = module.original_first_aid
    monkeypatch.setattr(module, 'first_aid', original)
    monkeypatch.setattr(sys, 'argv', ['ai_ops.py', '--force'])
    monkeypatch.setattr(module, 'detect', lambda: ([{'code': 'svc:dashboard', 'text': 'offline'}], {'groq': '000'}))
    before = {'pending': ['svc:dashboard'], 'actions': [1], 'incident': {'sig': 'svc:dashboard'}}
    module.STATE_F.write_text(json.dumps(before))
    module.main()
    assert module.DRY and module.READONLY
    assert module.load_state() == before and commands == []


def test_confirmed_http_failure_flows_through_first_aid_and_recovery_report(ops, monkeypatch):
    module, _, sent, reports, _ = ops
    _, commands = prepare(ops, monkeypatch, status='active')
    monkeypatch.setattr(module, 'first_aid', module.original_first_aid)
    outcome = [False]
    def detect():
        return ([] if outcome[0] else [{'code': 'health:dashboard', 'text': 'HTTP 000'}], {'groq': '000'})
    def restart(command, **kw):
        commands.append(command)
        outcome[0] = True
        return 0, ''
    monkeypatch.setattr(module, 'detect', detect)
    monkeypatch.setattr(module, 'sh', restart)
    module.main()
    assert commands == [] and sent == []
    module.main()
    assert commands == ['systemctl restart dashboard']
    assert len(sent) == 1 and 'подтверждено' in sent[0]
    module.main()
    assert 'восстановлено' in sent[-1] and module.load_state()['incident'] is None
    assert len(commands) == 1 and len(reports) == 2


@pytest.mark.parametrize('groq', ['200', '401', '429', '500', '000', 'no-key'])
def test_vpn_never_changes_for_unconfirmed_or_changed_cause(ops, monkeypatch, groq):
    module, commands = prepare(ops, monkeypatch)
    module.CONFIRMED = {'groq:403'}
    monkeypatch.setattr(module.network_checks, 'proxy_args', lambda **kw: ([], True))
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **kw: {'groq': groq, 'local_adguard': True})
    assert 'отказ' in module.act_vpn_repick({}, [])
    assert commands == []


@pytest.mark.parametrize('after_code,rc,verified', [('200', 0, True), ('403', 0, False), ('200', 1, False)])
def test_vpn_result_is_verified_and_attempt_persisted(ops, monkeypatch, after_code, rc, verified):
    module, _ = prepare(ops, monkeypatch)
    module.CONFIRMED = {'groq:403'}
    monkeypatch.setattr(module.network_checks, "curl", lambda *args, **kwargs: "000")
    monkeypatch.setattr(module.network_checks, 'proxy_args', lambda **kw: ([], True))
    responses = iter([{'groq': '403', 'local_adguard': True},
                      {'groq': after_code, 'telegram': '302', 'reachable': True}])
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **kw: next(responses))
    def execute(*a, **kw):
        assert module.load_state()['history'][-1]['status'] == 'started'
        return rc, ''
    monkeypatch.setattr(module, 'sh', execute)
    module.act_vpn_repick({}, [])
    assert module.load_state()['history'][-1]['verified'] is verified


def test_tool_errors_are_bounded_without_crashing_the_agent(ops):
    module, *_ = ops
    for args in ([], None, {'lines': {}}, {'lines': 'NaN'}, {'source': []}):
        assert module.run_tool('read_log', args, {}, [], [0])


def test_private_keys_and_json_tokens_are_masked_in_context_and_reports(ops):
    module, *_ = ops
    value = '{"private_key":"-----BEGIN PRIVATE KEY-----\\nSECRET\\n-----END PRIVATE KEY-----", "access_token":"secret-value"}'
    masked = module.mask(value)
    assert 'SECRET' not in masked and 'secret-value' not in masked
    assert 'key-material' not in module.mask('-----BEGIN PRIVATE KEY-----\nkey-material\n-----END PRIVATE KEY-----')
    module.original_save_report('fixture', [{'text': value}], [value], [{'text': value}], value, False)
    report = module.REPORTS_F.read_text()
    assert 'SECRET' not in report and 'secret-value' not in report
    assert json.loads(report)['sig'] == 'fixture'


@pytest.mark.parametrize('route_local,reachable,commands_expected', [(False, False, 0), (True, True, 0), (True, False, 1)])
def test_local_vpn_outage_requires_current_failure_and_verifies_network(ops, monkeypatch, route_local, reachable, commands_expected):
    module, commands = prepare(ops, monkeypatch, 'adguardvpn', status='active')
    module.CONFIRMED = {'vpn:down'}
    monkeypatch.setattr(module.network_checks, "curl", lambda *args, **kwargs: "000")
    monkeypatch.setattr(module.network_checks, 'proxy_args', lambda **kw: ([], route_local))
    answers = iter([{'reachable': reachable}, {'reachable': True}])
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **kw: next(answers))
    module.act_restart('adguardvpn', {}, [])
    assert len(commands) == commands_expected
    if commands_expected:
        assert module.load_state()['history'][-1]['verified']


def test_detector_includes_http_readiness_and_existing_recovery_owner(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module, 'SERVICES', ['dashboard', 'united_bot'])
    monkeypatch.setattr(module, 'sh', lambda cmd, **kw: (0, 'active' if cmd.startswith('systemctl') else '0'))
    monkeypatch.setattr(module, 'recent_errors', lambda *_: [])
    monkeypatch.setattr(module.network_checks, 'probe', lambda *a, **kw: {
        'country': 'NL', 'ip': 'fixture-ip', 'reachable': True, 'local_adguard': True,
        'telegram': '302', 'groq': '200'})
    monkeypatch.setattr(module.runtime_checks, 'http_health',
        lambda svc: (svc == 'united_bot', 'HTTP 200' if svc == 'united_bot' else 'HTTP 503'))
    monkeypatch.setattr(module.runtime_checks, 'recovery_owner', lambda *_: 'cross_monitor')
    problems, facts = module.detect()
    assert [p['code'] for p in problems] == ['health:dashboard']
    assert facts['svc:dashboard'] == 'active' and facts['health:dashboard'] == 'HTTP 503'
    assert 'recovery:dashboard = cross_monitor' in module.fmt_facts(facts)


def test_existing_outage_does_not_claim_groq_is_down_when_analysis_is_skipped(ops, monkeypatch):
    module, run, sent, *_ = ops
    monkeypatch.setattr(module, 'tg_send', lambda text: sent.append(text) or False)
    run('vpn:down'); run('vpn:down')
    monkeypatch.setattr(module, 'detect', lambda: ([{'code': 'vpn:down', 'text': 'outage'}], {'groq': '200'}))
    monkeypatch.setattr(module, 'agent', lambda *a: pytest.fail('no second AI request for an unchanged outage'))
    monkeypatch.setattr(module.time, 'time', lambda: 20000)
    module._main()
    assert len(sent) == 2
    assert 'Повторная проверка' in sent[-1] and 'Groq недоступен' not in sent[-1]


def test_aiops_will_not_rotate_healthy_telegram_for_groq_403(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch, "adguardvpn", status="active")
    module.CONFIRMED = {"groq:403"}
    monkeypatch.setattr(module.network_checks, "proxy_args", lambda **kw: ([], True))
    monkeypatch.setattr(module.network_checks, "probe", lambda *a, **kw: {
        "groq": "403", "local_adguard": True, "telegram": "302",
    })
    monkeypatch.setattr(module.network_checks, "curl", lambda *a, **kw: "302")
    result = module.act_vpn_repick({}, [])
    assert "Telegram работает" in result and commands == []


def test_aiops_will_not_restart_healthy_adguard(ops, monkeypatch):
    module, commands = prepare(ops, monkeypatch, "adguardvpn", status="active")
    monkeypatch.setattr(module.network_checks, "curl", lambda *a, **kw: "302")
    result = module.act_restart("adguardvpn", {}, [])
    assert "Telegram отвечает" in result and commands == []
