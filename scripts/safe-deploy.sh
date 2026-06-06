#!/bin/bash
# safe-deploy: restart a service with health-check and auto-rollback.
# Usage: safe-deploy united_bot | safe-deploy vk_bot
set -u

SERVICE="${1:-united_bot}"
WAIT=25
POLL=2

case "$SERVICE" in
  united_bot) WORKDIR="/root/telegram_bot"; HEALTH_URL="http://127.0.0.1:9102/healthz" ;;
  vk_bot)     WORKDIR="/root/vk_bot";        HEALTH_URL="" ;;
  *) echo "ERR: unknown service $SERVICE (expect united_bot|vk_bot)"; exit 2 ;;
esac

TG_TOKEN=$(cat /root/telegram_bot/Data/bot_token.txt 2>/dev/null)
CHAT_ID=507121583
PROXY_LINE=$(grep -E "^socks5 " /etc/proxychains4.conf 2>/dev/null | head -1)
PH=$(echo "$PROXY_LINE" | awk '{print $2}')
PP=$(echo "$PROXY_LINE" | awk '{print $3}')
PU=$(echo "$PROXY_LINE" | awk '{print $4}')
PW=$(echo "$PROXY_LINE" | awk '{print $5}')
PROXY="socks5h://${PU}:${PW}@${PH}:${PP}"

send_alert() {
  [ -z "$TG_TOKEN" ] && return
  curl -sS --max-time 15 --proxy "$PROXY" \
    "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
    -d chat_id="$CHAT_ID" -d text="$1" > /dev/null 2>&1
}

cd "$WORKDIR" || { echo "ERR: no dir $WORKDIR"; exit 2; }

if git diff --quiet && git diff --cached --quiet; then
  HAS_CHANGES=0
else
  HAS_CHANGES=1
fi
PREV_COMMIT=$(git rev-parse --short HEAD 2>/dev/null)

echo "deploy $SERVICE (workdir=$WORKDIR commit=$PREV_COMMIT uncommitted=$HAS_CHANGES)"

systemctl restart "${SERVICE}.service"

ok=0
elapsed=0
while [ "$elapsed" -lt "$WAIT" ]; do
  sleep "$POLL"
  elapsed=$((elapsed + POLL))
  state=$(systemctl is-active "${SERVICE}.service")
  if [ "$state" = "active" ]; then
    if [ -n "$HEALTH_URL" ]; then
      code=$(curl -sS -m 5 -o /dev/null -w "%{http_code}" "$HEALTH_URL" 2>/dev/null)
      if [ "$code" = "200" ]; then ok=1; break; fi
    else
      sleep "$POLL"; elapsed=$((elapsed + POLL))
      [ "$(systemctl is-active "${SERVICE}.service")" = "active" ] && { ok=1; break; }
    fi
  fi
done

if [ "$ok" = "1" ]; then
  echo "OK: $SERVICE is up after ${elapsed}s"
  exit 0
fi

echo "FAIL: $SERVICE did not come up in ${WAIT}s - rolling back"

if [ "$HAS_CHANGES" = "1" ]; then
  git stash push -u -m "safe-deploy auto-rollback $(date +%F_%T)" >/dev/null 2>&1
  ROLLBACK_DESC="uncommitted edits moved to git stash (restore: cd $WORKDIR && git stash pop)"
else
  echo "WARN: all changes committed - auto-stash wont help. Manual: git reset --hard ${PREV_COMMIT}~1"
  ROLLBACK_DESC="changes were committed, manual reset needed"
fi

systemctl restart "${SERVICE}.service"
sleep 5
after=$(systemctl is-active "${SERVICE}.service")

MSG="ALERT safe-deploy: ${SERVICE} crashed after restart. Rollback done - ${ROLLBACK_DESC}. State after rollback: ${after}"
echo "$MSG"
send_alert "$MSG"
exit 1
