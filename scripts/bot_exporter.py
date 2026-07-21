import subprocess
import time
from prometheus_client import start_http_server, Gauge

SERVICES = ['united_bot', 'vk_bot']

bot_up = Gauge('bot_up', 'Bot service status (1=running, 0=down)', ['service'])
bot_restarts = Gauge('bot_restarts_total', 'Bot service restart count', ['service'])

def get_service_status(service):
    try:
        result = subprocess.run(
            ['systemctl', 'is-active', service],
            capture_output=True, text=True
        )
        return 1 if result.stdout.strip() == 'active' else 0
    except:
        return 0

def get_restart_count(service):
    try:
        result = subprocess.run(
            ['systemctl', 'show', service, '--property=NRestarts'],
            capture_output=True, text=True
        )
        val = result.stdout.strip().split('=')[-1]
        return int(val) if val.isdigit() else 0
    except:
        return 0

if __name__ == '__main__':
    # Только localhost: метрики забирает Prometheus с этой же машины.
    start_http_server(9101, addr="127.0.0.1")
    print("Bot exporter running on 127.0.0.1:9101")
    while True:
        for svc in SERVICES:
            bot_up.labels(service=svc).set(get_service_status(svc))
            bot_restarts.labels(service=svc).set(get_restart_count(svc))
        time.sleep(15)
