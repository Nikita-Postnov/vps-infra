import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
MONITOR = ROOT / "scripts" / "cross_monitor.sh"
SOURCE = MONITOR.read_text(encoding="utf-8")
FUNCTIONS = SOURCE[SOURCE.index("tg_load_state() {"):SOURCE.index("\ntg_load_state\n")]
DEFAULTS = "\n".join(name + "=" + value for name, value in re.findall(
    r"^((?:TG_[A-Z_]+|HEALTH_[A-Z_]+|MAX_AGE))=([0-9]+)$", SOURCE, re.MULTILINE))


@pytest.fixture
def bash():
    executable = os.environ.get("BASH_FOR_TESTS") or shutil.which("bash")
    assert executable, "Bash is required for monitor tests"
    return executable


def _execute(bash, script):
    result = subprocess.run([bash, "--noprofile", "--norc", "-s"], input=script,
                            capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr + result.stdout
    return result


def _simulate(bash, tmp_path, body):
    script = DEFAULTS + "\n" + FUNCTIONS + "\n" + r'''
TEST_DIR=TEST_DIRECTORY
TG_STATE_FILE="$TEST_DIR/state"
TG_HC="$TEST_DIR/heartbeat"
ALERT_LOG="$TEST_DIR/alerts"
RESTART_LOG="$TEST_DIR/restarts"
CURL_LOG="$TEST_DIR/curl"
NOW=1000000
HTTP_CODE=200
API_RC=0
SERVICE_OK=1
SERVICE_AGE=-1
RESTART_RC=0
HEALTH_URL=http://127.0.0.1:9102/healthz
date() { printf '%s\n' "$NOW"; }
send_alert() { printf '%s\n---\n' "$1" >> "$ALERT_LOG"; }
check_tg_api() { return "$API_RC"; }
curl() { printf '%s\n' "$*" >> "$CURL_LOG"; printf '%s' "$HTTP_CODE"; }
systemctl() {
    case "$*" in
        'is-active --quiet united_bot') [ "$SERVICE_OK" -eq 1 ] ;;
        'show united_bot --property=ExecMainStartTimestampMonotonic --value')
            if [ "$SERVICE_AGE" -lt 0 ]; then
                printf '0\n'
            else
                read -r elapsed unused < /proc/uptime
                elapsed=${elapsed%%.*}
                printf '%s\n' "$(( (elapsed - SERVICE_AGE) * 1000000 ))"
            fi ;;
        'restart united_bot') printf '%s\n' "$NOW" >> "$RESTART_LOG"; return "$RESTART_RC" ;;
        *) printf 'Unexpected systemctl call: %s\n' "$*" >&2; return 99 ;;
    esac
}
healthy() { printf '%s' "$NOW" > "$TG_HC"; HTTP_CODE=200; API_RC=0; SERVICE_OK=1; }
broken() { printf '%s' "$((NOW - 500))" > "$TG_HC"; HTTP_CODE=000; API_RC=1; }
healthy
'''.replace("TEST_DIRECTORY", shlex.quote(tmp_path.as_posix())) + "\n" + body
    result = _execute(bash, script)
    alerts_file = tmp_path / "alerts"
    restarts_file = tmp_path / "restarts"
    alerts = [text.strip() for text in alerts_file.read_text(encoding="utf-8").split("\n---\n")
              if text.strip()] if alerts_file.exists() else []
    restarts = [int(value) for value in restarts_file.read_text(encoding="utf-8").splitlines()] \
        if restarts_file.exists() else []
    return alerts, restarts, result


def test_scripts_have_valid_bash_syntax(bash):
    for path in (MONITOR, ROOT / "scripts" / "monitor.sh"):
        result = subprocess.run([bash, "-n", path.as_posix()], capture_output=True, encoding="utf-8")
        assert result.returncode == 0, result.stderr


def test_transient_http_failure_does_not_alert_or_restart(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "HTTP_CODE=000; check_tg_health; healthy; check_tg_health; check_tg_health")
    assert alerts == [] and restarts == []


def test_real_bot_heartbeat_without_newline_is_healthy(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "for iteration in {1..5}; do healthy; check_tg_health; NOW=$((NOW+120)); done")
    assert alerts == [] and restarts == []


def test_combined_failure_is_one_alert_and_one_restart(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "broken; HEALTH_FAILS=2; TG_FILE_FAILS=1; TG_API_FAILS=2; check_tg_health")
    assert len(alerts) == 1 and restarts == [1000000]
    assert "/healthz" in alerts[0] and "heartbeat" in alerts[0] and "Telegram API" in alerts[0]


def test_stale_heartbeat_requires_confirmation(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "printf '%s\\n' 999500 > \"$TG_HC\"; check_tg_health; NOW=1000120; check_tg_health")
    assert len(alerts) == 1 and restarts == [1000120]


def test_network_failure_does_not_restart_healthy_bot(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "for iteration in {1..10}; do healthy; API_RC=1; check_tg_health; NOW=$((NOW+120)); done")
    assert len(alerts) == 1 and restarts == []
    assert "Сетевой сбой" in alerts[0]


def test_service_startup_is_allowed_to_finish(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "broken; SERVICE_AGE=120; for iteration in {1..5}; do check_tg_health; NOW=$((NOW+120)); done")
    assert alerts == [] and restarts == []


def test_monitor_restart_does_not_remove_post_restart_grace(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "broken; HEALTH_FAILS=2; check_tg_health; TG_INCIDENT=0; TG_LAST_RESTART=0; TG_LAST_ALERT=0; TG_RESTARTS=0; tg_load_state; NOW=1000120; check_tg_health")
    assert len(alerts) == 1 and len(restarts) == 1


def test_persistent_failure_has_restart_interval_and_budget(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "for iteration in {1..40}; do broken; check_tg_health; NOW=$((NOW+120)); done")
    assert len(alerts) == 2 and len(restarts) == 2
    assert restarts[1] - restarts[0] >= 1800


def test_long_failure_sends_only_bounded_reminder(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "broken; HEALTH_FAILS=2; check_tg_health; NOW=$((NOW+1800)); broken; HEALTH_FAILS=2; check_tg_health; NOW=$((NOW+21601)); broken; check_tg_health; check_tg_health")
    assert len(restarts) == 2 and len(alerts) == 3
    assert "Лимит авто-рестартов" in alerts[-1]


def test_recovery_requires_two_good_checks_and_is_sent_once(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "broken; HEALTH_FAILS=2; check_tg_health; NOW=$((NOW+601)); healthy; check_tg_health; check_tg_health; check_tg_health")
    assert len(restarts) == 1 and len(alerts) == 2
    assert alerts[-1].startswith("✅")
    assert (tmp_path / "state").read_text().split()[0] == "0"


def test_new_incident_can_restart_after_real_recovery(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "broken; HEALTH_FAILS=2; check_tg_health; NOW=$((NOW+601)); healthy; check_tg_health; check_tg_health; NOW=$((NOW+1800)); broken; check_tg_health; check_tg_health")
    assert len(alerts) == 3 and len(restarts) == 2
    assert (tmp_path / "state").read_text().split()[-1] == "1"


def test_incident_state_survives_a_new_monitor_process(bash, tmp_path):
    _simulate(bash, tmp_path, "broken; HEALTH_FAILS=2; check_tg_health")
    alerts, restarts, _ = _simulate(bash, tmp_path, "tg_load_state; NOW=1000700; broken; HEALTH_FAILS=2; check_tg_health")
    assert len(alerts) == 1 and restarts == [1000000]


def test_malformed_state_is_not_executed(bash, tmp_path):
    marker = tmp_path / "injected"
    (tmp_path / "state").write_text("$(touch " + shlex.quote(marker.as_posix()) + ") 0 0 0\n")
    alerts, restarts, _ = _simulate(bash, tmp_path, "tg_load_state; broken; HEALTH_FAILS=2; check_tg_health")
    assert len(alerts) == 1 and len(restarts) == 1
    assert not marker.exists()


@pytest.mark.parametrize("value", ["not-a-timestamp", "", "2000000", "$(echo injected)"])
def test_invalid_heartbeat_does_not_crash_arithmetic(bash, tmp_path, value):
    body = "printf '%s\\n' " + shlex.quote(value) + " > \"$TG_HC\"; check_tg_health; NOW=$((NOW+120)); check_tg_health"
    alerts, restarts, _ = _simulate(bash, tmp_path, body)
    assert len(alerts) == 1 and len(restarts) == 1


def test_missing_heartbeat_is_a_failure(bash, tmp_path):
    alerts, restarts, result = _simulate(bash, tmp_path, "rm \"$TG_HC\"; check_tg_health; check_tg_health")
    assert len(alerts) == 1 and len(restarts) == 1
    assert "No such file" not in result.stderr


def test_inactive_service_is_detected_even_if_another_process_serves_http(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "SERVICE_OK=0; check_tg_health; check_tg_health; check_tg_health")
    assert len(alerts) == 1 and len(restarts) == 1
    assert "не активен" in alerts[0]


def test_restart_failure_does_not_claim_success(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, "broken; HEALTH_FAILS=2; RESTART_RC=1; check_tg_health; NOW=$((NOW+120)); check_tg_health")
    assert len(alerts) == 1 and len(restarts) == 1
    assert "не удался" in alerts[0] and "Выполнен один рестарт" not in alerts[0]


def test_local_health_probe_bypasses_proxy(bash, tmp_path):
    _simulate(bash, tmp_path, "check_tg_health")
    assert "--noproxy *" in (tmp_path / "curl").read_text()


def test_cannot_restart_without_saving_protection_state(bash, tmp_path):
    alerts, restarts, _ = _simulate(bash, tmp_path, 'TG_STATE_FILE="$TEST_DIR/missing/state"; broken; HEALTH_FAILS=2; check_tg_health')
    assert len(alerts) == 1 and restarts == []
    assert "Авто-рестарт отменён" in alerts[0]


def test_duplicate_monitor_exits_when_lock_is_held(bash, tmp_path):
    marker = tmp_path / "should-not-exist"
    prefix = SOURCE[SOURCE.index("exec 9>"):SOURCE.index("# cross_monitor")]
    prefix = prefix.replace("/run/cross_monitor.lock", shlex.quote((tmp_path / "lock").as_posix()))
    _execute(bash, "flock() { return 1; }\n" + prefix + "\nprintf started > " + shlex.quote(marker.as_posix()))
    assert not marker.exists()


@pytest.mark.parametrize("cross_active", [True, False])
def test_cron_monitor_does_not_restart_telegram_bot(bash, tmp_path, cross_active):
    source = (ROOT / "scripts" / "monitor.sh").read_text(encoding="utf-8")
    block = source[source.index("for SVC in united_bot vk_bot; do"):source.index("# ── Прокси")]
    script = r'''
systemctl() {
    case "$*" in
        'is-active cross_monitor') return CROSS_STATUS ;;
        'is-active vk_bot') return 1 ;;
        'restart vk_bot') printf 'VK restart\n' ;;
        *) printf 'Unexpected systemctl call: %s\n' "$*"; return 99 ;;
    esac
}
sleep() { :; }
send_alert() { printf 'ALERT %s %s\n' "$1" "$2"; }
'''.replace("CROSS_STATUS", "0" if cross_active else "1") + block
    result = _execute(bash, script)
    assert "restart united_bot" not in result.stdout
    assert "VK restart" in result.stdout
    assert ("tg_monitor" in result.stdout) == (not cross_active)
