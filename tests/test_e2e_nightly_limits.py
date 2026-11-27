"""Synthetic timeout and truthful-status checks; no live browser or credentials."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("nightly", ROOT / "ai_ops/e2e_nightly.py")
nightly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nightly)


def test_attempt_timeout_kills_descendants(tmp_path, monkeypatch):
    script = tmp_path / "child.py"
    sentinel = tmp_path / "unexpected"
    script.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', "
        "'import time,pathlib,sys; time.sleep(2); pathlib.Path(sys.argv[1]).touch()', "
        + repr(str(sentinel)) + "])\n"
        "print('NPCORE_E2E_PHASE=mode-2-tab-17', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(nightly, "PY", sys.executable)
    monkeypatch.setattr(nightly, "E2E", str(script))
    rc, timeout, output = nightly.run_child("synthetic", timeout=0.8)
    assert timeout and rc != 0
    assert nightly.last_phase(output) == "mode-2-tab-17"
    time.sleep(2.0)
    assert not sentinel.exists()


def test_safe_phase_ignores_nonmarkers_and_secrets():
    output = "NPCORE_E2E_PHASE=network\nhttps://example.test/?secret=abc\n"
    output += "NPCORE_E2E_PHASE=secret=abc\nNPCORE_E2E_PHASE=mode-4-tab-22\n"
    assert nightly.last_phase(output) == "mode-4-tab-22"
    assert nightly.last_phase("NPCORE_E2E_PHASE=secret=abc") == "unknown"


def test_timeout_does_not_reuse_old_report(tmp_path, monkeypatch):
    monkeypatch.setattr(nightly, "PY", sys.executable)
    monkeypatch.setattr(nightly, "OUT", str(tmp_path))
    (tmp_path / "report.json").write_text('{"run_id":"old","fails":[]}')
    monkeypatch.setattr(nightly, "run_child",
                        lambda _: (-9, True, "NPCORE_E2E_PHASE=sheet\n"))
    rc, rep, tail = nightly.run_once()
    assert rc == 3 and "sheet" in rep["fails"][0] and not tail


def test_success_requires_current_attempt_report(tmp_path, monkeypatch):
    monkeypatch.setattr(nightly, "PY", sys.executable)
    monkeypatch.setattr(nightly, "OUT", str(tmp_path))
    (tmp_path / "report.json").write_text('{"run_id":"old","fails":[]}')
    monkeypatch.setattr(nightly, "run_child", lambda _: (0, False, "secret=private"))
    rc, rep, _ = nightly.run_once()
    assert rc == 4 and "private" not in str(rep)
    def good(run_id):
        (tmp_path / "report.json").write_text(json.dumps({"run_id": run_id, "fails": []}))
        return 0, False, "NPCORE_E2E_PHASE=report\n"
    monkeypatch.setattr(nightly, "run_child", good)
    rc, rep, _ = nightly.run_once()
    assert rc == 0 and rep["fails"] == []


def setup_status(tmp_path, monkeypatch):
    path = tmp_path / "status.json"
    monkeypatch.setattr(nightly, "STATUS", str(path))
    monkeypatch.setenv("INVOCATION_ID", "run-one")
    monkeypatch.setenv("SERVICE_RESULT", "timeout")
    nightly.write_json_atomic(str(path), {"ts": 1, "ok": True})
    nightly.write_json_atomic(str(path) + ".run", {
        "invocation_id": "run-one", "started_ns": time.time_ns(),
    })
    return path


def test_systemd_timeout_publishes_failure_not_green(tmp_path, monkeypatch):
    path = setup_status(tmp_path, monkeypatch)
    assert nightly.record_service_failure() == 0
    result = json.loads(path.read_text())
    assert not result["ok"] and result["attempts"] is None
    assert result["invocation_id"] == "run-one"
    assert "timeout" in result["detail"]


def test_existing_result_is_not_overwritten(tmp_path, monkeypatch):
    path = setup_status(tmp_path, monkeypatch)
    data = {"ts": 2, "ok": False, "invocation_id": "run-one", "detail": "real result"}
    nightly.write_json_atomic(str(path), data)
    nightly.record_service_failure()
    assert json.loads(path.read_text()) == data


def test_successful_stop_and_unrelated_invocation_do_not_change_report(tmp_path, monkeypatch):
    path = setup_status(tmp_path, monkeypatch)
    before = path.read_bytes()
    monkeypatch.setenv("SERVICE_RESULT", "success")
    nightly.record_service_failure()
    assert path.read_bytes() == before
    monkeypatch.setenv("SERVICE_RESULT", "timeout")
    monkeypatch.setenv("INVOCATION_ID", "another-run")
    nightly.record_service_failure()
    assert path.read_bytes() == before


def test_unit_budget_includes_two_attempts_and_reporting():
    unit = (ROOT / "systemd/e2e_nightly.service").read_text()
    assert "TimeoutStartSec=3600" in unit
    assert "--record-service-failure" in unit
    assert 3600 > 2 * nightly.ATTEMPT_TIMEOUT + 120 + 4 * (10+120) + 2 * 90
