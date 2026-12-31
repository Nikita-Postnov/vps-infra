"""Delayed responses keep their request origin; error bodies do not leak tokens."""
import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('e2e_reporting', ROOT / 'ai_ops/e2e_reporting.py')
reporting = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reporting)


def test_late_response_belongs_to_memes_and_remains_a_failure():
    log = reporting.RequestLog()
    log.start(1, 'GET', 'http://localhost/api/memes/online/media?token=SECRET&tgauth=AUTH', 'Мемы', 10)
    log.start(2, 'GET', 'http://localhost/api/dev', 'Разработка', 11)
    log.finish(2, 200, 12)
    log.finish(1, 422, 15, {'detail': 'Источник недоступен. Открыть оригинал'})
    assert log.failures() == {'Мемы': ['/api/memes/online/media→422 (Источник недоступен. Открыть оригинал)']}
    assert reporting.api_tuple(log.for_phase('Мемы')[0]) == ('GET', '/api/memes/online/media', 422, 5000)
    assert log.for_phase('Разработка')[0]['status'] == 200
    assert 'SECRET' not in repr(log.records) and 'AUTH' not in repr(log.records)


def test_expired_tokens_are_failures_and_echoed_validation_inputs_are_not_reported():
    path = '/api/memes/online/media'
    assert reporting.response_detail(path, {'detail': 'Обновить поиск: ссылка устарела или недоступна'})
    assert reporting.response_detail(path, {'detail': [{'input': 'SECRET', 'loc': ['query', 'token']}]}) == 'Ошибка проверки параметров запроса'
    assert reporting.response_detail(path, {'detail': 'https://secret.example/?token=SECRET'}) == ''
    assert reporting.response_detail('/api/storage', {'detail': 'private record'}) == ''
    assert 'HTTP 503' in reporting.response_detail(path, {'detail':
        'Источник временно недоступен (HTTP 503). Открыть оригинал'})


def test_aborted_requests_are_discarded_and_unfinished_requests_fail_in_their_original_phase():
    log = reporting.RequestLog()
    log.start(1, 'GET', 'http://localhost/api/memes/online/media', 'Мемы', 10)
    log.start(2, 'GET', 'http://localhost/api/memes/online/media', 'Мемы', 10)
    log.discard(1)
    log.expire_pending(50)
    assert not log.pending and len(log.records) == 1
    assert log.records[0]['status'] == 0 and 'Мемы' in log.failures()
    assert 'Ответ не получен' in log.failures()['Мемы'][0]


def runner_callbacks():
    """Execute the actual event handlers without importing the live-only runner."""
    tree = ast.parse((ROOT / 'ai_ops/vk_e2e.py').read_text())
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'run_mode')
    definitions = [n for n in run.body if isinstance(n, ast.FunctionDef) and n.name in ('is_app', 'on_req', 'on_done')]
    st = dict(inflight={}, hdr=None, api=[], app_failed=[], ext_failed=[], phase='Мемы', requests=reporting.RequestLog())
    env = dict(st=st, APP_HOSTS={'localhost'}, urllib=urllib, time=SimpleNamespace(time=lambda: 10))
    exec(compile(ast.Module(body=definitions, type_ignores=[]), '<runner callbacks>', 'exec'), env)
    return st, env


def test_real_runner_callbacks_capture_error_after_switching_tabs():
    st, env = runner_callbacks()
    response = SimpleNamespace(status=422, headers={'content-type': 'application/json'},
        json=lambda: {'detail': 'Источник не отдаёт файл. Открыть оригинал'})
    rq = SimpleNamespace(url='http://localhost/api/memes/online/media?token=SECRET',
                         method='GET', headers={}, response=lambda: response)
    env['on_req'](rq)
    st['phase'] = 'Разработка'
    env['on_done'](rq)
    assert not st['inflight']
    assert st['requests'].failures() == {'Мемы': [
        '/api/memes/online/media→422 (Источник не отдаёт файл. Открыть оригинал)']}


def test_real_runner_handles_network_failures_and_intentional_cancellation():
    st, env = runner_callbacks()
    for error in ('net::ERR_ABORTED', 'net::ERR_CONNECTION_RESET'):
        rq = SimpleNamespace(url='http://localhost/api/memes/online/media?token=SECRET',
                             method='GET', headers={}, failure=error)
        env['on_req'](rq)
        st['phase'] = 'Разработка'
        env['on_done'](rq, True)
        st['phase'] = 'Мемы'
    assert len(st['requests'].records) == 1
    assert st['requests'].records[0]['status'] == 0
    assert list(st['requests'].failures()) == ['Мемы']


def test_runner_finalization_keeps_a_response_that_arrives_after_all_tabs():
    st, env = runner_callbacks()
    response = SimpleNamespace(status=422, headers={'content-type': 'application/json'},
        json=lambda: {'detail': 'Источник отвечает слишком долго'})
    rq = SimpleNamespace(url='http://localhost/api/memes/online/media?token=SECRET',
                         method='GET', headers={}, response=lambda: response)
    env['on_req'](rq)
    st['phase'] = 'Разработка'
    result = {'tabs': [{'label': 'Мемы'}, {'label': 'Разработка'}], 'ok': True}
    failures = []
    env.update(R=result, key='vk_web', api_tuple=reporting.api_tuple,
        wait_idle=lambda _: env['on_done'](rq), fail=failures.append,
        ctx=SimpleNamespace(close=lambda: None))
    tree = ast.parse((ROOT / 'ai_ops/vk_e2e.py').read_text())
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'run_mode')
    start = next(i for i, n in enumerate(run.body) if isinstance(n, ast.Expr)
        and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name)
        and n.value.func.id == 'wait_idle')
    tail = [n for n in run.body[start:] if not isinstance(n, ast.Return)]
    exec(compile(ast.Module(body=tail, type_ignores=[]), '<runner finalization>', 'exec'), env)
    assert not result['ok']
    assert result['tabs'][0]['bad_api'] == [
        '/api/memes/online/media→422 (Источник отвечает слишком долго)']
    assert result['tabs'][1]['bad_api'] == []
    assert failures == ['vk_web/Мемы: API: /api/memes/online/media→422 (Источник отвечает слишком долго)']


def test_runner_guest_denial_expected_only_after_intercepted_session_and_exact_detail():
    for mocked, method, status, detail, expected in (
        (True, 'GET', 401, 'not_signed_in', True),
        (False, 'GET', 401, 'not_signed_in', False),
        (True, 'GET', 401, 'other_error', False),
        (True, 'GET', 503, 'not_signed_in', False),
        (True, 'POST', 401, 'not_signed_in', False),
        (True, 'GET', 401, 'wrong_detail', False),
    ):
        st, env = runner_callbacks()
        st['phase'] = 'Игра'
        st['runner_launch_mocked'] = 'Игра' if mocked else False
        response = SimpleNamespace(status=status, headers={'content-type': 'application/json'},
            json=lambda: {'detail': detail})
        rq = SimpleNamespace(url='http://localhost/api/nprunner/v2/state', method=method,
            headers={}, response=lambda: response)
        env['on_req'](rq)
        env['on_done'](rq)
        record = st['requests'].records[0]
        assert bool(record.get('expected')) == expected
        assert record['status'] == status
        assert bool(st['requests'].failures()) != expected
