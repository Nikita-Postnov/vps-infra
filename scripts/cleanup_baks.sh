#!/usr/bin/env bash
# Удаляет *.bak* в /root старше KEEP_DAYS дней,
# оставляя не менее KEEP_MIN свежих копий на каждый исходный файл.
set -uo pipefail

KEEP_DAYS=14
KEEP_MIN=3
DRY="${1:-}"

TMP=$(mktemp)
find /root -maxdepth 3 -name '*.bak*' -type f 2>/dev/null | sort > "$TMP"

total=$(wc -l < "$TMP")
removed=0
freed=0

# Список уникальных «баз» (имя файла до .bak)
bases=$(sed 's/\.bak.*$//' "$TMP" | sort -u)

for base in $bases; do
    n=0
    for f in $(ls -t "$base".bak* 2>/dev/null); do
        n=$((n+1))
        [ "$n" -le "$KEEP_MIN" ] && continue
        [ -z "$(find "$f" -mtime +$KEEP_DAYS 2>/dev/null)" ] && continue
        sz=$(stat -c%s "$f" 2>/dev/null || echo 0)
        if [ "$DRY" = "--dry-run" ]; then
            echo "  [dry] $f ($((sz/1024))K)"
        else
            rm -f "$f" && freed=$((freed+sz))
        fi
        removed=$((removed+1))
    done
done

rm -f "$TMP"
echo "$(date '+%F %T') cleanup_baks: всего=$total удалено=$removed освобождено=$((freed/1024))K${DRY:+ (dry-run)}"
