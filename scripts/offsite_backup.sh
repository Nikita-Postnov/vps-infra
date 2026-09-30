#!/bin/bash
# offsite_backup.sh v2 — зашифрованный офсайт-бэкап в приватный git-репо.
#
# Архив шифруется публичным GPG-ключом. Приватного ключа на VPS нет —
# расшифровать бэкап здесь невозможно даже под root (осознанно).
#
# v2 (2026-09-29):
#  • без истории git: каждый раз ОДИН коммит (orphan) + force-push — репо больше
#    не растёт (раньше .git копил каждый недельный архив навсегда, 488 МБ+);
#  • из архива убраны .git и *.bak* (код и так на GitHub) — архив в разы меньше;
#  • добавлены tg_userbot и ai_ops (session.txt / *.session НЕ попадают);
#  • файл >90 МБ режется на части (лимит GitHub — 100 МБ на файл);
#  • результат пишется в /root/ai_ops/offsite.json — его видит внешний сторож.
#
# Восстановление:
#   cat backup_ДАТА.tar.gz.gpg* | gpg --decrypt | tar xzf -
set -uo pipefail
unset LD_PRELOAD

REPO="${OFFSITE_REPO:-/root/backups-offsite}"
RECIPIENT="${OFFSITE_RECIPIENT:-vps-backup}"
SRC_ROOT="${OFFSITE_SRC:-/root}"
STATUS="${OFFSITE_STATUS:-/root/ai_ops/offsite.json}"
BRANCH="${OFFSITE_BRANCH:-master}"
KEEP=4
PART_MB="${OFFSITE_PART_MB:-90}"
TS=$(date +%Y%m%d_%H%M%S)
TMP="/tmp/offsite_${TS}.tar.gz"
BASE="backup_${TS}.tar.gz.gpg"

log() { echo "[$(date '+%F %T')] $*"; }
status() {  # ok(true/false) detail
    local d; d=$(printf '%s' "$2" | sed 's/\\/\\\\/g; s/"/\\"/g')
    mkdir -p "$(dirname "$STATUS")"
    printf '{"ts": %s, "ok": %s, "detail": "%s"}\n' "$(date +%s)" "$1" "$d" > "$STATUS.tmp" && mv "$STATUS.tmp" "$STATUS"
}
die() { log "ОШИБКА: $*"; status false "$*"; rm -f "$TMP" "$REPO/$BASE" "$REPO/$BASE".part-* 2>/dev/null; exit 1; }

gpg --list-keys "$RECIPIENT" >/dev/null 2>&1 || die "GPG-ключ '$RECIPIENT' не найден (gpg --import vps-backup-pub.asc)"
[ -d "$REPO/.git" ] || die "нет git-репо $REPO"

DIRS=()
for d in telegram_bot vk_bot dashboard tg_userbot ai_ops; do
    [ -d "$SRC_ROOT/$d" ] && DIRS+=("$d")
done

ETC_DIR="${OFFSITE_ETC:-/etc}"
ETC_ARGS=()
[ -f "$ETC_DIR/proxychains4.conf" ] && ETC_ARGS=(-C "$ETC_DIR" proxychains4.conf)

log "Сборка архива: ${DIRS[*]}"
tar czf "$TMP" \
    --exclude='.git' \
    --exclude='venv' --exclude='.venv' --exclude='node_modules' \
    --exclude='__pycache__' --exclude='*.pyc' \
    --exclude='Data/backups' \
    --exclude='bot.log*' --exclude='run.log*' --exclude='*.log' --exclude='*.log.[0-9]*' \
    --exclude='*.bak' --exclude='*.bak.*' --exclude='*.bak_*' \
    --exclude='*.session' --exclude='*.session-journal' --exclude='session.txt' \
    -C "$SRC_ROOT" "${DIRS[@]}" \
    "${ETC_ARGS[@]}" 2>/tmp/offsite_tar.err
rc=$?
# 1 = «файл изменился во время чтения» (живые логи/БД) — не фатально
[ $rc -le 1 ] || die "tar завершился с кодом $rc: $(tail -c 200 /tmp/offsite_tar.err)"
[ -s "$TMP" ] || die "архив пуст"
log "Архив собран: $(du -h "$TMP" | cut -f1)"

gpg --batch --yes --trust-model always --encrypt --recipient "$RECIPIENT" \
    --output "$REPO/$BASE" "$TMP" || die "шифрование не удалось"
rm -f "$TMP"
[ -s "$REPO/$BASE" ] || die "зашифрованный файл пуст"
SIZE_B=$(stat -c %s "$REPO/$BASE")
SIZE_H=$(du -h "$REPO/$BASE" | cut -f1)
log "Зашифровано: $SIZE_H"

if [ "$SIZE_B" -gt $((PART_MB * 1024 * 1024)) ]; then
    split -b "${PART_MB}M" -d -a 2 "$REPO/$BASE" "$REPO/$BASE.part-" || die "split не удался"
    rm -f "$REPO/$BASE"
    log "Больше ${PART_MB} МБ — разрезан на части: $(ls "$REPO/$BASE".part-* | wc -l)"
fi

cd "$REPO" || die "нет $REPO"
# Ротация: держим KEEP последних наборов (набор = один TS, возможно из частей)
ls backup_*.tar.gz.gpg* 2>/dev/null | sed -E 's/(\.tar\.gz\.gpg).*/\1/' | sort -u | sort -r \
    | tail -n +$((KEEP + 1)) | while read -r old; do
        log "Удаляю старый: $old"
        rm -f "$old" "$old".part-*
    done

# Один коммит без истории → force-push. Старые архивы в истории больше не копятся.
git checkout -q --orphan offsite_tmp || die "git orphan не удался"
git add -A
git -c user.name="offsite" -c user.email="offsite@localhost" commit -q -m "offsite ${TS} (последние ${KEEP})" \
    || die "git commit не удался"
git branch -D "$BRANCH" >/dev/null 2>&1
git branch -m "$BRANCH"
PUSH_ERR=$(git push -q -f origin "$BRANCH" 2>&1) || die "push не прошёл: $(echo "$PUSH_ERR" | tail -2 | tr '\n' ' ')"
git reflog expire --expire=now --all 2>/dev/null
git gc -q --prune=now 2>/dev/null

SETS=$(ls backup_*.tar.gz.gpg* 2>/dev/null | sed -E 's/(\.tar\.gz\.gpg).*/\1/' | sort -u | wc -l)
log "Отправлено (force). Наборов в репо: $SETS, .git: $(du -sh .git | cut -f1)"
status true "архив $SIZE_H, наборов в репо $SETS"
