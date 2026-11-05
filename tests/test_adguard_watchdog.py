"""Regression tests for the deployed Telegram-first VPN watchdog.

All curl and adguardvpn-cli calls are mocked. These tests never touch a real VPN.
"""
import fcntl
import os
from pathlib import Path
import subprocess
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "adguard_groq_connect.sh"

CURL = """#!/bin/sh
cat "$MOCK_DIR/status"
"""
CLI = """#!/bin/sh
echo "$*" >> "$MOCK_DIR/calls"
if [ "$MOCK_RESTORE" = "1" ]; then
    printf '302' > "$MOCK_DIR/status"
fi
exit 0
"""

def run(tmp_path, code, *, restore=False, cooldown=False, locked=False):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scenario = tmp_path / "scenario"
    scenario.mkdir()
    (scenario / "status").write_text(code)
    if cooldown:
        (scenario / "reconnect").write_text(str(int(time.time())))
    for name, source in (
        ("curl", CURL),
        ("cli", CLI),
        ("sleep", "#!/bin/sh\nexit 0\n"),
    ):
        path = bin_dir / name
        path.write_text(source)
        path.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=str(bin_dir) + os.pathsep + env["PATH"],
        MOCK_DIR=str(scenario),
        MOCK_RESTORE="1" if restore else "0",
        ADG_CLI=str(bin_dir / "cli"),
        ADG_LOCK_FILE=str(scenario / "lock"),
        ADG_RECONNECT_TS=str(scenario / "reconnect"),
        ADG_STATE=str(scenario / "best"),
        ADG_OKIP=str(scenario / "okip"),
        ADG_STRIKES=str(scenario / "strikes"),
        ADG_KEY_FILE=str(scenario / "key"),
    )
    with (scenario / "lock").open("w") as lock:
        if locked:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=20
        )
    calls_file = scenario / "calls"
    calls = calls_file.read_text().splitlines() if calls_file.exists() else []
    return result, calls, scenario


@pytest.mark.parametrize("code", ["200", "302", "403", "429", "500"])
def test_http_response_never_rotates_vpn(tmp_path, code):
    result, calls, _ = run(tmp_path, code)
    assert result.returncode == 0
    assert not calls
    assert "VPN не переключаю" in result.stdout


def test_recent_reconnect_prevents_more_disruption(tmp_path):
    result, calls, _ = run(tmp_path, "000", cooldown=True)
    assert result.returncode == 1
    assert not calls
    assert "10 минут" in result.stdout


def test_only_one_reconnect_then_telegram_recovers(tmp_path):
    result, calls, _ = run(tmp_path, "000", restore=True)
    assert result.returncode == 0
    assert len(calls) == 1
    assert "connect -l Netherlands" in calls[0]
    assert "Telegram восстановлен" in result.stdout


def test_failed_reconnect_does_not_loop_or_pick(tmp_path):
    result, calls, _ = run(tmp_path, "000")
    assert result.returncode == 1
    assert len(calls) == 1
    assert "Восстановление не подтверждено" in result.stdout


def test_concurrent_watchdog_cannot_reconnect(tmp_path):
    result, calls, _ = run(tmp_path, "000", locked=True)
    assert result.returncode == 0
    assert not calls
    assert "уже выполняется" in result.stdout
