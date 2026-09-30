#!/bin/bash
# db_snapshot.sh — ежечасный снимок reminders.db и vault.db (sqlite .backup —
# консистентный снимок живой БД). 24 снимка по кругу: файл = час суток.
# Нужен, чтобы при порче БД терять не сутки, а максимум час.
# Восстановить:  systemctl stop united_bot && cp Data/backups/hourly/reminders_HH.db Data/reminders.db && systemctl start united_bot
unset LD_PRELOAD
D="${SNAP_DATA:-/root/telegram_bot/Data}"
OUT="$D/backups/hourly"
mkdir -p "$OUT"
H=$(date +%H)
rc=0
for db in reminders vault; do
    [ -f "$D/$db.db" ] || continue
    if sqlite3 "$D/$db.db" ".backup '$OUT/.${db}_$H.tmp'"; then
        mv -f "$OUT/.${db}_$H.tmp" "$OUT/${db}_$H.db"
    else
        rm -f "$OUT/.${db}_$H.tmp"; echo "снимок $db не удался"; rc=1
    fi
done
chmod 600 "$OUT"/*.db 2>/dev/null
exit $rc
