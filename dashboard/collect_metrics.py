#!/usr/bin/env python3
"""Собирает CPU/RAM каждые 5 минут, хранит 24 часа в JSON."""
import json, subprocess, time
from pathlib import Path

METRICS_FILE = Path("/root/dashboard/metrics.json")
MAX_POINTS = 288  # 24h * 12 (every 5 min)

def collect():
    # CPU
    out = subprocess.check_output("LANG=C top -bn1 | grep 'Cpu(s)' | awk '{print $2}'", shell=True).decode().strip()
    cpu = float(out.replace(",", ".")) if out else 0.0
    # RAM
    out = subprocess.check_output("free -m | awk '/Mem:/{print $3, $2}'", shell=True).decode().strip()
    parts = out.split()
    ram_used = int(parts[0]) if parts else 0
    ram_total = int(parts[1]) if len(parts) > 1 else 878

    data = []
    if METRICS_FILE.exists():
        try:
            data = json.loads(METRICS_FILE.read_text())
        except Exception:
            data = []

    data.append({"ts": int(time.time()), "cpu": cpu, "ram_used": ram_used, "ram_total": ram_total})
    data = data[-MAX_POINTS:]
    METRICS_FILE.write_text(json.dumps(data))

if __name__ == "__main__":
    collect()
