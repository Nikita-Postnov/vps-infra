#!/bin/bash
# AdGuard VPN: держит канал на IP, который Groq пропускает (200), предпочитая
# быстрый по задержке. Telegram работает на любом IP.
#   (без арг) ensure: проверить текущее; переселяться при 403 или высоком пинге.
#   pick:            перебрать IP кандидатов и осесть на проходящем/быстром.
set -u
export LC_ALL=C
KEY_FILE=/root/telegram_bot/Data/groq_key.txt
SOCKS=127.0.0.1:1081
CLI=/usr/local/bin/adguardvpn-cli
STATE=/root/.adguard_best_loc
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
groq_lat(){ local b=99 t; for _ in 1 2 3; do t=$(curl -s -o /dev/null -m "$CURL_M" -w "%{time_total}" --socks5 "$SOCKS" -H "$(_auth)" "$MODELS_URL" 2>/dev/null); [ -z "$t" ] && t=99; awk "BEGIN{exit !($t<$b)}" && b=$t; done; echo "$b"; }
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
        echo "$loc" > "$STATE"; echo "fast enough -> staying ($loc, ${lat}s)"; return 0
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

ensure(){
  local c lat bl=""
  c=$(groq_code)
  if [ "$c" = "200" ]; then
    lat=$(groq_lat)
    awk "BEGIN{exit !($lat<=$LAT_THRESHOLD)}" && { echo "OK groq=200 lat=${lat}s ip=$(exit_ip)"; exit 0; }
    echo "lat ${lat}s > ${LAT_THRESHOLD}s -> relocate"
  else
    echo "groq=$c -> relocate"
  fi
  [ -f "$STATE" ] && bl=$(cat "$STATE" 2>/dev/null)
  if [ -n "$bl" ] && connect_groq "$bl" "$MAX"; then
    lat=$(groq_lat); echo "restored $bl lat=${lat}s ip=$(exit_ip)"; exit 0
  fi
  pick
}

case "${1:-ensure}" in
  pick) pick ;;
  *) ensure ;;
esac
exit 0
