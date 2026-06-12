#!/bin/bash
# restore.sh — безопасное восстановление Telegram-бота из бэкапа одной командой.
#
# Использование:
#   /root/restore.sh                      # взять самый свежий бэкап автоматически
#   /root/restore.sh <архив.tar.gz>       # из конкретного архива
#   /root/restore.sh <архив.tar.gz> -y    # без подтверждения
#
# Понимает два формата:
#   • полный  — telegram_bot_backup_*.tar.gz (код + Data, из backup_bots.sh)
#   • данные  — backup_ДАТА.tar.gz (reminders.db + JSON, из backup.sh)
set -uo pipefail

BOT_DIR="/root/telegram_bot"
DATA="$BOT_DIR/Data"
SVC="united_bot"
TS=$(date +%Y%m%d_%H%M%S)
log(){ echo "[restore] $*"; }
fail(){ echo "[restore] ОШИБКА: $*" >&2; exit 1; }

ARCHIVE="${1:-}"
ASSUME_YES="no"
[ "${2:-}" = "-y" ] && ASSUME_YES="yes"
[ "$ARCHIVE" = "-y" ] && { ASSUME_YES="yes"; ARCHIVE=""; }

# 1. Найти архив, если не указан
if [ -z "$ARCHIVE" ]; then
    ARCHIVE=$(ls -t /root/telegram_bot_backup_*.tar.gz /tmp/backup_*.tar.gz \
                    /root/backup_*.tar.gz 2>/dev/null | head -1)
    [ -z "$ARCHIVE" ] && fail "архив не указан и свежий не найден. Укажи путь: restore.sh <файл>"
    log "архив не указан — беру свежий: $ARCHIVE"
fi
[ -f "$ARCHIVE" ] || fail "файл не найден: $ARCHIVE"

# 2. Определить тип
if tar -tzf "$ARCHIVE" 2>/dev/null | grep -q '^telegram_bot/'; then
    MODE="full"
elif tar -tzf "$ARCHIVE" 2>/dev/null | grep -q 'reminders.db'; then
    MODE="data"
else
    fail "не похоже на бэкап бота (нет telegram_bot/ или reminders.db)"
fi
log "тип бэкапа: $MODE"

# 3. Подтверждение
if [ "$ASSUME_YES" != "yes" ]; then
    read -r -p "[restore] Восстановить из «$(basename "$ARCHIVE")» (режим $MODE)? Бот будет остановлен. [y/N] " ans
    case "$ans" in y|Y) ;; *) echo "Отменено."; exit 0;; esac
fi

# 4. Стоп бота
log "останавливаю $SVC..."
systemctl stop "$SVC"

# 5. Распаковка во временную папку
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
tar -xzf "$ARCHIVE" -C "$TMP" || { systemctl start "$SVC"; fail "не удалось распаковать архив"; }

# 6. Снапшот текущего + восстановление
if [ "$MODE" = "full" ]; then
    SNAP="/root/telegram_bot.before_restore_$TS"
    log "снапшот текущего бота → $SNAP"
    cp -a "$BOT_DIR" "$SNAP" || { systemctl start "$SVC"; fail "не удалось снять снапшот"; }
    log "восстанавливаю код + данные (venv сохраняется)..."
    # извлекаем поверх /root: telegram_bot/* заменится, venv не тронется
    tar -xzf "$ARCHIVE" -C /root || { systemctl start "$SVC"; fail "распаковка в /root не удалась"; }
else
    SRC=$(dirname "$(find "$TMP" -name reminders.db 2>/dev/null | head -1)")
    [ -d "$SRC" ] || { systemctl start "$SVC"; fail "в архиве не найден reminders.db"; }
    SNAP="$DATA.before_restore_$TS"
    log "снапшот текущих данных → $SNAP"
    cp -a "$DATA" "$SNAP" || { systemctl start "$SVC"; fail "не удалось снять снапшот данных"; }
    log "копирую данные из $(basename "$SRC")/ ..."
    cp -a "$SRC"/. "$DATA"/ || { systemctl start "$SVC"; fail "копирование данных не удалось"; }
fi

# 7. Проверка целостности БД
CHK=$(python3 -c "import sqlite3;c=sqlite3.connect('$DATA/reminders.db');print(c.execute('PRAGMA integrity_check').fetchone()[0]);c.close()" 2>&1 || echo fail)
log "integrity_check: $CHK"
if [ "$CHK" != "ok" ]; then
    log "⚠️ БД не прошла проверку — откатываю на снапшот $SNAP"
    if [ "$MODE" = "full" ]; then
        rm -rf "$BOT_DIR" && mv "$SNAP" "$BOT_DIR"
    else
        cp -a "$SNAP"/. "$DATA"/
    fi
    systemctl start "$SVC"
    fail "восстановление отменено, выполнен откат"
fi

# 8. Старт и проверка
log "запускаю $SVC..."
systemctl start "$SVC"
sleep 4
if systemctl is-active --quiet "$SVC"; then
    log "✅ Восстановление завершено. Откат при необходимости: снапшот $SNAP"
else
    log "⚠️ бот не поднялся — откатываю"
    if [ "$MODE" = "full" ]; then
        rm -rf "$BOT_DIR" && mv "$SNAP" "$BOT_DIR"
    else
        cp -a "$SNAP"/. "$DATA"/
    fi
    systemctl restart "$SVC"
    fail "бот не запустился после восстановления — выполнен откат"
fi
