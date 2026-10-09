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


def _memory_simulate(bash, tmp_path, body):
    function = "\n".join(re.findall(
        r"^(?:memory_load_state|memory_save_state|check_memory_limits)\(\) \{[\s\S]*?^\}$", SOURCE, re.MULTILINE))
    function = function.replace("/root/cross_monitor.log", '"$TEST_DIR/monitor.log"')
    defaults = "\n".join(name + "=" + value for name, value in re.findall(
        r"^((?:MEM_[A-Z_]+))=([0-9]+)$", SOURCE, re.MULTILINE))
    script = defaults + "\n" + function + "\n" + r'''
TEST_DIR=TEST_DIRECTORY
ALERT_LOG="$TEST_DIR/alerts"
MEM_WATCH_SERVICES="united_bot"
MEM_STATE_FILE="$TEST_DIR/memory.state"
declare -A MEM_ALERT_LEVEL MEM_LOW_RUNS
NOW=1000000
MEMORY_HIGH=1073741824
MEMORY_CURRENT=994615296
date() { printf '%s\n' "$NOW"; }
send_alert() { printf '%s\n---\n' "$1" >> "$ALERT_LOG"; }
systemctl() {
    printf '%s\n' "$*" >> "$TEST_DIR/systemctl"
    case "$*" in
        'show united_bot.service -p MemoryHigh --value'|'show vk_bot.service -p MemoryHigh --value')
            printf '%s\n' "$MEMORY_HIGH" ;;
        'show united_bot.service -p MemoryCurrent --value'|'show vk_bot.service -p MemoryCurrent --value')
            printf '%s\n' "$MEMORY_CURRENT" ;;
        *) printf 'Unexpected systemctl call: %s\n' "$*" >&2; return 99 ;;
    esac
}
curl() { printf 'Network is forbidden\n' >&2; return 99; }
memory_load_state
'''.replace("TEST_DIRECTORY", shlex.quote(tmp_path.as_posix())) + "\n" + body
    result = _execute(bash, script)
    assert result.stderr == ""
    assert all(command.startswith("show ") for command in (tmp_path / "systemctl").read_text().splitlines())
    alerts_file = tmp_path / "alerts"
    alerts = [text.strip() for text in alerts_file.read_text(encoding="utf-8").split("\n---\n")
              if text.strip()] if alerts_file.exists() else []
    return alerts


def test_memory_warning_reports_snapshot_without_unsafe_advice(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, "check_memory_limits")
    assert len(alerts) == 1
    assert "united_bot" in alerts[0] and "MemoryHigh (92%)" in alerts[0]
    assert "948 МиБ из 1024 МиБ" in alerts[0]
    assert "файловый кэш" in alerts[0] and "не доказывает утечку или зависание" in alerts[0]
    assert "memory.events" in alerts[0] and "memory.pressure" in alerts[0]
    assert "Проверка не меняет лимиты и не перезапускает сервис" in alerts[0]
    for forbidden in ("300M", "sed -i", "daemon-reload", "systemctl restart", "состояние D", "помогает простой рестарт"):
        assert forbidden not in alerts[0]


@pytest.mark.parametrize("percent", [89, 90, 92, 100])
def test_memory_warning_keeps_existing_threshold(bash, tmp_path, percent):
    alerts = _memory_simulate(bash, tmp_path,
                              f"MEMORY_HIGH=104857600; MEMORY_CURRENT=$((MEMORY_HIGH * {percent} / 100)); check_memory_limits")
    assert len(alerts) == (1 if percent >= 90 else 0)


@pytest.mark.parametrize(("high", "current"), [
    ("infinity", "994615296"), ("[not set]", "994615296"), ("", "994615296"),
    ("0", "994615296"), ("1073741824", "[not set]"), ("1073741824", ""), ("1073741824", "0"),
])
def test_memory_warning_skips_unavailable_or_unlimited_values(bash, tmp_path, high, current):
    alerts = _memory_simulate(bash, tmp_path,
                              f"MEMORY_HIGH={shlex.quote(high)}; MEMORY_CURRENT={shlex.quote(current)}; check_memory_limits")
    assert alerts == []


def test_memory_warning_does_not_repeat_for_unchanged_usage(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path,
                              "check_memory_limits; NOW=$((NOW+3599)); check_memory_limits; NOW=$((NOW+1)); check_memory_limits")
    assert len(alerts) == 1


def test_memory_warning_incidents_are_separate_per_service(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, 'MEM_WATCH_SERVICES="united_bot vk_bot"; check_memory_limits; check_memory_limits')
    assert len(alerts) == 2
    assert "united_bot" in alerts[0] and "vk_bot" in alerts[1]


def test_memory_warning_state_is_loaded_at_monitor_start(bash):
    assert "\ntg_load_state\nmemory_load_state\n\nwhile true; do" in SOURCE
    assert "MEM_STATE_FILE=/run/cross_monitor_memory.state" in SOURCE


def test_memory_warning_survives_monitor_restart(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, """
check_memory_limits
unset MEM_ALERT_LEVEL MEM_LOW_RUNS
declare -A MEM_ALERT_LEVEL MEM_LOW_RUNS
memory_load_state
NOW=$((NOW+7200))
check_memory_limits
"""
    )
    assert len(alerts) == 1
    assert (tmp_path / "memory.state").read_text().strip() == "united_bot 1 0"
    assert not list(tmp_path.glob("memory.state.*"))


def test_memory_warning_does_not_repeat_for_days_or_clock_changes(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path,
                              "check_memory_limits; NOW=$((NOW+864000)); check_memory_limits; NOW=1; check_memory_limits")
    assert len(alerts) == 1


def test_memory_warning_escalates_once_when_high_is_reached(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, """
check_memory_limits
MEMORY_CURRENT=$MEMORY_HIGH
check_memory_limits
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 120 / 100))
check_memory_limits
"""
    )
    assert len(alerts) == 2
    assert "достигла порога MemoryHigh" in alerts[1] and "MemoryHigh (100%)" in alerts[1]
    assert (tmp_path / "memory.state").read_text().strip() == "united_bot 2 0"


def test_memory_warning_does_not_repeat_when_usage_fluctuates_above_recovery(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, """
MEMORY_CURRENT=$MEMORY_HIGH
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 89 / 100))
check_memory_limits
MEMORY_CURRENT=$MEMORY_HIGH
check_memory_limits
"""
    )
    assert len(alerts) == 1


@pytest.mark.parametrize(("percent", "expected"), [(84, 2), (85, 1), (89, 1)])
def test_memory_warning_rearms_only_after_confirmed_recovery(bash, tmp_path, percent, expected):
    alerts = _memory_simulate(bash, tmp_path, f"""
MEMORY_HIGH=104857600
MEMORY_CURRENT=$((MEMORY_HIGH * 92 / 100))
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * {percent} / 100))
check_memory_limits
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 92 / 100))
check_memory_limits
"""
    )
    assert len(alerts) == expected


def test_memory_warning_one_low_sample_does_not_start_new_episode(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, """
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 84 / 100))
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 92 / 100))
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 84 / 100))
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 92 / 100))
check_memory_limits
"""
    )
    assert len(alerts) == 1


def test_memory_warning_recovery_count_survives_monitor_restart(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, """
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 84 / 100))
check_memory_limits
unset MEM_ALERT_LEVEL MEM_LOW_RUNS
declare -A MEM_ALERT_LEVEL MEM_LOW_RUNS
memory_load_state
check_memory_limits
MEMORY_CURRENT=$((MEMORY_HIGH * 92 / 100))
check_memory_limits
"""
    )
    assert len(alerts) == 2


def test_memory_warning_missing_metrics_do_not_clear_an_incident(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, """
check_memory_limits
MEMORY_CURRENT=0
check_memory_limits
check_memory_limits
MEMORY_CURRENT=994615296
check_memory_limits
"""
    )
    assert len(alerts) == 1


@pytest.mark.parametrize(("state", "expected"), [
    ("united_bot 1 0\n", 0), ("united_bot 2 0", 0),
    ("united_bot 8 0\n", 1), ("united_bot 1 2\n", 1),
    ("united_bot 1 0 extra\n", 1), ("unknown_service 1 0\n", 1),
    ("united_bot $(touch \"$TEST_DIR/owned\") 0\n", 1), ("broken data\n", 1),
])
def test_memory_warning_loads_only_valid_known_service_state(bash, tmp_path, state, expected):
    (tmp_path / "memory.state").write_text(state, encoding="utf-8", newline="\n")
    alerts = _memory_simulate(bash, tmp_path, "check_memory_limits")
    assert len(alerts) == expected
    assert not (tmp_path / "owned").exists()


def test_memory_warning_existing_notice_does_not_hide_later_escalation(bash, tmp_path):
    (tmp_path / "memory.state").write_text("united_bot 1 0\n", encoding="utf-8", newline="\n")
    alerts = _memory_simulate(bash, tmp_path,
                              "check_memory_limits; MEMORY_CURRENT=$MEMORY_HIGH; check_memory_limits; check_memory_limits")
    assert len(alerts) == 1 and "достигла порога MemoryHigh" in alerts[0]


def test_memory_warning_write_failure_still_deduplicates_in_current_process(bash, tmp_path):
    alerts = _memory_simulate(bash, tmp_path, """
mv() { return 1; }
check_memory_limits
check_memory_limits
NOW=$((NOW+86400))
check_memory_limits
"""
    )
    assert len(alerts) == 1
    assert "cannot save memory incident state" in (tmp_path / "monitor.log").read_text()
    assert not (tmp_path / "memory.state").exists() and not list(tmp_path.glob("memory.state.*"))
