#!/bin/bash
# safe-deploy: restart a service with health-check and auto-rollback.
# Usage: safe-deploy SERVICE [commit captured BEFORE git pull]
set -u

SERVICE="${1:-united_bot}"
WAIT=25
POLL=2
DEPLOY_ROOT="${SAFE_DEPLOY_ROOT:-/root}"
ROLLBACK_INPUT="${2:-}"
ROLLBACK_SHA=""

case "$SERVICE" in
  united_bot) WORKDIR="$DEPLOY_ROOT/telegram_bot"; HEALTH_URL="http://127.0.0.1:9102/healthz"; WAIT=120 ;;
  vk_bot)     WORKDIR="$DEPLOY_ROOT/vk_bot";        HEALTH_URL="" ;;
  dashboard)  WORKDIR="$DEPLOY_ROOT/dashboard"; HEALTH_URL="http://127.0.0.1:8081/api/health" ;;
  *) echo "ERR: unknown service $SERVICE (expect united_bot|vk_bot|dashboard)"; exit 2 ;;
esac

TG_TOKEN=$(cat "$DEPLOY_ROOT/telegram_bot/Data/bot_token.txt" 2>/dev/null)
CHAT_ID=507121583
PROXY_LINE=$(grep -E "^socks5 " "${SAFE_DEPLOY_PROXY_CONF:-/etc/proxychains4.conf}" 2>/dev/null | head -1)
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

if [ -n "$ROLLBACK_INPUT" ]; then
  if ! [[ "$ROLLBACK_INPUT" =~ ^[[:xdigit:]]{40}$ ]]; then
    echo "ERR: rollback requires the full commit SHA captured before git pull"; exit 2
  fi
  ROLLBACK_SHA=$(git rev-parse --verify "${ROLLBACK_INPUT}^{commit}" 2>/dev/null) || exit 2
  git merge-base --is-ancestor "$ROLLBACK_SHA" HEAD || {
    echo "ERR: rollback commit is not an ancestor of HEAD"; exit 2;
  }
fi

if git diff --quiet && git diff --cached --quiet; then
  HAS_CHANGES=0
else
  HAS_CHANGES=1
fi
PREV_COMMIT=$(git rev-parse HEAD 2>/dev/null) || exit 2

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
      code=$(curl --noproxy "*" -sS -m 5 -o /dev/null -w "%{http_code}" "$HEALTH_URL" 2>/dev/null)
      if [ "$code" = "200" ]; then ok=1; break; fi
    else
      sleep "$POLL"; elapsed=$((elapsed + POLL))
      [ "$(systemctl is-active "${SERVICE}.service")" = "active" ] && { ok=1; break; }
    fi
  fi
done

if [ "$ok" = "1" ]; then
  #НП: Фиксируем успешно развёрнутый коммит атомарно.
  record_dir="/var/lib/npcore/deployments"
  mkdir -p "$record_dir"
  record_tmp=$(mktemp "$record_dir/.${SERVICE}.sha.XXXXXX")
  printf '%s\n' "$(git -C "$WORKDIR" rev-parse HEAD)" > "$record_tmp"
  chmod 644 "$record_tmp"
  mv -f "$record_tmp" "$record_dir/${SERVICE}.sha"

  echo "OK: $SERVICE is up after ${elapsed}s"
  exit 0
fi

echo "FAIL: $SERVICE did not come up in ${WAIT}s"
ROLLBACK_DONE=0

if [ "$HAS_CHANGES" = "1" ]; then
  if git stash push -u -m "safe-deploy auto-rollback $(date +%F_%T)" >/dev/null 2>&1; then
    ROLLBACK_DONE=1
    ROLLBACK_DESC="uncommitted edits moved to git stash (restore: cd $WORKDIR && git stash pop)"
  else
    ROLLBACK_DESC="git stash failed; code was not rolled back"
  fi
elif [ -n "$ROLLBACK_SHA" ] && [ "$ROLLBACK_SHA" != "$PREV_COMMIT" ]; then
  # The caller explicitly supplied the previous deployed commit. Committed
  # code stays recoverable in origin/master and the local reflog.
  if git reset --hard "$ROLLBACK_SHA"; then
    ROLLBACK_DONE=1
    ROLLBACK_DESC="code restored to $ROLLBACK_SHA (failed revision: $PREV_COMMIT)"
  else
    ROLLBACK_DESC="git reset failed; code was not rolled back"
  fi
else
  ROLLBACK_DESC="previous deployed commit was not supplied; code was not rolled back"
fi

if [ "$ROLLBACK_DONE" = "1" ]; then
  systemctl restart "${SERVICE}.service"
  sleep 5
fi
after=$(systemctl is-active "${SERVICE}.service")
after_health="n/a"
if [ -n "$HEALTH_URL" ]; then
  after_health=$(curl --noproxy "*" -sS -m 5 -o /dev/null -w "%{http_code}" "$HEALTH_URL" 2>/dev/null)
fi

MSG="ALERT safe-deploy: ${SERVICE} failed health check. ${ROLLBACK_DESC}. State: ${after}; HTTP: ${after_health}"
echo "$MSG"
send_alert "$MSG"
exit 1
