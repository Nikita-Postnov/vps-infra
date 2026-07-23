#!/bin/bash
# backup_bots.sh — еженедельный бэкап обоих ботов с ротацией
# Хранит последние 2 бэкапа, старые удаляет

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
KEEP=2


# Проверка целостности БД перед бэкапом
echo "[$(date)] Checking DB integrity..."
INTEGRITY=$(sqlite3 /root/telegram_bot/Data/reminders.db "PRAGMA integrity_check;" 2>&1)
if [ "$INTEGRITY" != "ok" ]; then
    echo "[$(date)] ❌ DB INTEGRITY FAILED: $INTEGRITY"
    # Отправить алерт в TG
    TG_TOKEN=$(cat /root/telegram_bot/Data/bot_token.txt)
    TG_CHAT=$(cat /root/vk_bot/Data/tg_notify_chat_id.txt 2>/dev/null || echo "")
    if [ -n "$TG_TOKEN" ] && [ -n "$TG_CHAT" ]; then
        proxychains4 -q curl -s -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage"             -d chat_id="$TG_CHAT" -d text="⚠️ DB integrity check FAILED: $INTEGRITY" >/dev/null 2>&1
    fi
else
    echo "[$(date)] ✅ DB integrity OK"
fi

# TG-бот
echo "[$(date)] Backup telegram_bot..."
tar czf "/root/telegram_bot_backup_${TIMESTAMP}.tar.gz" \
    --exclude='venv' --exclude='__pycache__' --exclude='*.pyc' \
    --exclude='vault.db' --exclude='vault.db-*' \
    --exclude='*.session' --exclude='*.session-journal' \
    -C /root telegram_bot

# VK-бот
echo "[$(date)] Backup vk_bot..."
tar czf "/root/vk_bot_backup_${TIMESTAMP}.tar.gz" \
    --exclude='venv' --exclude='__pycache__' --exclude='*.pyc' --exclude='nohup.out' \
    -C /root vk_bot

# Ротация: оставить последние $KEEP бэкапов каждого бота
for prefix in telegram_bot_backup vk_bot_backup; do
    ls -t /root/${prefix}_*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | while read old; do
        echo "[$(date)] Удаляю старый: $old"
        rm -f "$old"
    done
done

# Отправка в TG
TG_TOKEN=$(cat /root/telegram_bot/Data/bot_token.txt)
TG_CHAT=$(cat /root/telegram_bot/Data/gpt_allowed_user_id.txt)
for prefix in telegram_bot_backup vk_bot_backup; do
    LATEST=$(ls -t /root/${prefix}_*.tar.gz 2>/dev/null | head -1)
    if [ -n "$LATEST" ]; then
        SIZE=$(du -h "$LATEST" | cut -f1)
        echo "[$(date)] Отправляю в TG: $LATEST ($SIZE)"
        proxychains4 -q curl -s -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendDocument" \
            -F "chat_id=${TG_CHAT}" \
            -F "document=@${LATEST}" \
            -F "caption=📦 ${prefix} ${TIMESTAMP} ($SIZE)" >/dev/null 2>&1
    fi
done
echo "[$(date)] Backup done."
