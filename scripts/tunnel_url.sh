#!/bin/bash
# Достаёт последний trycloudflare URL из лога cloudflared-tunnel
url=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' /var/log/cloudflared-tunnel.log 2>/dev/null | tail -1)
if [ -z "$url" ]; then
    echo "❌ URL не найден в логе. Туннель ещё не стартовал?"
    echo "   journalctl -u cloudflared-tunnel -n 30 --no-pager"
    exit 1
fi
echo "🌐 Tunnel URL: $url"
echo
echo "Полезные пути:"
echo "  $url/dash/      — дашборд (требует basic-auth)"
echo "  $url/grafana/   — Grafana"
echo "  $url/miniapp    — TG MiniApp"
echo "  $url/api/       — REST API"
