"""Regression guards for the Browsec migration in the repository.

These checks inspect the version-controlled templates only. They do not
start services, connect to a VPN, or modify live VPS configuration.
"""
import ast
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_browsec_proxy_is_configured_and_not_restarted_by_aiops():
    cfg = json.loads((ROOT / "ai_ops" / "config.json").read_text(encoding="utf-8"))
    assert cfg["socks"] == "127.0.0.1:1086"
    assert "npcore-browsec-proxy" in cfg["services"]
    assert "adguardvpn" not in cfg["services"]
    assert "adguardvpn" not in cfg["restartable"]
    assert "npcore-browsec-proxy" not in cfg["restartable"]


def test_legacy_vpn_repick_has_no_side_effects():
    path = ROOT / "ai_ops" / "ai_ops.py"
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    repick = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "act_vpn_repick"
    )
    assert isinstance(repick.body[0], ast.Return)
    assert isinstance(repick.body[0].value, ast.Constant)
    assert "отказ" in repick.body[0].value.value
    assert "adguardvpn" not in (
        source.split("def first_aid(", 1)[1].split("def tg_send(", 1)[0]
    )
    # The runtime restart allowlist is exercised in test_aiops_recovery.py.
    # Avoid requiring an exact diagnostic string from the live AI Ops version.


def test_systemd_templates_depend_on_browsec_only():
    for path in (
        ROOT / "systemd" / "dropins" / "tg_userbot" / "vpn.conf",
        ROOT / "systemd" / "ai_ops.service",
    ):
        content = path.read_text(encoding="utf-8")
        assert "npcore-browsec-proxy.service" in content
        assert "adguardvpn.service" not in content


def test_fallback_paths_point_at_browsec():
    network = (ROOT / "ai_ops" / "network_checks.py").read_text(encoding="utf-8")
    backup = (ROOT / "ai_ops" / "backup_verify.py").read_text(encoding="utf-8")
    assert "fallback='127.0.0.1:1086'" in network
    assert 'E("BV_SOCKS", "127.0.0.1:1086")' in backup
