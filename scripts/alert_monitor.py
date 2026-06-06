#!/usr/bin/env python3
"""alert_monitor.py — алерты в TG при высоких CPU/RAM через Prometheus."""
import json
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

CPU_THRESHOLD = 80.0
RAM_THRESHOLD = 93.0
COOLDOWN_SEC = 15 * 60
STREAK_REQUIRED = 3  # consecutive minutes over threshold
CHECK_INTERVAL = 60
TOKEN = Path("/root/telegram_bot/Data/bot_token.txt").read_text().strip()
CHAT_ID = Path("/root/telegram_bot/Data/gpt_allowed_user_id.txt").read_text().strip()

_last_alert = {"cpu": 0, "ram": 0}
_streak = {"cpu": 0, "ram": 0}

def query_prometheus(q: str) -> float | None:
    try:
        url = f"http://localhost:9090/api/v1/query?query={urllib.parse.quote(q)}"
        with urllib.request.urlopen(url, timeout=5) as r:
            data = json.loads(r.read())
        result = data["data"]["result"]
        if not result:
            return None
        return float(result[0]["value"][1])
    except Exception as e:
        print(f"Prometheus error: {e}")
        return None

def send_tg(text: str) -> None:
    cmd = [
        "proxychains4", "-q", "curl", "-s",
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        "-d", f"chat_id={CHAT_ID}",
        "--data-urlencode", f"text={text}",
    ]
    subprocess.run(cmd, capture_output=True, timeout=15)

def main():
    print(f"alert_monitor started | CPU>{CPU_THRESHOLD}% RAM>{RAM_THRESHOLD}% cooldown={COOLDOWN_SEC}s")
    while True:
        now = time.time()
        cpu = query_prometheus('100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[3m])) * 100)')
        ram = query_prometheus('(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100')
        _streak["cpu"] = _streak["cpu"] + 1 if (cpu is not None and cpu > CPU_THRESHOLD) else 0
        if _streak["cpu"] >= STREAK_REQUIRED:
            if now - _last_alert["cpu"] > COOLDOWN_SEC:
                send_tg(f"⚠️ CPU высокий: {cpu:.1f}% (порог {CPU_THRESHOLD}%, {STREAK_REQUIRED} мин подряд)")
                _last_alert["cpu"] = now
                print(f"ALERT CPU={cpu:.1f}% streak={_streak['cpu']}")
        _streak["ram"] = _streak["ram"] + 1 if (ram is not None and ram > RAM_THRESHOLD) else 0
        if _streak["ram"] >= STREAK_REQUIRED:
            if now - _last_alert["ram"] > COOLDOWN_SEC:
                send_tg(f"⚠️ RAM высокий: {ram:.1f}% (порог {RAM_THRESHOLD}%, {STREAK_REQUIRED} мин подряд)")
                _last_alert["ram"] = now
                print(f"ALERT RAM={ram:.1f}% streak={_streak['ram']}")
        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    main()
