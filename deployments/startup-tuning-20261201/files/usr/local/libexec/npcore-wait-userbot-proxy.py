#!/usr/bin/python3

import socket
import time

host = "127.0.0.1"
port = 1086
deadline = time.monotonic() + 300

print("Waiting for Browsec proxy readiness", flush=True)

while time.monotonic() < deadline:
    try:
        with socket.create_connection((host, port), timeout=2):
            print("BROWSEC_PROXY_READY=YES", flush=True)
            raise SystemExit(0)
    except OSError:
        time.sleep(2)

print("BROWSEC_PROXY_READY=TIMEOUT", flush=True)
raise SystemExit(1)
