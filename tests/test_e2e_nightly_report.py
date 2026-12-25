"""Only the report produced by this subprocess attempt can affect its result."""
import importlib.util
import json
from pathlib import Path

import pytest


def load():
    path = Path(__file__).resolve().parents[1] / 'ai_ops/e2e_nightly.py'
    spec = importlib.util.spec_from_file_location('nightly_report_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('exit_code', [0, 2])
def test_stale_report_is_rejected_after_failed_start(tmp_path, monkeypatch, exit_code):
    module = load()
    monkeypatch.setattr(module, 'PY', __import__('sys').executable)
    monkeypatch.setattr(module, 'OUT', str(tmp_path))
    (tmp_path / 'report.json').write_text(json.dumps({'run_id': 'old', 'fails': ['unrelated old failure']}))
    monkeypatch.setattr(module, 'run_child', lambda run_id:
                        (exit_code, False, 'E2E занят\nNPCORE_E2E_PHASE=network'))
    rc, report, _ = module.run_once()
    assert rc != 0 and 'unrelated' not in repr(report)
    assert 'отчёт не создан' in report['fails'][0] and 'этап: network' in report['fails'][0]


def test_current_attempt_preserves_exact_failure_reason(tmp_path, monkeypatch):
    module = load()
    monkeypatch.setattr(module, 'PY', __import__('sys').executable)
    monkeypatch.setattr(module, 'OUT', str(tmp_path))
    failure = 'vk_web/Мемы: API: /api/memes/online/media→422 (Источник отвечает слишком долго)'
    def run(run_id):
        (tmp_path / 'report.json').write_text(json.dumps({
            'run_id': run_id, 'fails': [failure]}))
        return 1, False, ''
    monkeypatch.setattr(module, 'run_child', run)
    rc, report, _ = module.run_once()
    assert rc == 1 and report['fails'] == [failure]


def test_failed_start_never_sends_a_previous_screenshot(tmp_path, monkeypatch):
    module = load()
    monkeypatch.setattr(module, 'OUT', str(tmp_path))
    monkeypatch.setattr(module, 'STATUS', str(tmp_path / 'status.json'))
    monkeypatch.setattr(module, 'run_once', lambda: (2, {'fails': ['отчёт не создан']}, ''))
    monkeypatch.setattr(module.time, 'sleep', lambda _: None)
    monkeypatch.setattr(module, 'pkg_drift', lambda: {})
    (tmp_path / 'sheet.png').write_bytes(b'previous screenshot')
    sent = []
    monkeypatch.setattr(module, 'tg', lambda method, *args: sent.append(method))
    assert module.main() == 1
    assert sent == ['sendMessage']

def test_launch_failure_still_produces_retryable_report(tmp_path, monkeypatch):
    module = load()
    monkeypatch.setattr(module, 'PY', __import__('sys').executable)
    monkeypatch.setattr(module, 'OUT', str(tmp_path))
    def fail(_):
        raise PermissionError(13, "private command argument must not be reported")
    monkeypatch.setattr(module, 'run_child', fail)
    rc, report, tail = module.run_once()
    assert rc == 2 and 'код ОС 13' in report['fails'][0]
    assert 'private command' not in repr(report)
    assert tail == ''
