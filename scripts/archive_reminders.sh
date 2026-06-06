#!/bin/bash
# Архивация выполненных/удалённых напоминаний.
# Disabled и старше 30 дней → reminders_archive
# В архиве старше 180 дней → удаление навсегда

unset LD_PRELOAD  # без proxychains DLL init в stdout

DB="/root/telegram_bot/Data/reminders.db"
LOG="/var/log/archive_reminders.log"
NOW=$(date +%s)
T30=$((NOW - 30*86400))
T180=$((NOW - 180*86400))

ts() { date '+%Y-%m-%d %H:%M:%S'; }

echo "[$(ts)] START" >> "$LOG"

# 1) Создать архивную таблицу если нет (структура наследуется от reminders)
sqlite3 "$DB" "CREATE TABLE IF NOT EXISTS reminders_archive AS SELECT *, $NOW AS archived_at_utc_ts FROM reminders WHERE 0;" 2>>"$LOG"
sqlite3 "$DB" "CREATE INDEX IF NOT EXISTS idx_archive_archived ON reminders_archive(archived_at_utc_ts);" 2>>"$LOG"

# 2) Перенос disabled старше 30 дней
TO_ARCHIVE=$(sqlite3 "$DB" "SELECT COUNT(*) FROM reminders WHERE enabled=0 AND next_run_utc_ts < $T30;")
if [ "$TO_ARCHIVE" -gt 0 ]; then
    sqlite3 "$DB" "BEGIN;
        INSERT INTO reminders_archive SELECT *, $NOW FROM reminders WHERE enabled=0 AND next_run_utc_ts < $T30;
        DELETE FROM reminders WHERE enabled=0 AND next_run_utc_ts < $T30;
    COMMIT;" 2>>"$LOG"
fi

# 3) Окончательное удаление из архива старше 180 дней
TO_PURGE=$(sqlite3 "$DB" "SELECT COUNT(*) FROM reminders_archive WHERE archived_at_utc_ts < $T180;")
if [ "$TO_PURGE" -gt 0 ]; then
    sqlite3 "$DB" "DELETE FROM reminders_archive WHERE archived_at_utc_ts < $T180;" 2>>"$LOG"
fi

# 4) Vacuum раз в неделю (если воскресенье)
if [ "$(date +%w)" = "0" ]; then
    sqlite3 "$DB" "VACUUM;" 2>>"$LOG"
fi

ACTIVE=$(sqlite3 "$DB" "SELECT COUNT(*) FROM reminders WHERE enabled=1;")
DISABLED=$(sqlite3 "$DB" "SELECT COUNT(*) FROM reminders WHERE enabled=0;")
ARCHIVE=$(sqlite3 "$DB" "SELECT COUNT(*) FROM reminders_archive;")
SIZE=$(du -h "$DB" | cut -f1)

echo "[$(ts)] archived=$TO_ARCHIVE purged=$TO_PURGE | active=$ACTIVE disabled=$DISABLED archive=$ARCHIVE | size=$SIZE" >> "$LOG"
echo "OK | archived=$TO_ARCHIVE purged=$TO_PURGE | active=$ACTIVE disabled=$DISABLED archive=$ARCHIVE | size=$SIZE"
