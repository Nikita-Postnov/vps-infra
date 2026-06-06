#!/bin/bash
# cross_monitor v2: healthcheck-файлы + getMe пинг через прокси
TG_TOKEN=$(cat /root/telegram_bot/Data/bot_token.txt)
CHAT_ID=507121583
VK_HC=/root/vk_bot/healthcheck.txt
TG_HC=/root/telegram_bot/Data/healthcheck.txt
MAX_AGE=300

# Парсим прокси из proxychains4.conf
PROXY_LINE=$(grep -E "^socks5 " /etc/proxychains4.conf | head -1)
PROXY_HOST=$(echo "$PROXY_LINE" | awk '{print $2}')
PROXY_PORT=$(echo "$PROXY_LINE" | awk '{print $3}')
PROXY_USER=$(echo "$PROXY_LINE" | awk '{print $4}')
PROXY_PASS=$(echo "$PROXY_LINE" | awk '{print $5}')
PROXY="socks5h://${PROXY_USER}:${PROXY_PASS}@${PROXY_HOST}:${PROXY_PORT}"

TG_API_FAILS=0
TG_API_FAIL_THRESHOLD=3

# Active health endpoint (реально читает БД)
HEALTH_URL="http://127.0.0.1:9102/healthz"
HEALTH_FAILS=0
HEALTH_FAIL_THRESHOLD=3
# Периодический smoke-тест кода на диске (~раз в 30 мин = 15 циклов по 120с)
SMOKE_EVERY=15
SMOKE_COUNTER=0
SMOKE_LAST_OK=1

send_alert() {
    curl -sS --max-time 15 --proxy "$PROXY" \
        "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
        -d chat_id="$CHAT_ID" -d text="$1" > /dev/null 2>&1
}

check_tg_api() {
    local resp
    resp=$(curl -sS --max-time 15 --proxy "$PROXY" \
        "https://api.telegram.org/bot${TG_TOKEN}/getMe" 2>/dev/null)
    [[ "$resp" == *'"ok":true'* ]]
}

while true; do
    sleep 120

    # VK: по healthcheck-файлу
    if [ -f "$VK_HC" ]; then
        VK_AGE=$(( $(date +%s) - $(cat "$VK_HC") ))
        if [ "$VK_AGE" -gt "$MAX_AGE" ]; then
            send_alert "⚠️ VK бот не отвечает (${VK_AGE}s). Перезапускаю..."
            systemctl restart vk_bot
        fi
    fi

    # TG: двойная проверка — файл И живой polling через getMe
    TG_FILE_BAD=0
    TG_AGE=0
    if [ -f "$TG_HC" ]; then
        TG_AGE=$(( $(date +%s) - $(cat "$TG_HC") ))
        if [ "$TG_AGE" -gt "$MAX_AGE" ]; then
            TG_FILE_BAD=1
        fi
    fi

    if check_tg_api; then
        TG_API_FAILS=0
    else
        TG_API_FAILS=$((TG_API_FAILS + 1))
    fi

    # Active healthcheck: /healthz реально читает БД (ловит мёртвый scheduler)
    HEALTH_CODE=$(curl -sS -m 5 -o /dev/null -w "%{http_code}" "$HEALTH_URL" 2>/dev/null)
    if [ "$HEALTH_CODE" = "200" ]; then
        HEALTH_FAILS=0
    else
        HEALTH_FAILS=$((HEALTH_FAILS + 1))
        if [ "$HEALTH_FAILS" -ge "$HEALTH_FAIL_THRESHOLD" ]; then
            send_alert "TG bot /healthz failed ${HEALTH_FAILS}x (code=${HEALTH_CODE}). Restarting united_bot..."
            systemctl restart united_bot
            HEALTH_FAILS=0
            sleep 30
        fi
    fi

    if [ "$TG_FILE_BAD" -eq 1 ] || [ "$TG_API_FAILS" -ge "$TG_API_FAIL_THRESHOLD" ]; then
        REASON=""
        [ "$TG_FILE_BAD" -eq 1 ] && REASON="healthcheck stale (${TG_AGE}s)"
        [ "$TG_API_FAILS" -ge "$TG_API_FAIL_THRESHOLD" ] && REASON="${REASON:+$REASON; }getMe failed ${TG_API_FAILS}x"
        send_alert "⚠️ TG бот: ${REASON}. Рестарт..."
        systemctl restart united_bot
        TG_API_FAILS=0
        sleep 30
    fi
    # Периодический smoke-тест (только алерт, без рестарта)
    SMOKE_COUNTER=$((SMOKE_COUNTER + 1))
    if [ "$SMOKE_COUNTER" -ge "$SMOKE_EVERY" ]; then
        SMOKE_COUNTER=0
        SMOKE_OUT=$(/root/telegram_bot/venv/bin/python /root/telegram_bot/smoke_test.py 2>&1)
        if [ $? -ne 0 ]; then
            if [ "$SMOKE_LAST_OK" -eq 1 ]; then
                DETAIL=$(echo "$SMOKE_OUT" | grep -E "ОШИБ|SYNTAX|IMPORT|SETUP|BUILD|MISSING" | head -8)
                send_alert "🚑 SMOKE FAILED на VPS — код на диске сломан (рестарт НЕ делаю):
$DETAIL"
            fi
            SMOKE_LAST_OK=0
        else
            if [ "$SMOKE_LAST_OK" -eq 0 ]; then
                send_alert "✅ SMOKE снова OK — код на диске починен."
            fi
            SMOKE_LAST_OK=1
        fi
    fi
done
