#!/bin/bash
# Автоочистка: .bak файлов старше 7 дней, логов, старых бэкапов
LOG="/root/cleanup.log"
echo "$(date '+%Y-%m-%d %H:%M') cleanup start" >> "$LOG"

# 1. .bak файлы старше 7 дней
COUNT=$(find /root/telegram_bot /root/vk_bot -name "*.bak*" -mtime +7 2>/dev/null | wc -l)
find /root/telegram_bot /root/vk_bot -name "*.bak*" -mtime +7 -delete 2>/dev/null
echo "  bak files deleted: $COUNT" >> "$LOG"

# 2. .bak2 файлы (устаревшие переименования)
COUNT2=$(find /root/telegram_bot -name "*.bak2" 2>/dev/null | wc -l)
find /root/telegram_bot -name "*.bak2" -delete 2>/dev/null
echo "  bak2 files deleted: $COUNT2" >> "$LOG"

# 3. Логи run.log.N.gz старше 5 штук
cd /root/telegram_bot
for f in $(ls -t run.log.*.gz 2>/dev/null | tail -n +6); do
    rm -f "$f"
    echo "  removed old log: $f" >> "$LOG"
done

# 4. Пустые .filepart файлы
find /root/telegram_bot -name "*.filepart" -empty -delete 2>/dev/null

# 5. __pycache__ — пересоздаются автоматически
find /root/telegram_bot /root/vk_bot -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null

# 6. Старые бэкапы — оставляем только 2 последних
cd /root
for prefix in telegram_bot_backup vk_bot_backup; do
    for f in $(ls -t ${prefix}_*.tar.gz 2>/dev/null | tail -n +3); do
        rm -f "$f"
        echo "  removed old backup: $f" >> "$LOG"
    done
done

echo "  done" >> "$LOG"

# Чистка id сообщений-повторов старше недели: записи, которые не были
# удалены через кнопку «Сделано» (напоминание погашено иначе).
sqlite3 /root/telegram_bot/Data/reminders.db   "DELETE FROM rem_msgs WHERE ts < strftime('%s','now') - 604800;" 2>/dev/null || true
