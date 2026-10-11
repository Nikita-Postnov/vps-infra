"""Only the report produced by this subprocess attempt can affect its result."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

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
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs:
                        SimpleNamespace(returncode=exit_code, stdout='E2E занят', stderr=''))
    rc, report, _ = module.run_once()
    assert rc != 0 and 'unrelated' not in repr(report)
    assert 'E2E занят' in report['fails'][0]


def test_current_attempt_preserves_exact_failure_reason(tmp_path, monkeypatch):
    module = load()
    monkeypatch.setattr(module, 'PY', __import__('sys').executable)
    monkeypatch.setattr(module, 'OUT', str(tmp_path))
    failure = 'vk_web/Мемы: API: /api/memes/online/media→422 (Источник отвечает слишком долго)'
    def run(*args, **kwargs):
        (tmp_path / 'report.json').write_text(json.dumps({
            'run_id': kwargs['env']['E2E_RUN_ID'], 'fails': [failure]}))
        return SimpleNamespace(returncode=1, stdout='', stderr='')
    monkeypatch.setattr(module.subprocess, 'run', run)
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
