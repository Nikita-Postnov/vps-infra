"""No live Podman, systemd, network or user data is accessed."""
import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

spec = importlib.util.spec_from_file_location("recovery", Path(__file__).resolve().parents[1] / "scripts/browsec_recovery.py")
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


def test_three_spaced_failures_required():
    state = {}
    for now in (1000, 1060):
        state, allowed = r.decide(state, "vpn-absent", now)
        assert not allowed
    state, allowed = r.decide(state, "vpn-absent", 1120)
    assert allowed and state["count"] == 3


def test_fast_repeated_calls_do_not_count():
    state = {}
    for now in (1000, 1001, 1002, 1003):
        state, allowed = r.decide(state, "vpn-absent", now)
        assert not allowed
    assert state["count"] == 1


@pytest.mark.parametrize("status", ["proxy-present", "ambiguous", "probe-error", "paused", "integrity-mismatch", "unit-not-active"])
def test_nonconfirmed_status_resets_count(status):
    state, allowed = r.decide({"last": 1000, "count": 2, "attempts": []}, status, 1060)
    assert not allowed and state["count"] == 0


def test_gap_resets_count():
    state, allowed = r.decide({"last": 1000, "count": 2}, "vpn-absent", 1200)
    assert not allowed and state["count"] == 1


def test_limits_persist_and_expire():
    state = {"last": 1550, "count": 3, "attempts": [1000, 1300]}
    state, allowed = r.decide(state, "vpn-absent", 1610)
    assert not allowed and len(state["attempts"]) == 2
    state, allowed = r.decide({"last": 4550, "count": 3, "attempts": [1000, 1300]}, "vpn-absent", 4610)
    assert allowed and state["attempts"] == [1300]


def test_cooldown():
    _, allowed = r.decide({"last": 1120, "count": 3, "attempts": [1000]}, "vpn-absent", 1180)
    assert not allowed


def test_clock_rollback_refused():
    with pytest.raises(ValueError):
        r.decide({"last": 2000}, "vpn-absent", 1000)


def test_live_proxy_never_checks_container_or_authorizes_restart(tmp_path):
    with patch.object(r, "PAUSE", tmp_path / "pause"), patch.object(r, "active_state", return_value="active"), patch.object(r, "proxy_present", return_value=True), patch.object(r, "container_verified") as inspect:
        assert r.inspect_vpn() == "proxy-present"
        inspect.assert_not_called()


@pytest.mark.parametrize("output,expected", [(b"VPN_ABSENT\n", "vpn-absent"), (b"CORE_PRESENT\n", "ambiguous"), (b"TUN_PRESENT\n", "ambiguous"), (b"unknown\n", "ambiguous")])
def test_only_explicit_absence_is_actionable(tmp_path, output, expected):
    with patch.object(r, "PAUSE", tmp_path / "pause"), patch.object(r, "active_state", return_value="active"), patch.object(r, "proxy_present", return_value=False), patch.object(r, "verified_lifecycle", return_value=True), patch.object(r, "container_verified", return_value=True), patch.object(r, "guard_verified", return_value=True), patch.object(r, "command", return_value=output):
        assert r.inspect_vpn() == expected


def test_probe_error_is_not_absence():
    with patch.object(r, "inspect_vpn", side_effect=OSError("synthetic")):
        assert r.sample() == "probe-error"


def test_integrity_mismatch_not_actionable(tmp_path):
    with patch.object(r, "PAUSE", tmp_path / "pause"), patch.object(r, "active_state", return_value="active"), patch.object(r, "proxy_present", return_value=False), patch.object(r, "verified_lifecycle", return_value=False):
        assert r.inspect_vpn() == "integrity-mismatch"
