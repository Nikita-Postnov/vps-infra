#!/bin/bash
source /root/lib_diag.sh 2>/dev/null
export LC_ALL=C
# ═══ Мониторинг сервера с Telegram-алертами ═══
# Проверяет: диск, RAM, CPU, сервисы, прокси
# Не спамит: повторный алерт по тому же поводу — не чаще раза в час

TOKEN=$(cat /root/telegram_bot/Data/bot_token.txt 2>/dev/null)
CHAT_ID=$(cat /root/telegram_bot/Data/gpt_allowed_user_id.txt 2>/dev/null)
COOLDOWN_DIR="/tmp/monitor_cooldown"
mkdir -p "$COOLDOWN_DIR"

send_alert() {
    local key="$1" msg="$2"
    local lock="$COOLDOWN_DIR/$key"
    # Не повторяем тот же алерт чаще раза в час
    if [ -f "$lock" ]; then
        local age=$(( $(date +%s) - $(stat -c %Y "$lock") ))
        [ "$age" -lt 3600 ] && return
    fi
    deliver_alert "$msg" && touch "$lock"
}

deliver_alert() {
    local msg="$1" response
    response=$(proxychains4 -q curl -fsS --max-time 15 -X POST "https://api.telegram.org/bot${TOKEN}/sendMessage" \
        -d chat_id="$CHAT_ID" --data-urlencode "text=$msg" 2>/dev/null) || return 1
    printf '%s' "$response" | /usr/bin/python3 -I -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("ok") is True else 1)' 2>/dev/null || return 1
    echo "[$(date '+%H:%M')] ALERT: $msg"
}

# RESOURCE_POLICY_BEGIN
resource_level() {
    local kind="$1" value="$2" previous="$3"
    case "$kind" in
        disk)
            if (( value >= 95 )); then echo 3
            elif (( value >= 90 )); then echo 2
            elif (( value >= 80 )); then echo 1
            elif (( previous > 0 && value >= 77 )); then echo 1
            else echo 0; fi ;;
        memory)
            if (( value < 5 )); then echo 3
            elif (( value < 15 )); then echo 1
            elif (( previous > 0 && value < 20 )); then echo 1
            else echo 0; fi ;;
        *) return 1 ;;
    esac
}

resource_alert() {
    local kind="$1" value="$2" detail="$3" now previous=0 sent=0 observed=0 streak=0 level interval state tmp extra
    [[ "$value" =~ ^[0-9]{1,3}$ ]] && (( value <= 100 )) || return 1
    state="$RESOURCE_STATE/$kind"
    now=$(date +%s)
    if [[ -f "$state" ]]; then
        if ! read -r previous sent observed streak extra < "$state" ||
           ! [[ "$previous" =~ ^[0-3]$ && "$sent" =~ ^[0-9]{1,12}$ && "$observed" =~ ^[0-3]$ && "$streak" =~ ^[0-2]$ && -z "$extra" ]]; then
            previous=0; sent=0; observed=0; streak=0
        fi
    fi
    level=$(resource_level "$kind" "$value" "$previous") || return 1
    if [[ "$level" == "$observed" ]]; then
        (( streak < 2 )) && streak=$((streak+1))
    else
        observed="$level"; streak=1
    fi
    # Critical conditions are immediate; noncritical memory needs two observations.
    if [[ "$kind" == memory && "$level" != 3 && "$streak" -lt 2 ]]; then
        :
    elif [[ "$level" == 0 && "$previous" != 0 ]]; then
        if deliver_alert "✅ $detail — состояние нормализовалось"; then previous=0; sent="$now"; fi
    elif (( level > 0 )); then
        interval=86400
        (( level == 3 )) && interval=3600
        if (( level != previous || now < sent || now-sent >= interval )); then
            local prefix="⚠️"
            (( level == 3 )) && prefix="🔴 КРИТИЧНО:"
            (( level == 2 )) && prefix="🟠 Повышенная опасность:"
            if deliver_alert "$prefix $detail"; then previous="$level"; sent="$now"; fi
        fi
    fi
    tmp=$(mktemp "$RESOURCE_STATE/.$kind.XXXXXX") || return 1
    if ! printf '%s %s %s %s\n' "$previous" "$sent" "$observed" "$streak" > "$tmp" || ! mv -f -- "$tmp" "$state"; then
        rm -f -- "$tmp"
        return 1
    fi
}
# RESOURCE_POLICY_END

RESOURCE_STATE=/var/lib/npcore-resource-monitor
if ! install -d -m 700 "$RESOURCE_STATE"; then exit 1; fi
exec 8>"$RESOURCE_STATE/lock" || exit 1
flock -n 8 || exit 0

# ── Диск ──
DISK=$(df / | tail -1 | awk '{print $5}' | tr -d '%')
resource_alert disk "$DISK" "Диск: ${DISK}% занято" || echo "resource monitor: disk observation failed" >&2

# ── RAM ──
FREE_MB=$(free -m | awk 'NR==2{print $7}')
RAM_AVAILABLE_PCT=$(awk '/^MemTotal:/ {t=$2} /^MemAvailable:/ {a=$2; seen=1} END {if(t>0 && seen) print int(100*a/t)}' /proc/meminfo)

# ── CPU (быстрая проверка через /proc) ──
CPU=$(awk '{u=$2+$4; t=$2+$4+$5; if(NR==1){pu=u;pt=t} else {print int((u-pu)*100/(t-pt))}}' \
    <(head -1 /proc/stat; sleep 1; head -1 /proc/stat) 2>/dev/null)
# Алертим по устойчивой нагрузке (load average за 1 мин), а не по мгновенному
# пику CPU — иначе разовые задачи (бэкап, tar, переиндексация) шлют ложные
# алерты. Порог load > 4 на 1-ядерном сервере = реальная перегрузка.
LOAD1=$(awk '{print $1}' /proc/loadavg)
LOAD_HIGH=$(awk -v l="$LOAD1" 'BEGIN{print (l+0 > 4.0) ? 1 : 0}')
[ "$LOAD_HIGH" = "1" ] && send_alert "cpu" "$(printf '⚠️ Высокая нагрузка: load %s\n\n%s' "$LOAD1" "$(collect_diag)")"

# ── Сервисы ──
for SVC in united_bot vk_bot; do
    if [ "$SVC" = "united_bot" ]; then
        if ! systemctl is-active cross_monitor > /dev/null 2>&1; then
            send_alert "tg_monitor" "⚠️ cross_monitor не активен. Защитный монитор Telegram-бота не работает; проверь cross_monitor и united_bot."
        fi
        continue
    fi
    if ! systemctl is-active "$SVC" > /dev/null 2>&1; then
        send_alert "svc_$SVC" "🔴 Сервис $SVC упал! Пробую рестарт..."
        systemctl restart "$SVC" 2>/dev/null
        sleep 3
        if systemctl is-active "$SVC" > /dev/null 2>&1; then
            send_alert "svc_${SVC}_ok" "✅ $SVC восстановлен после рестарта"
        else
            send_alert "svc_${SVC}_fail" "🔴 $SVC НЕ удалось запустить!"
        fi
    fi
done

# ── Прокси ──
# Ретрай: одиночное моргание прокси не должно слать алерт. Проверяем дважды
# с паузой 5с, алертим только если ОБА раза прокси не ответил.
_proxy_check() {
    PROXY_CODE=$(proxychains4 -q curl -s -o /dev/null -w "%{http_code}" --max-time 10 https://api.telegram.org 2>/dev/null)
    [ "$PROXY_CODE" = "200" ] || [ "$PROXY_CODE" = "404" ] || [ "$PROXY_CODE" = "302" ]
}
if ! _proxy_check; then
    sleep 5
    if ! _proxy_check; then
        send_alert "proxy" "⚠️ Прокси не отвечает (HTTP: $PROXY_CODE)"
    fi
fi

# ── Swap ──
SWAP_USED=$(free -m | awk 'NR==3{print $3}')
SWAP_ACTIVITY=$(vmstat -y 1 2 2>/dev/null | awk 'NR>2 {i+=$7; o+=$8; n++} END {if(n) printf "si=%.0f so=%.0f KiB/s",i/n,o/n}')
MEM_PSI=$(awk '/^full / {print $2}' /proc/pressure/memory 2>/dev/null)
resource_alert memory "$RAM_AVAILABLE_PCT" "RAM доступно ${RAM_AVAILABLE_PCT}% (${FREE_MB} МиБ); Swap ${SWAP_USED} МиБ; ${SWAP_ACTIVITY:-подкачка неизвестна}; PSI full ${MEM_PSI:-неизвестно}" || echo "resource monitor: memory observation failed" >&2

echo "[$(date '+%H:%M')] disk=${DISK}% ram_free=${FREE_MB}MB load=${LOAD1:-?} proxy=${PROXY_CODE} swap=${SWAP_USED}MB"

# ── История метрик для дашборда (лёгкий мониторинг) ──
# Пишем компактный снапшот в JSONL, храним последние ~1500 точек (≈10 дней при */10).
METRICS_FILE="/root/telegram_bot/Data/metrics.jsonl"
RAM_USED_PCT=$(free | awk 'NR==2{printf "%d", $3*100/$2}')
UNITED_UP=$(systemctl is-active united_bot >/dev/null 2>&1 && echo 1 || echo 0)
VK_UP=$(systemctl is-active vk_bot >/dev/null 2>&1 && echo 1 || echo 0)
DASH_UP=$(systemctl is-active dashboard >/dev/null 2>&1 && echo 1 || echo 0)
printf '{"ts":%s,"disk":%s,"ram_free_mb":%s,"ram_used_pct":%s,"cpu":%s,"load":%s,"swap_mb":%s,"united":%s,"vk":%s,"dash":%s}\n' \
    "$(date +%s)" "${DISK:-0}" "${FREE_MB:-0}" "${RAM_USED_PCT:-0}" "${CPU:-0}" "${LOAD1:-0}" "${SWAP_USED:-0}" "$UNITED_UP" "$VK_UP" "$DASH_UP" \
    >> "$METRICS_FILE" 2>/dev/null
# Ротация: оставляем последние 1500 строк
if [ -f "$METRICS_FILE" ]; then
    LINES=$(wc -l < "$METRICS_FILE" 2>/dev/null || echo 0)
    if [ "${LINES:-0}" -gt 1600 ]; then
        tail -1500 "$METRICS_FILE" > "${METRICS_FILE}.tmp" 2>/dev/null && mv "${METRICS_FILE}.tmp" "$METRICS_FILE"
    fi
fi

