#!/bin/bash
unset LD_PRELOAD
# backup_verify.sh — распаковывает свежий backup в /tmp, проверяет integrity,
# считает строки в БД, проверяет наличие критичных JSON.
# Использование:
#   /root/backup_verify.sh            — обычный режим, логи + alert при фейле
#   /root/backup_verify.sh --silent   — только лог, без TG (для тестов)

ALERT_ON_FAIL=1
[ "$1" = "--silent" ] && ALERT_ON_FAIL=0

LOG=/var/log/backup_verify.log
TG_TOKEN=$(cat /root/telegram_bot/Data/bot_token.txt 2>/dev/null)
CHAT_ID=507121583

PROXY_LINE=$(grep -E "^socks5 " /etc/proxychains4.conf | head -1)
PROXY_HOST=$(echo "$PROXY_LINE" | awk '{print $2}')
PROXY_PORT=$(echo "$PROXY_LINE" | awk '{print $3}')
PROXY_USER=$(echo "$PROXY_LINE" | awk '{print $4}')
PROXY_PASS=$(echo "$PROXY_LINE" | awk '{print $5}')
PROXY="socks5h://${PROXY_USER}:${PROXY_PASS}@${PROXY_HOST}:${PROXY_PORT}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG"
}

alert() {
    log "ALERT: $*"
    if [ "$ALERT_ON_FAIL" = "1" ]; then
        curl -sS --max-time 15 --proxy "$PROXY" \
            "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
            -d chat_id="$CHAT_ID" -d text="⚠️ Backup verify: $*" > /dev/null 2>&1
    fi
}

WORK=/tmp/backup_verify_$$
mkdir -p "$WORK"
trap "rm -rf $WORK" EXIT

OVERALL_OK=1

verify_bot() {
    local name=$1            # tg или vk
    local prefix=$2          # telegram_bot_backup или vk_bot_backup
    local archive
    archive=$(ls -t /root/${prefix}_*.tar.gz 2>/dev/null | head -1)
    if [ -z "$archive" ]; then
        alert "$name: backup-архив не найден"
        OVERALL_OK=0
        return
    fi

    local age_days=$(( ( $(date +%s) - $(stat -c %Y "$archive") ) / 86400 ))
    if [ "$age_days" -gt 8 ]; then
        alert "$name: свежий backup старше 8 дней ($age_days д., $archive)"
        OVERALL_OK=0
        # продолжаем проверять что есть
    fi

    log "$name: проверяю $archive (возраст ${age_days}d)"

    local size=$(stat -c %s "$archive")
    if [ "$size" -lt 1024 ]; then
        alert "$name: backup подозрительно мал (${size} bytes)"
        OVERALL_OK=0
        return
    fi

    local d=$WORK/$name
    mkdir -p "$d"
    if ! tar xzf "$archive" -C "$d" 2>/dev/null; then
        alert "$name: tar распаковка failed"
        OVERALL_OK=0
        return
    fi

    # Найти reminders.db в распакованном
    local db
    db=$(find "$d" -name "reminders.db" -type f 2>/dev/null | head -1)
    if [ -z "$db" ]; then
        alert "$name: reminders.db не найден в архиве"
        OVERALL_OK=0
        return
    fi

    # integrity check
    local integrity
    integrity=$(sqlite3 "$db" "PRAGMA integrity_check;" 2>/dev/null)
    if [ "$integrity" != "ok" ]; then
        alert "$name: integrity_check fail: $integrity"
        OVERALL_OK=0
        return
    fi

    # row counts
    local r_cnt n_cnt
    r_cnt=$(sqlite3 "$db" "SELECT count(*) FROM reminders;" 2>/dev/null || echo "?")
    log "$name: reminders.db ok | integrity=ok | reminders=$r_cnt"

    # критичные JSON (только для TG)
    if [ "$name" = "tg" ]; then
        for f in notes.json todos.json birthdays.json; do
            local jpath
            jpath=$(find "$d" -name "$f" -type f 2>/dev/null | head -1)
            if [ -z "$jpath" ]; then
                alert "tg: $f отсутствует в архиве"
                OVERALL_OK=0
            elif ! python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$jpath" 2>/dev/null; then
                alert "tg: $f битый JSON"
                OVERALL_OK=0
            else
                log "tg: $f ok ($(stat -c %s "$jpath") bytes)"
            fi
        done
    fi
}

log "=== backup_verify start ==="
verify_bot tg telegram_bot_backup
verify_bot vk vk_bot_backup

if [ "$OVERALL_OK" = "1" ]; then
    log "=== ALL OK ==="
    exit 0
else
    log "=== FAIL ==="
    exit 1
fi
