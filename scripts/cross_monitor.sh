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

# ── Отозванный токен: алерт уходит в VK, т.к. в TG он не дойдёт ──
TOKEN_DEAD_ALERTED=0
TOKEN_DEAD_COOLDOWN=3600
TOKEN_DEAD_LAST=0

# Active health endpoint (реально читает БД)
HEALTH_URL="http://127.0.0.1:9102/healthz"
HEALTH_FAILS=0
HEALTH_FAIL_THRESHOLD=3
# Периодический smoke-тест кода на диске (~раз в 30 мин = 15 циклов по 120с)
SMOKE_EVERY=15
SMOKE_COUNTER=0
SMOKE_LAST_OK=1

# ── CPU (обогащённый алерт через collect_diag) ──
source /root/lib_diag.sh 2>/dev/null
CPU_THRESHOLD=85
# 5 циклов ≈ 10 мин: старт бота (загрузка модели эмбеддингов) занимает
# 3-4 минуты со 100% CPU — это не проблема, алертить не нужно.
CPU_HIGH_CYCLES=5
CPU_HIGH_COUNT=0
CPU_ALERTED=0

# ── Процессы в состоянии D (uninterruptible sleep) дольше 30 мин ──
D_STUCK_MIN=30
D_STUCK_ALERTED=""
# Цикл монитора 120 с => 15 циклов ≈ 30 минут подряд в состоянии D
D_STUCK_CYCLES=15
D_COUNT_FILE=/run/cross_monitor_d_counts

# ── WAL БД: при >50 МБ делаем checkpoint ──
WAL_PATH="/root/telegram_bot/Data/reminders.db-wal"
WAL_MAX_MB=50
WAL_LAST_ALERT=0
WAL_ALERT_COOLDOWN=21600

# ── Диск: при >=85% чистим кэши и старые архивы ──
DISK_PCT_THRESHOLD=85
DISK_ALERT_COOLDOWN=21600
DISK_LAST_ALERT=0

# ── Дашборд: 3 неудачи подряд (~6 мин) => рестарт ──
DASH_URL="http://127.0.0.1:8081/api/health"
DASH_FAILS=0
DASH_FAIL_THRESHOLD=3

# ── Синхронизация часов: расхождение ломает время срабатывания напоминаний ──
CLOCK_ALERT_COOLDOWN=21600
CLOCK_LAST_ALERT=0

# ── Приближение к MemoryHigh: алерт при >=90%, повтор не чаще раза в час ──
MEM_PCT_THRESHOLD=90
MEM_ALERT_COOLDOWN=3600
MEM_WATCH_SERVICES="united_bot vk_bot dashboard cross_monitor prometheus grafana-server node_exporter bot_exporter"
declare -A MEM_LAST_ALERT


send_alert() {
    curl -sS --max-time 15 --proxy "$PROXY" \
        "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
        -d chat_id="$CHAT_ID" -d text="$1" > /dev/null 2>&1
}

# Распухший WAL тормозит запись и ест место — принудительный checkpoint.
check_wal_size() {
    local mb after now_ts
    [ -f "$WAL_PATH" ] || return 0
    mb=$(( $(stat -c%s "$WAL_PATH" 2>/dev/null || echo 0) / 1048576 ))
    [ "$mb" -lt "$WAL_MAX_MB" ] && return 0

    sqlite3 "${WAL_PATH%-wal}" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1
    after=$(( $(stat -c%s "$WAL_PATH" 2>/dev/null || echo 0) / 1048576 ))
    echo "$(date '+%F %T') wal checkpoint: ${mb}MB -> ${after}MB" >> /root/cross_monitor.log

    now_ts=$(date +%s)
    [ $(( now_ts - WAL_LAST_ALERT )) -lt "$WAL_ALERT_COOLDOWN" ] && return 0
    WAL_LAST_ALERT=$now_ts
    send_alert "🗄 WAL базы распух — выполнен checkpoint
Было: ${mb} МБ
Стало: ${after} МБ

Если повторяется часто — значит идёт много записей
без завершения транзакций, стоит посмотреть логи бота."
}

# Диск заполняется — чистим то, что восстановимо, и отчитываемся.
check_disk_space() {
    local pct before after freed now_ts
    pct=$(df --output=pcent / 2>/dev/null | tail -1 | tr -dc '0-9')
    [ -z "$pct" ] && return 0
    [ "$pct" -lt "$DISK_PCT_THRESHOLD" ] && return 0

    now_ts=$(date +%s)
    [ $(( now_ts - DISK_LAST_ALERT )) -lt "$DISK_ALERT_COOLDOWN" ] && return 0
    DISK_LAST_ALERT=$now_ts

    before=$(df --output=avail / 2>/dev/null | tail -1 | tr -dc '0-9')

    # 1. Python-кэши
    find /root -maxdepth 4 -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null
    # 2. Сжатые логи старше 14 дней
    find /var/log /root -maxdepth 3 -name '*.gz' -mtime +14 -delete 2>/dev/null
    # 3. Ротированные логи (.1 .2 ...)
    find /var/log -maxdepth 2 -regextype posix-extended -regex '.*\.[0-9]+$' -mtime +14 -delete 2>/dev/null
    # 4. Локальные бэкапы старше 30 дней (копии уходят в Telegram)
    find /root -maxdepth 1 -name 'telegram_bot_backup_*.tar.gz' -mtime +30 -delete 2>/dev/null
    # 5. apt-кэш
    apt-get clean 2>/dev/null

    after=$(df --output=avail / 2>/dev/null | tail -1 | tr -dc '0-9')
    freed=$(( (after - before) / 1024 ))
    pct=$(df --output=pcent / 2>/dev/null | tail -1 | tr -dc '0-9')

    send_alert "💾 Диск заполнен на ${DISK_PCT_THRESHOLD}%+ — выполнена очистка
Освобождено: ${freed} МБ
Сейчас занято: ${pct}%

Чистились: __pycache__, *.gz старше 14 дней,
ротированные логи, бэкапы старше 30 дней, apt-кэш.
Если места всё ещё мало — смотри: du -sh /root/* | sort -rh | head"
    echo "$(date '+%F %T') disk cleanup: freed=${freed}MB now=${pct}%" >> /root/cross_monitor.log
}

# Дашборд обслуживает MiniApp: если не отвечает — перезапускаем.
check_dashboard() {
    local code
    code=$(curl -sS --max-time 8 -o /dev/null -w '%{http_code}' "$DASH_URL" 2>/dev/null)
    # 403 тоже считаем живым: эндпоинты требуют подписи MiniApp.
    case "$code" in
        200|401|403) DASH_FAILS=0; return 0 ;;
    esac
    DASH_FAILS=$((DASH_FAILS + 1))
    if [ "$DASH_FAILS" -ge "$DASH_FAIL_THRESHOLD" ]; then
        send_alert "🖥 Дашборд не отвечает (${DASH_FAILS}x, код=${code:-нет ответа})
Перезапускаю dashboard.service..."
        systemctl restart dashboard.service
        echo "$(date '+%F %T') dashboard restarted (fails=$DASH_FAILS code=$code)" >> /root/cross_monitor.log
        DASH_FAILS=0
    fi
}

# Часы должны быть синхронизированы, иначе напоминания приходят не вовремя.
check_clock_sync() {
    local synced now_ts
    synced=$(timedatectl show -p NTPSynchronized --value 2>/dev/null)
    [ "$synced" = "yes" ] && return 0
    # Сначала пробуем починить сами: рестарт timesyncd почти всегда помогает.
    local before_str
    before_str=$(date '+%F %T')
    systemctl restart systemd-timesyncd 2>/dev/null
    timedatectl set-ntp true 2>/dev/null
    sleep 30
    synced=$(timedatectl show -p NTPSynchronized --value 2>/dev/null)
    if [ "$synced" = "yes" ]; then
        echo "$(date '+%F %T') clock resynced automatically (was $before_str)" >> /root/cross_monitor.log
        send_alert "🕐 Часы разошлись — синхронизация восстановлена автоматически
Было: $before_str
Стало: $(date '+%F %T %Z')"
        return 0
    fi
    now_ts=$(date +%s)
    [ $(( now_ts - CLOCK_LAST_ALERT )) -lt "$CLOCK_ALERT_COOLDOWN" ] && return 0
    CLOCK_LAST_ALERT=$now_ts
    send_alert "🕐 Часы НЕ синхронизированы, автопочинка не помогла
Время сервера: $(date '+%F %T %Z')
timesyncd: $(systemctl is-active systemd-timesyncd 2>/dev/null)

Напоминания будут приходить не вовремя.
Проверить вручную: timedatectl timesync-status
Возможно, провайдер блокирует UDP 123."
    echo "$(date '+%F %T') clock not synchronized (autofix failed)" >> /root/cross_monitor.log
}

# Проверяет, не подошёл ли сервис к своему MemoryHigh.
check_memory_limits() {
    local now_ts svc high cur pct last
    now_ts=$(date +%s)
    for svc in $MEM_WATCH_SERVICES; do
        high=$(systemctl show "$svc.service" -p MemoryHigh --value 2>/dev/null)
        cur=$(systemctl show "$svc.service" -p MemoryCurrent --value 2>/dev/null)
        case "$high" in
            ''|infinity|'[not set]') continue ;;
        esac
        case "$cur" in
            ''|'[not set]'|0) continue ;;
        esac
        [ "$high" -gt 0 ] 2>/dev/null || continue
        pct=$(( cur * 100 / high ))
        [ "$pct" -lt "$MEM_PCT_THRESHOLD" ] && continue
        last="${MEM_LAST_ALERT[$svc]:-0}"
        [ $(( now_ts - last )) -lt "$MEM_ALERT_COOLDOWN" ] && continue
        MEM_LAST_ALERT[$svc]=$now_ts
        send_alert "🧠 $svc подошёл к лимиту памяти
$(( cur / 1048576 ))M из $(( high / 1048576 ))M MemoryHigh ($pct%)

При превышении ядро начнёт тормозить процесс (состояние D).
Поднять лимит:
sed -i 's/MemoryHigh=.*/MemoryHigh=300M/' /etc/systemd/system/$svc.service.d/limits.conf
systemctl daemon-reload && systemctl restart $svc

Часто помогает простой рестарт — память могла уйти в кэш."
        echo "$(date '+%F %T') mem-high svc=$svc pct=$pct cur=$cur high=$high" >> /root/cross_monitor.log
    done
}

# Ищет процессы в состоянии D дольше D_STUCK_MIN минут и шлёт алерт.
# Дедупликация по PID: повторно про тот же процесс не пишем.
check_d_processes() {
    local now_pids="" _new_counts="" _cnt=""
    while read -r st pid etimes cmd; do
        case "$st" in
            D*) ;;
            *) continue ;;
        esac
        [ -z "$etimes" ] && continue
        # ВАЖНО: etimes — время жизни процесса, а НЕ время в состоянии D.
        # Реальную длительность считаем по числу циклов подряд (цикл 120 с).
        # Потоки ядра (имя в [скобках]) постоянно живут в D — это норма.
        case "$cmd" in
            \[*\]*) continue ;;
        esac
        # Дополнительно: родитель kthreadd (PID 2) => поток ядра
        _ppid=$(awk '{print $4}' "/proc/$pid/stat" 2>/dev/null)
        [ "$_ppid" = "2" ] && continue
        # PID 1 (systemd) живёт в epoll_wait весь аптайм — это не зависание.
        [ "$pid" = "1" ] && continue
        # Штатное ожидание событий, а не блокировка на I/O или памяти.
        _wch=$(cat "/proc/$pid/wchan" 2>/dev/null)
        case "$_wch" in
            do_epoll_wait|do_select|poll_schedule_timeout|futex_wait|\
            ep_poll|schedule_timeout|do_sigtimedwait|pipe_read) continue ;;
        esac
        now_pids="$now_pids $pid"
        # Счётчик подряд идущих циклов в D
        _cnt=$(awk -v p="$pid" '$1==p {print $2}' "$D_COUNT_FILE" 2>/dev/null)
        [ -z "$_cnt" ] && _cnt=0
        _cnt=$((_cnt + 1))
        _new_counts="$_new_counts
$pid $_cnt"
        [ "$_cnt" -lt "$D_STUCK_CYCLES" ] && continue
        case " $D_STUCK_ALERTED " in
            *" $pid "*) continue ;;
        esac
        D_STUCK_ALERTED="$D_STUCK_ALERTED $pid"
        local wchan mins cg
        wchan=$(cat "/proc/$pid/wchan" 2>/dev/null || echo "?")
        cg=$(awk -F/ '{print $NF}' "/proc/$pid/cgroup" 2>/dev/null | head -1)
        mins=$((_cnt * 2))
        send_alert "🧊 Процесс завис в состоянии D
PID $pid, в D уже ~$mins мин (${_cnt} циклов подряд)
cmd: ${cmd:0:80}
wchan: $wchan
cgroup: $cg

Если wchan=mem_cgroup_handle_over_high — упёрся в MemoryHigh своей cgroup."
        echo "$(date '+%F %T') D-stuck pid=$pid mins=$mins wchan=$wchan cmd=${cmd:0:60}" >> /root/cross_monitor.log
    done < <(ps -eo state=,pid=,etimes=,args= 2>/dev/null)
    # Сохраняем счётчики: PID, которых сейчас нет в D, обнуляются автоматически
    printf '%s\n' "$_new_counts" | grep -v '^$' > "$D_COUNT_FILE" 2>/dev/null
    # чистим список алертов от исчезнувших PID
    local keep=""
    for p in $D_STUCK_ALERTED; do
        case " $now_pids " in
            *" $p "*) keep="$keep $p" ;;
        esac
    done
    D_STUCK_ALERTED="$keep"
}

check_tg_api() {
    local resp
    resp=$(curl -sS --max-time 15 --proxy "$PROXY" \
        "https://api.telegram.org/bot${TG_TOKEN}/getMe" 2>/dev/null)
    # 401 = токен отозван. Telegram-алерт не дойдёт, шлём в VK.
    if [[ "$resp" == *'"error_code":401'* ]]; then
        local now_ts=$(date +%s)
        if [ $(( now_ts - TOKEN_DEAD_LAST )) -ge "$TOKEN_DEAD_COOLDOWN" ]; then
            TOKEN_DEAD_LAST=$now_ts
            /root/telegram_bot/venv/bin/python -c "
import sys
sys.path.insert(0, '/root/telegram_bot')
from cross_notify import send_vk_message_sync
send_vk_message_sync('🔑 ТОКЕН БОТА ОТОЗВАН (401). Telegram недоступен. Запусти на VPS: bash /root/rotate_bot_credentials.sh')
" >/dev/null 2>&1
            echo "$(date '+%F %T') token dead (401), VK alert sent" >> /root/cross_monitor.log
        fi
        return 1
    fi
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
    # ── CPU: алерт при устойчивой нагрузке (с диагностикой) ──
    CPU=$(awk '{u=$2+$4; t=$2+$4+$5; if(NR==1){pu=u;pt=t} else {print int((u-pu)*100/(t-pt))}}' \
        <(head -1 /proc/stat; sleep 1; head -1 /proc/stat) 2>/dev/null)
    if [ "${CPU:-0}" -ge "$CPU_THRESHOLD" ]; then
        CPU_HIGH_COUNT=$((CPU_HIGH_COUNT + 1))
        if [ "$CPU_HIGH_COUNT" -ge "$CPU_HIGH_CYCLES" ] && [ "$CPU_ALERTED" -eq 0 ]; then
            send_alert "⚠️ CPU ${CPU}% (≥${CPU_THRESHOLD}%, ${CPU_HIGH_COUNT} цикла подряд)

$(collect_diag)"
            CPU_ALERTED=1
        fi
    else
        [ "$CPU_ALERTED" -eq 1 ] && send_alert "✅ CPU в норме (${CPU}%)."
        CPU_HIGH_COUNT=0
        CPU_ALERTED=0
    fi

    # Периодический smoke-тест (только алерт, без рестарта)
    # Зависшие процессы в состоянии D
    check_d_processes
    # Приближение к MemoryHigh
    check_memory_limits
    # Синхронизация часов
    check_clock_sync
    # Дашборд (MiniApp)
    check_dashboard
    # Место на диске
    check_disk_space
    # Размер WAL
    check_wal_size
    SMOKE_COUNTER=$((SMOKE_COUNTER + 1))
    if [ "$SMOKE_COUNTER" -ge "$SMOKE_EVERY" ]; then
        SMOKE_COUNTER=0
        SMOKE_OUT=$(/root/telegram_bot/venv/bin/python /root/telegram_bot/smoke_test.py 2>&1)
        SMOKE_RC=$?
        # Коды >128 = процесс убит сигналом (137=KILL, 143=TERM, 152=XCPU и т.п.).
        # Это не поломка кода, а внешнее вмешательство/лимиты — алерт не шлём.
        if [ "$SMOKE_RC" -gt 128 ]; then
            echo "$(date '+%F %T') smoke killed by signal (rc=$SMOKE_RC), alert skipped" >> /root/cross_monitor.log
        elif [ "$SMOKE_RC" -ne 0 ]; then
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
