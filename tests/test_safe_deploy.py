"""Real Git rollback in a temporary checkout; services and HTTP are mocked."""
import os
from pathlib import Path
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "safe-deploy.sh"


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "root"
    repository = root / "dashboard"
    repository.mkdir(parents=True)
    (root / "telegram_bot").symlink_to(repository, target_is_directory=True)
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repository, text=True).strip()
    git("init", "-q", "-b", "master")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    code = repository / "version.txt"
    code.write_text("previous deployed version")
    git("add", "version.txt"); git("commit", "-qm", "previous")
    previous = git("rev-parse", "HEAD")
    code.write_text("new version")
    git("commit", "-qam", "new")
    current = git("rev-parse", "HEAD")
    binary = tmp_path / "bin"
    binary.mkdir()
    for name, source in {
        "sleep": 't=$(cat "$MOCK_CLOCK" 2>/dev/null || echo 0); echo $((t + $1)) > "$MOCK_CLOCK"\n',
        "systemctl": 'if [ "$1" = restart ]; then n=$(cat "$MOCK_STATE" 2>/dev/null || echo 0); echo $((n+1)) > "$MOCK_STATE"; else echo active; fi\n',
        "curl": 'n=$(cat "$MOCK_STATE" 2>/dev/null || echo 0); t=$(cat "$MOCK_CLOCK" 2>/dev/null || echo 0); if [ "$MOCK_MODE" = success ] || { [ "$MOCK_MODE" = recover ] && [ "$n" -gt 1 ]; } || { [ "$MOCK_MODE" = delayed ] && [ "$t" -ge 40 ]; }; then printf 200; else printf 503; fi\n',
    }.items():
        path = binary / name
        path.write_text("#!/bin/bash\n" + source)
        path.chmod(0o755)
    variables = {**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"],
                 "SAFE_DEPLOY_ROOT": str(root), "SAFE_DEPLOY_PROXY_CONF": str(tmp_path / "absent.conf"),
                 "MOCK_STATE": str(tmp_path / "restarts"), "MOCK_CLOCK": str(tmp_path / "virtual_seconds"),
                 "MOCK_MODE": "recover"}
    def run(*args, mode="recover", service="dashboard"):
        return subprocess.run(["bash", str(SCRIPT), service, *args], env={**variables, "MOCK_MODE": mode},
                              capture_output=True, text=True, timeout=10)
    return run, git, code, previous, current, tmp_path / "restarts"


def test_success_keeps_new_commit(env):
    run, git, _, previous, current, _ = env
    result = run(previous, mode="success")
    assert result.returncode == 0 and git("rev-parse", "HEAD") == current


def test_failed_committed_update_restores_exact_previous_commit(env):
    run, git, code, previous, _, count = env
    result = run(previous)
    assert result.returncode == 1
    assert git("rev-parse", "HEAD") == previous and code.read_text() == "previous deployed version"
    assert count.read_text().strip() == "2" and "HTTP: 200" in result.stdout


def test_missing_previous_commit_does_not_claim_a_rollback(env):
    run, git, _, _, current, count = env
    result = run()
    assert result.returncode == 1 and git("rev-parse", "HEAD") == current
    assert "code was not rolled back" in result.stdout and "Rollback done" not in result.stdout
    assert count.read_text().strip() == "1"


def test_uncommitted_changes_are_recoverable_from_stash(env):
    run, git, code, previous, current, _ = env
    code.write_text("uncommitted edit")
    result = run(previous)
    assert result.returncode == 1 and git("rev-parse", "HEAD") == current
    assert code.read_text() == "new version" and git("stash", "list")
    git("stash", "pop", "-q")
    assert code.read_text() == "uncommitted edit"


def test_invalid_rollback_argument_stops_before_restart(env):
    run, _, _, _, _, count = env
    assert run("master").returncode == 2 and not count.exists()


def test_failure_after_rollback_is_reported_as_unhealthy(env):
    run, git, _, previous, _, _ = env
    result = run(previous, mode="fail")
    assert result.returncode == 1 and git("rev-parse", "HEAD") == previous
    assert "HTTP: 503" in result.stdout


def test_telegram_health_waits_for_late_proxy_recovery(env):
    run, git, _, previous, current, restarts = env
    result = run(previous, mode="delayed", service="united_bot")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK: united_bot is up after 40s" in result.stdout
    assert git("rev-parse", "HEAD") == current
    assert restarts.read_text().strip() == "1"


def test_dashboard_does_not_wait_longer_than_before(env):
    run, git, _, previous, _, restarts = env
    result = run(previous, mode="delayed", service="dashboard")
    assert result.returncode == 1
    assert "FAIL: dashboard did not come up in 25s" in result.stdout
    assert git("rev-parse", "HEAD") == previous
    assert restarts.read_text().strip() == "2"


def test_telegram_unhealthy_after_extended_wait_still_rolls_back(env):
    run, git, _, previous, _, restarts = env
    result = run(previous, mode="fail", service="united_bot")
    assert result.returncode == 1
    assert "FAIL: united_bot did not come up in 120s" in result.stdout
    assert git("rev-parse", "HEAD") == previous
    assert restarts.read_text().strip() == "2"
