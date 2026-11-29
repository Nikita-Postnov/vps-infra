"""Regression tests for excluding optional sheet work from nightly E2E."""
import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("nightly_sheet_test", ROOT / "ai_ops/e2e_nightly.py")
nightly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nightly)


def test_nightly_child_gets_skip_flag(monkeypatch, tmp_path):
    script = tmp_path / "child.py"
    script.write_text("import os\nprint(os.environ.get('E2E_SKIP_SHEET'))\nprint(os.environ.get('E2E_RUN_ID'))\n")
    monkeypatch.setattr(nightly, "PY", sys.executable)
    monkeypatch.setattr(nightly, "E2E", str(script))
    rc, timed_out, output = nightly.run_child("synthetic-run", timeout=10)
    assert rc == 0 and not timed_out
    assert output.splitlines() == ["1", "synthetic-run"]


def sheet_code():
    tree = ast.parse((ROOT / "ai_ops/vk_e2e.py").read_text())
    nodes = [n for n in ast.walk(tree) if isinstance(n, ast.If)
             and isinstance(n.test, ast.Compare)
             and ast.unparse(n.test) == "os.environ.get('E2E_SKIP_SHEET') != '1'"]
    assert len(nodes) == 1
    return compile(ast.Module(body=nodes, type_ignores=[]), "<sheet>", "exec")


def test_nightly_never_launches_second_browser(monkeypatch):
    monkeypatch.setenv("E2E_SKIP_SHEET", "1")
    launch = Mock(side_effect=AssertionError("optional browser must not launch"))
    exec(sheet_code(), {"os": os, "launch": launch})
    launch.assert_not_called()


def test_manual_still_renders_sheet(monkeypatch, tmp_path):
    import base64
    monkeypatch.delenv("E2E_SKIP_SHEET", raising=False)
    shot = tmp_path / "fake.png"
    shot.write_bytes(b"synthetic image")
    page = Mock()
    browser = Mock()
    browser.new_page.return_value = page
    launch = Mock(return_value=browser)
    exec(sheet_code(), {"os": os, "base64": base64, "launch": launch, "p": object(),
                       "OUT": str(tmp_path), "REPORT": {"modes": {"tg": {
                           "title": "TG", "tabs": [{"shot": str(shot), "label": "test"}]}}}})
    launch.assert_called_once()
    page.screenshot.assert_called_once_with(path=str(tmp_path / "sheet.png"), full_page=True)
    browser.close.assert_called_once()


def test_real_failed_result_remains_failed(monkeypatch, tmp_path):
    import json
    monkeypatch.setattr(nightly, "PY", sys.executable)
    monkeypatch.setattr(nightly, "OUT", str(tmp_path))
    monkeypatch.setattr(nightly, "STATUS", str(tmp_path / "status.json"))
    monkeypatch.setattr(nightly, "RETRY_SLEEP", 0)
    monkeypatch.setattr(nightly, "run_once", lambda: (1, {"fails": ["synthetic real failure"]}, ""))
    monkeypatch.setattr(nightly, "pkg_drift", lambda: {})
    send = Mock()
    monkeypatch.setattr(nightly, "tg", send)
    (tmp_path / "sheet.png").write_bytes(b"stale image")
    assert nightly.main() == 1
    status = json.loads((tmp_path / "status.json").read_text())
    assert status["ok"] is False and status["attempts"] == 2
    assert status["fails"] == ["synthetic real failure"]
    send.assert_called_once()
    assert send.call_args.args[0] == "sendMessage"
    assert "synthetic real failure" in send.call_args.args[1]["text"]
