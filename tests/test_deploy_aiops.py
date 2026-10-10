"""Code deployment preserves live state/config and refuses concurrent audits."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/deploy-aiops.sh'


def run(tmp_path, active=False, manual=False):
    target = tmp_path / 'live'
    target.mkdir()
    for name in ('config.json', 'state.json', 'reports.jsonl', 'ai_ops.py'):
        (target / name).write_text('original ' + name)
    bins = tmp_path / 'bin'; bins.mkdir()
    calls = tmp_path / 'calls'
    (bins / 'systemctl').write_text('#!/bin/bash\necho "$*" >> "$CALLS"\n'
        'case "$1" in\nis-active) exit 0;;\nshow) echo "$SVC_STATE";;\nesac\n')
    (bins / 'pgrep').write_text('#!/bin/bash\nexit "$PGREP_RESULT"\n')
    for file in bins.iterdir():
        file.chmod(0o755)
    env = dict(os.environ, PATH=str(bins) + ':' + os.environ['PATH'], NPCORE_AIOPS_DIR=str(target),
               CALLS=str(calls), SVC_STATE='activating' if active else 'inactive', PGREP_RESULT='0' if manual else '1')
    result = subprocess.run(['bash', str(SCRIPT)], env=env, capture_output=True, text=True, check=False)
    return result, target, calls.read_text()


def test_installs_runtime_checks_and_keeps_live_data(tmp_path):
    result, target, calls = run(tmp_path)
    assert result.returncode == 0, result.stderr
    for name in ('config.json', 'state.json', 'reports.jsonl'):
        assert (target / name).read_text() == 'original ' + name
    assert 'def main()' in (target / 'ai_ops.py').read_text()
    assert 'def probe(' in (target / 'network_checks.py').read_text()
    assert 'def http_health(' in (target / 'runtime_checks.py').read_text()
    assert next(target.glob('code-backup.*/ai_ops.py')).read_text() == 'original ai_ops.py'
    assert 'stop ai_ops.timer' in calls and 'start ai_ops.timer' in calls
    assert not list(target.glob('.deploy.*'))


def test_running_timer_service_is_never_killed_or_overwritten(tmp_path):
    result, target, calls = run(tmp_path, active=True)
    assert result.returncode == 1 and (target / 'ai_ops.py').read_text() == 'original ai_ops.py'
    assert 'start ai_ops.timer' in calls and 'stop ai_ops.service' not in calls


def test_running_manual_audit_is_never_overwritten(tmp_path):
    result, target, calls = run(tmp_path, manual=True)
    assert result.returncode == 1 and not (target / 'network_checks.py').exists()
    assert 'start ai_ops.timer' in calls
