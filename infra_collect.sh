#!/usr/bin/env bash
# Collect infra files into the repo, masking secrets. Run before committing.
set -euo pipefail
REPO=/root/vps-infra

INFRA_SCRIPTS=(
  alert_monitor.py archive_reminders.sh backup_bots.sh backup_verify.sh
  bot_exporter.py cleanup_backups.py cleanup.sh cross_monitor.sh
  diagnose_all.sh geocode_cache_purge.sh gitpush.sh monitor.sh
  safe-deploy.sh smoke_test.sh tunnel_url.sh weekly_report.sh
  cleanup_baks.sh adguard_groq_connect.sh setup_direct.py
  offsite_backup.sh restore.sh migrate_export.py migrate_bootstrap.py
)
UNITS=(united_bot vk_bot cross_monitor alert_monitor bot_exporter dashboard tg_userbot adguardvpn adguard-groq-watchdog ai_ops
       rem_canary db_snapshot backup_verify e2e_nightly)

mask() {
  # mask proxy creds and duckdns token; keep structure
  sed -E \
    -e 's|socks5h?://[^:@/]+:[^@/]+@[0-9.]+:[0-9]+|socks5://PROXY_USER:PROXY_PASS@PROXY_HOST:PROXY_PORT|g' \
    -e 's|(token=)[0-9a-fA-F-]{30,}|\1DUCKDNS_TOKEN|g'
}

# scripts (safe: they read secrets from files) — copy verbatim
for f in "${INFRA_SCRIPTS[@]}"; do
  [ -f "/root/$f" ] && cp -p "/root/$f" "$REPO/scripts/$f"
done

# systemd units
for s in "${UNITS[@]}"; do
  u="/etc/systemd/system/$s.service"
  [ -f "$u" ] && mask < "$u" > "$REPO/systemd/$s.service"
  # drop-ins
  d="/etc/systemd/system/$s.service.d"
  if [ -d "$d" ]; then
    mkdir -p "$REPO/systemd/dropins/$s"
    for c in "$d"/*.conf; do
      [ -f "$c" ] && mask < "$c" > "$REPO/systemd/dropins/$s/$(basename "$c")"
    done
  fi
done

# crontab (masked)
crontab -l 2>/dev/null | mask > "$REPO/cron/crontab.txt" || true

# dashboard (FastAPI + Mini App)
mkdir -p "$REPO/dashboard"
for f in dashboard.py miniapp.html collect_metrics.py test_convert.py test_birthdays.py; do
  [ -f "/root/dashboard/$f" ] && cp -p "/root/dashboard/$f" "$REPO/dashboard/$f"
done
# timers
mkdir -p "$REPO/systemd/timers"
for t in ai_ops adguard-groq-watchdog rem_canary db_snapshot backup_verify e2e_nightly; do
  [ -f "/etc/systemd/system/$t.timer" ] && mask < "/etc/systemd/system/$t.timer" > "$REPO/systemd/timers/$t.timer"
done
# ai_ops agent (без state.json и ai_ops.log)
mkdir -p "$REPO/ai_ops"
for f in ai_ops.py config.json rem_canary.py backup_verify.py db_snapshot.sh e2e_nightly.py pip_lock.py vk_e2e.py; do
  [ -f "/root/ai_ops/$f" ] && cp -p "/root/ai_ops/$f" "$REPO/ai_ops/$f"
done
# ssh client config (ключей там нет; на всякий случай через mask)
mkdir -p "$REPO/ssh"
if [ -f /root/.ssh/config ]; then mask < /root/.ssh/config > "$REPO/ssh/config"; fi
# INFRA-EXT v1: SSH-hardening (вход только по ключу) и конфиги nginx
if [ -d /etc/ssh/sshd_config.d ]; then
  mkdir -p "$REPO/ssh/sshd_config.d"
  for c in /etc/ssh/sshd_config.d/*.conf; do
    [ -f "$c" ] && mask < "$c" > "$REPO/ssh/sshd_config.d/$(basename "$c")"
  done
fi
if [ -d /etc/nginx/sites-available ]; then
  mkdir -p "$REPO/nginx"
  for c in /etc/nginx/sites-available/*; do
    [ -f "$c" ] && mask < "$c" > "$REPO/nginx/$(basename "$c")"
  done
fi
echo "collected $(date -Is)"
