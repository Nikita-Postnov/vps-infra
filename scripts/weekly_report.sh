#!/bin/bash
TOKEN=$(cat /root/telegram_bot/Data/bot_token.txt)
CHAT_ID="-1003710661511"
THREAD_ID="837"
send_tg() {
  proxychains curl -s "https://api.telegram.org/bot$TOKEN/sendMessage" \
    -d "chat_id=$CHAT_ID" \
    -d "message_thread_id=$THREAD_ID" \
    --data-urlencode "text=$1" > /dev/null
}
DATA="/root/telegram_bot/Data"
REMS=$(python3 -c "import sqlite3; c=sqlite3.connect('$DATA/reminders.db'); print(c.execute('SELECT COUNT(*) FROM reminders WHERE enabled=1').fetchone()[0])")
NOTES=$(python3 -c "import json; print(len(json.load(open('$DATA/notes.json'))))" 2>/dev/null || echo 0)
TODOS=$(python3 -c "import json; d=json.load(open('$DATA/todos.json')); print(sum(len(v) for v in d.values()))" 2>/dev/null || echo 0)
BDS=$(python3 -c "import json; print(len(json.load(open('$DATA/birthdays.json'))))" 2>/dev/null || echo 0)
WORDS=$(python3 -c "import json; print(len(json.load(open('$DATA/words.json'))))" 2>/dev/null || echo 0)
DISK=$(df / | tail -1 | tr -s " " | cut -d" " -f5 | tr -d "%")
RAM=$(python3 -c "import psutil; print(int(psutil.virtual_memory().percent))")
MSG="Еженедельный отчёт
Напоминаний активных: $REMS
Заметок: $NOTES
Задач: $TODOS
Дней рождения: $BDS
Слов в словаре: $WORDS
Диск: $DISK%  RAM: $RAM%"
send_tg "$MSG"
echo "Report sent"
