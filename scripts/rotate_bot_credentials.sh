#!/usr/bin/env bash
# Безопасная замена токена Telegram-бота.
# Usage: bash /root/rotate_token.sh
set -uo pipefail

TOKEN_FILE="/root/telegram_bot/Data/bot_token.txt"
VENV_PY="/root/telegram_bot/venv/bin/python"
SERVICES="united_bot.service dashboard.service cross_monitor.service"
LOG="/root/telegram_bot/run.log"

echo "=== Замена токена Telegram-бота ==="
echo "Файл: $TOKEN_FILE"
echo

read -r -s -p "Вставь новый токен (ввод скрыт): " NEW_TOKEN
echo
NEW_TOKEN="$(echo -n "$NEW_TOKEN" | tr -d '[:space:]')"

if [[ ! "$NEW_TOKEN" =~ ^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$ ]]; then
    echo "ОШИБКА: не похоже на токен (ожидается NNNNNNNN:AA...)."
    exit 1
fi

echo "→ Проверяю токен через api.telegram.org..."
CHECK="$(TOKEN="$NEW_TOKEN" proxychains4 -q "$VENV_PY" -c '
import os, json, urllib.request
t = os.environ["TOKEN"]
try:
    r = urllib.request.urlopen(f"https://api.telegram.org/bot{t}/getMe", timeout=15)
    print("OK:" + (json.load(r).get("result", {}).get("username") or "?"))
except Exception as e:
    print("FAIL:" + str(e))
' 2>/dev/null)"

case "$CHECK" in
    OK:*) echo "  ✅ Токен валиден, бот: ${CHECK#OK:}" ;;
    *)    echo "  ❌ Токен отвергнут: ${CHECK#FAIL:}"
          echo "  Возьми актуальный у @BotFather (/mybots → бот → API Token)."
          echo "  Файл НЕ изменён, сервисы НЕ трогались."
          exit 1 ;;
esac

BAK="${TOKEN_FILE}.bak.$(date +%Y%m%d_%H%M%S)"
cp -p "$TOKEN_FILE" "$BAK" 2>/dev/null && echo "→ Бэкап: $BAK"

printf '%s\n' "$NEW_TOKEN" > "$TOKEN_FILE"
chmod 600 "$TOKEN_FILE"
echo "→ Токен записан (chmod 600)"

MARK=$(wc -l < "$LOG" 2>/dev/null || echo 0)
echo "→ Перезапускаю: $SERVICES"
systemctl restart $SERVICES
sleep 8

FAILED=""
for s in $SERVICES; do
    st="$(systemctl is-active "$s")"
    printf '  %-24s %s\n' "$s" "$st"
    [ "$st" = "active" ] || FAILED="$FAILED $s"
done

BAD=$(tail -n +"$((MARK+1))" "$LOG" 2>/dev/null | grep -c 'InvalidToken' || true)
echo "  InvalidToken в свежем логе: $BAD"

if [ -n "$FAILED" ] || [ "$BAD" -gt 0 ]; then
    echo
    echo "❌ ПРОБЛЕМА. Откатываю токен из бэкапа."
    [ -f "$BAK" ] && cp -p "$BAK" "$TOKEN_FILE" && systemctl restart $SERVICES
    echo "   Сервисы с проблемой:$FAILED"
    exit 1
fi

echo
echo "✅ Готово. Токен заменён, все сервисы работают."
echo "   Проверь бота в Telegram и открой MiniApp заново."
