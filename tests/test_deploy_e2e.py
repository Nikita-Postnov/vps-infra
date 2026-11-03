"""Install the complete checker between runs and leave live state untouched."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/deploy-e2e.sh'


def run(tmp_path, service='inactive', manual=False, timer=True,
        recheck=None, recheck_result=0):
    target = tmp_path / 'live'
    target.mkdir()
    for name in ('config.json', 'e2e_status.json', 'vk_e2e.py', 'e2e_nightly.py'):
        (target / name).write_text('original ' + name)
    bins = tmp_path / 'bin'
    bins.mkdir()
    calls = tmp_path / 'calls'
    (bins / 'systemctl').write_text('#!/bin/bash\necho "$*" >> "$CALLS"\n'
        'if [ "$1" = start ] && [ "$2" = --no-block ]; then exit "$RECHECK_RESULT"; fi\n'
        'case "$1" in\nis-active) exit "$TIMER_RESULT";;\nshow) echo "$SVC_STATE";;\nesac\n')
    (bins / 'pgrep').write_text('#!/bin/bash\nexit "$PGREP_RESULT"\n')
    for file in bins.iterdir():
        file.chmod(0o755)
    env = dict(os.environ, PATH=str(bins) + ':' + os.environ['PATH'], NPCORE_E2E_DIR=str(target),
        CALLS=str(calls), SVC_STATE=service, PGREP_RESULT='0' if manual else '1',
        TIMER_RESULT='0' if timer else '1', RECHECK_RESULT=str(recheck_result))
    if recheck is not None:
        env['NPCORE_E2E_VERIFY_AFTER_DEPLOY'] = '1' if recheck else '0'
    else:
        env.pop('NPCORE_E2E_VERIFY_AFTER_DEPLOY', None)
    result = subprocess.run(['bash', str(SCRIPT)], env=env, capture_output=True, text=True)
    return result, target, calls.read_text()


def test_installs_all_modules_backs_up_code_and_preserves_state(tmp_path):
    result, target, calls = run(tmp_path)
    assert result.returncode == 0, result.stderr
    for name in ('config.json', 'e2e_status.json'):
        assert (target / name).read_text() == 'original ' + name
    assert 'RequestLog' in (target / 'vk_e2e.py').read_text()
    assert 'class RequestLog' in (target / 'e2e_reporting.py').read_text()
    assert 'E2E_RUN_ID' in (target / 'e2e_nightly.py').read_text()
    assert next(target.glob('e2e-code-backup.*/vk_e2e.py')).read_text() == 'original vk_e2e.py'
    assert 'stop e2e_nightly.timer' in calls and 'start e2e_nightly.timer' in calls
    assert 'start --no-block e2e_nightly.service' in calls
    assert 'e2e_status.json изменится после полного прогона' in result.stdout
    assert not list(target.glob('.e2e-deploy.*'))


def test_active_service_is_never_overwritten_or_stopped(tmp_path):
    result, target, calls = run(tmp_path, service='activating')
    assert result.returncode == 1 and (target / 'vk_e2e.py').read_text() == 'original vk_e2e.py'
    assert 'stop e2e_nightly.service' not in calls and 'start e2e_nightly.timer' in calls
    assert 'start --no-block e2e_nightly.service' not in calls


def test_manual_run_is_never_overwritten(tmp_path):
    result, target, calls = run(tmp_path, manual=True)
    assert result.returncode == 1 and not (target / 'e2e_reporting.py').exists()
    assert 'start e2e_nightly.timer' in calls
    assert 'start --no-block e2e_nightly.service' not in calls


def test_disabled_timer_stays_disabled(tmp_path):
    result, _, calls = run(tmp_path, timer=False)
    assert result.returncode == 0 and 'start e2e_nightly.timer' not in calls
    assert 'start --no-block e2e_nightly.service' not in calls


def test_disabled_timer_allows_explicit_recheck(tmp_path):
    result, target, calls = run(tmp_path, timer=False, recheck=True)
    assert result.returncode == 0, result.stderr
    assert 'start --no-block e2e_nightly.service' in calls
    assert (target / 'e2e_status.json').read_text() == 'original e2e_status.json'


def test_automatic_recheck_can_be_disabled_for_offline_install(tmp_path):
    result, target, calls = run(tmp_path, timer=True, recheck=False)
    assert result.returncode == 0, result.stderr
    assert 'start --no-block e2e_nightly.service' not in calls
    assert (target / 'e2e_status.json').read_text() == 'original e2e_status.json'


def test_recheck_start_failure_does_not_falsify_old_health_status(tmp_path):
    result, target, calls = run(tmp_path, timer=True, recheck_result=1)
    assert result.returncode == 1
    assert 'повторная проверка НЕ запущена' in result.stderr
    assert (target / 'e2e_status.json').read_text() == 'original e2e_status.json'
    assert 'start e2e_nightly.timer' in calls
    assert 'start --no-block e2e_nightly.service' in calls
