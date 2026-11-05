#!/bin/bash
# AdGuard VPN: держит канал на IP, который Groq пропускает (200), предпочитая
# быстрый по задержке. Telegram работает на любом IP.
#   (без арг) ensure: проверить текущее; переселяться при 403 или высоком пинге.
#   pick:            перебрать IP кандидатов и осесть на проходящем/быстром.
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

# STRIKES v1: туннель рвём, только если проблема устойчивая. Telegram важнее Groq:
# каждое переподключение = 20+ с без бота. Раньше хватало ОДНОГО таймаута Groq.
#   туннель мёртв (Telegram не отвечает)      -> переподключаем сразу
#   Groq 403 / высокий пинг, Telegram жив     -> только со 2-й проверки подряд (~3 мин)
#   Groq таймаут, Telegram жив                -> со 5-й подряд (~12 мин): почти всегда это
#                                                сбой самого Groq, переезд не поможет
STRIKES=${ADG_STRIKES:-/root/.adguard_groq_strikes}
ensure(){
  local c lat bl="" reason tg n need i kind tries
  c=$(groq_code)
  if [ "$c" != "200" ]; then
    for i in 1 2; do sleep 5; c=$(groq_code); [ "$c" = "200" ] && break; done
  fi
  if [ "$c" = "200" ]; then
    lat=$(groq_lat); ip=$(exit_ip)
    if [ -n "$ip" ] && awk "BEGIN{exit !($lat<=$LAT_THRESHOLD)}"; then
      rm -f "$STRIKES"; echo "$ip" > "$OKIP"; echo "OK groq=200 lat=${lat}s ip=$ip"; exit 0
    fi
    if [ -z "$ip" ] || [ "$lat" = "99" ]; then
      reason="туннель пропал во время проверки (ip='$ip' lat=${lat})"; need=1; kind=timeout
    else
      reason="lat ${lat}s > ${LAT_THRESHOLD}s"; need=2; kind=lat
    fi
  elif [ "$c" = "000" ]; then
    reason="groq таймаут"; need=5; kind=timeout
  else
    reason="groq=$c"; need=2; [ "$c" = "403" ] && kind=403 || kind=other
    if [ "$c" = "403" ]; then             # AdGuard сам сменил IP на тот, что Groq не пускает, — не ждём 2-ю проверку
      ip=$(exit_ip); okip=$(cat "$OKIP" 2>/dev/null)
      if [ -n "$ip" ] && [ -n "$okip" ] && [ "$ip" != "$okip" ]; then need=1; reason="groq=403 на новом IP $ip (был $okip)"; fi
    fi
  fi
  tg=$(tg_code)
  if [ "$tg" != "000" ]; then
    n=$(( $(cat "$STRIKES" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STRIKES"
    if [ "$n" -lt "$need" ]; then
      echo "$reason, но туннель жив (telegram=$tg) -> не трогаю ($n/$need)"; exit 0
    fi
    echo "$reason $n раз подряд -> relocate"
  else
    echo "$reason и Telegram не отвечает (туннель мёртв) -> relocate"; kind=dead
  fi
  rm -f "$STRIKES"
  [ -f "$STATE" ] && bl=$(cat "$STATE" 2>/dev/null)
  [ -z "$bl" ] && bl="${CANDIDATES[0]}"
  # 403/пинг — лотерея IP, есть смысл попробовать несколько раз; иначе — одна попытка
  tries=1; [ "$kind" = "403" ] || [ "$kind" = "lat" ] && tries=5
  for i in $(seq 1 "$tries"); do
    "$CLI" connect -l "$bl" >/dev/null 2>&1; sleep 3
    c=$(groq_code)
    if [ "$c" = "200" ]; then lat=$(groq_lat); ip=$(exit_ip); [ -n "$ip" ] && echo "$ip" > "$OKIP"; echo "restored $bl (попытка $i) lat=${lat}s ip=$ip"; exit 0; fi
  done
  tg=$(tg_code)
  if [ "$tg" != "000" ]; then
    echo "Groq всё ещё $c, но Telegram работает (telegram=$tg) -> туннель больше не дёргаю"; exit 0
  fi
  echo "туннель не поднялся -> pick"
  pick
}


ensure_safe(){
  local tg now last loc rc

  exec 9>"${ADG_LOCK_FILE:-/run/lock/npcore_adguard.lock}" || return 1

  if ! flock -n 9; then
    echo "Восстановление VPN уже выполняется"
    return 0
  fi

  tg=$(tg_code)

  case "$tg" in
    [1-5][0-9][0-9])
      echo "Telegram работает (HTTP=$tg): VPN не переключаю"
      return 0
      ;;
  esac

  sleep 5
  tg=$(tg_code)

  case "$tg" in
    [1-5][0-9][0-9])
      echo "Telegram восстановился: VPN не переключаю"
      return 0
      ;;
  esac

  now=$(date +%s)
  last=$(cat "${ADG_RECONNECT_TS:-/root/.adguard_last_reconnect}" 2>/dev/null || echo 0)

  case "$last" in
    ''|*[!0-9]*) last=0 ;;
  esac

  if [ "$last" -le "$now" ] && [ "$((now-last))" -lt 600 ]; then
    echo "Переподключение запрещено: действует интервал 10 минут"
    return 1
  fi

  printf '%s\n' "$now" > "${ADG_RECONNECT_TS:-/root/.adguard_last_reconnect}" || return 1

  loc=$(cat "$STATE" 2>/dev/null || true)
  [ -n "$loc" ] || loc="${CANDIDATES[0]}"

  echo "Telegram недоступен после двух проверок: одна попытка восстановления"

  "$CLI" connect -l "$loc" >/dev/null 2>&1
  rc=$?

  sleep 3
  tg=$(tg_code)

  case "$tg" in
    200|302)
      echo "Telegram восстановлен: HTTP=$tg"
      return 0
      ;;
  esac

  echo "Восстановление не подтверждено: HTTP=$tg, rc=$rc"
  return 1
}

case "${1:-ensure}" in
  pick) pick ;;
  *) ensure_safe; exit $? ;;
esac
exit 0
