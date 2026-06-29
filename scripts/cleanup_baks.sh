#!/usr/bin/env bash
# Удаляет патчер-бэкапы (*.py/.sh/.html/.json .bak.*) старше N дней.
# НЕ трогает ручные бэкапы вроде .bashrc.bak (нет расширения перед .bak).
DAYS=14
LOG=/root/cleanup_baks.log
DIRS=(/root /root/dashboard /root/telegram_bot/Data /root/vps-infra)
ts() { date '+%Y-%m-%d %H:%M:%S'; }
found=$(find "${DIRS[@]}" -maxdepth 1 \
  \( -name "*.py.bak.*" -o -name "*.sh.bak.*" -o -name "*.html.bak.*" -o -name "*.json.bak.*" \) \
  -mtime +$DAYS 2>/dev/null)
if [ -n "$found" ]; then
  count=$(echo "$found" | wc -l)
  echo "$(ts) удаляю $count файл(ов):" >> "$LOG"
  echo "$found" >> "$LOG"
  echo "$found" | xargs -r rm -f
else
  echo "$(ts) нечего удалять" >> "$LOG"
fi
