"""Proxy failover tests must never touch VPS configuration or send alerts."""
import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_failover(monkeypatch, tmp_path):
    import proxy_failover as P
    monkeypatch.setattr(P, "CONF", tmp_path / "proxychains4.conf")
    monkeypatch.setattr(P, "PRIMARY_ANCHOR", str(tmp_path / "primary.txt"))
    monkeypatch.setattr(P, "STREAK_FILE", str(tmp_path / "streak"))
    monkeypatch.setattr(P, "_notify_owner", lambda *args, **kwargs: True)
    # Some older tests replace copy2 directly; always restore it afterward.
    monkeypatch.setattr(P.shutil, "copy2", P.shutil.copy2)
    monkeypatch.setenv("LD_PRELOAD", os.environ.get("LD_PRELOAD", ""))
    def local_path(value):
        return tmp_path / "both_dead" if str(value) == "/run/proxy_both_dead" else Path(value)
    monkeypatch.setattr(P, "Path", local_path)
