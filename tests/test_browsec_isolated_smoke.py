"""Проверки ограничений пробного запуска Browsec без сетевых вызовов."""
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parents[1] / "scripts/browsec_isolated_smoke.sh").read_text(encoding="utf-8")


def test_browsec_smoke_uses_separate_user_and_namespaces():
    assert "runuser -u npcore-browsec" in SCRIPT
    assert "unshare --user --map-root-user --net --mount --pid --ipc --uts" in SCRIPT
    assert "--mount-proc --fork --kill-child" in SCRIPT
    assert "slirp4netns --configure --disable-host-loopback" in SCRIPT


def test_browsec_smoke_hides_host_sockets():
    assert "mount --make-rprivate /" in SCRIPT
    assert "tmpfs /run" in SCRIPT
    assert "tmpfs /tmp" in SCRIPT
    assert "/run/dbus/system_bus_socket" in SCRIPT


def test_browsec_smoke_does_not_activate_service_or_public_vnc():
    assert "systemctl start" not in SCRIPT
    assert "systemctl restart" not in SCRIPT
    assert "systemctl stop" not in SCRIPT
    assert "websockify" not in SCRIPT
    assert "x11vnc" not in SCRIPT
    assert "API_KEY" not in SCRIPT
    assert "openrouter_key.txt" not in SCRIPT
    assert "groq_key.txt" not in SCRIPT
    assert "trap cleanup EXIT" in SCRIPT
