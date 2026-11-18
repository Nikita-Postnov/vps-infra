#!/bin/bash
# AdGuard VPN: Telegram has priority; Groq-only failures never interrupt a healthy tunnel.
#   (без арг) ensure: проверить Groq и Telegram, переподключить при сбое Telegram.
#   pick:            ручной перебор IP для восстановления туннеля.
set -u
export LC_ALL=C
KEY_FILE=${ADG_KEY_FILE:-/root/telegram_bot/Data/groq_key.txt}
SOCKS=127.0.0.1:1081
CLI=${ADG_CLI:-/usr/local/bin/adguardvpn-cli}
STATE=${ADG_STATE:-/root/.adguard_best_loc}
OKIP=${ADG_OKIP:-/root/.adguard_groq_ok_ip}     # IP, на котором Groq последний раз пропустил
# Только локации, где Groq реально пропускает IP. Добавь другие через пробел,
# если Groq начнёт их принимать — выбор по минимальному пингу заработает сам.
CANDIDATES=("Netherlands")
MAX=15
LAT_TARGET=1.2
LAT_THRESHOLD=2.5
CURL_M=15
MODELS_URL=https://api.groq.com/openai/v1/models

_auth(){ echo "Authorization: Bearer $(cat "$KEY_FILE" 2>/dev/null)"; }
groq_code(){ curl -s -o /dev/null -m "$CURL_M" -w "%{http_code}" --socks5 "$SOCKS" -H "$(_auth)" "$MODELS_URL" 2>/dev/null; }
# WATCHDOG v2: пинг считаем только по ответам 200 — раньше упавший туннель давал «0.0001 с» и ложное OK
groq_lat(){ local b=99 r c t; for _ in 1 2 3; do r=$(curl -s -o /dev/null -m "$CURL_M" -w "%{http_code} %{time_total}" --socks5 "$SOCKS" -H "$(_auth)" "$MODELS_URL" 2>/dev/null); c=${r%% *}; t=${r##* }; [ "$c" = "200" ] || continue; [ -z "$t" ] && continue; awk "BEGIN{exit !($t<$b)}" && b=$t; done; echo "$b"; }
exit_ip(){ curl -s -m 10 --socks5 "$SOCKS" https://ipinfo.io/ip 2>/dev/null; }

connect_groq(){ # $1 loc, $2 tries -> 0 если поймали 200
  local loc="$1" tries="${2:-$MAX}" i c
  for i in $(seq 1 "$tries"); do
    "$CLI" connect -l "$loc" >/dev/null 2>&1; sleep 3
    c=$(groq_code); [ "$c" = "200" ] && return 0
  done
  return 1
}

pick(){
  echo "=== pick ==="
  local n=${#CANDIDATES[@]} i loc c lat any=""
  for i in $(seq 1 "$MAX"); do
    loc="${CANDIDATES[$(((i-1)%n))]}"
    "$CLI" connect -l "$loc" >/dev/null 2>&1; sleep 3
    c=$(groq_code)
    if [ "$c" = "200" ]; then
      lat=$(groq_lat); any="$loc"
      echo "  try $i $loc: groq=200 lat=${lat}s ip=$(exit_ip)"
      if awk "BEGIN{exit !($lat<=$LAT_TARGET)}"; then
        echo "$loc" > "$STATE"; exit_ip > "$OKIP"; echo "fast enough -> staying ($loc, ${lat}s)"; return 0
      fi
    else
      echo "  try $i $loc: groq=$c"
    fi
  done
  if [ -n "$any" ]; then
    echo "$any" > "$STATE"
    connect_groq "$any" "$MAX" || true
    echo "settled: $any ip=$(exit_ip) groq=$(groq_code)"
  else
    echo "WARN: Groq не пропустил ни один IP; VPN поднят (Telegram OK)"
  fi
}

tg_code(){ curl -s -o /dev/null -m 10 -w "%{http_code}" --socks5-hostname "$SOCKS" https://api.telegram.org/ 2>/dev/null; }

# Сохранён старый маркер повторных ошибок, но ошибки только Groq больше не
# являются основанием переподключать туннель, через который работает Telegram.
STRIKES=${ADG_STRIKES:-/root/.adguard_groq_strikes}
ensure(){
  local c lat bl="" reason tg i ip tries
  c=$(groq_code)
  if [ "$c" != "200" ]; then
    for i in 1 2; do sleep 5; c=$(groq_code); [ "$c" = "200" ] && break; done
  fi
  if [ "$c" = "200" ]; then
    lat=$(groq_lat); ip=$(exit_ip)
    if [ -n "$ip" ] && awk "BEGIN{exit !($lat<=$LAT_THRESHOLD)}"; then
      rm -f "$STRIKES"; echo "$ip" > "$OKIP"
      echo "OK groq=200 lat=${lat}s ip=$ip"; exit 0
    fi
    if [ -z "$ip" ] || [ "$lat" = "99" ]; then
      reason="туннель пропал во время проверки (ip='$ip' lat=${lat})"
    else
      reason="lat ${lat}s > ${LAT_THRESHOLD}s"
    fi
  elif [ "$c" = "000" ]; then
    reason="groq таймаут"
  else
    reason="groq=$c"
  fi
  tg=$(tg_code)
  if [ "$tg" != "000" ]; then
    rm -f "$STRIKES"
    echo "$reason; Telegram отвечает HTTP $tg — VPN не переподключаю"
    exit 0
  fi
  echo "$reason и Telegram не отвечает (туннель недоступен) -> relocate"
  rm -f "$STRIKES"
  [ -f "$STATE" ] && bl=$(cat "$STATE" 2>/dev/null)
  [ -z "$bl" ] && bl="${CANDIDATES[0]}"
  for i in 1; do
    "$CLI" connect -l "$bl" >/dev/null 2>&1; sleep 3
    c=$(groq_code)
    if [ "$c" = "200" ]; then
      lat=$(groq_lat); ip=$(exit_ip)
      [ -n "$ip" ] && echo "$ip" > "$OKIP"
      echo "restored $bl (попытка $i) lat=${lat}s ip=$ip"; exit 0
    fi
  done
  tg=$(tg_code)
  if [ "$tg" != "000" ]; then
    echo "Telegram восстановлен (HTTP $tg), Groq=$c; VPN больше не меняю"
    exit 0
  fi
  echo "туннель не поднялся -> pick"
  pick
}

case "${1:-ensure}" in
  pick) pick ;;
  *) ensure ;;
esac
exit 0
