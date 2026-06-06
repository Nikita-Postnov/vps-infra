#!/usr/bin/env python3
"""cleanup_backups.py — оставляет N последних timestamp-backup файлов для каждой исходной цели.

Labeled backups (.bak.cal, .bak.preplaces) НЕ удаляются по умолчанию —
только файлы с timestamp-суффиксом: .bak.YYYYMMDD_HHMMSS или .bak.<10-значный unix ts>.

Использование:
    /usr/bin/python3 /root/cleanup_backups.py                  # keep=5, реальное удаление
    /usr/bin/python3 /root/cleanup_backups.py --dry-run        # только показать
    /usr/bin/python3 /root/cleanup_backups.py --keep 10        # держать по 10 на файл
    /usr/bin/python3 /root/cleanup_backups.py --include-labeled  # удалять и labeled тоже
"""
import argparse
import re
from collections import defaultdict
from pathlib import Path

WATCHED_DIRS = [
    Path("/root/telegram_bot"),
    Path("/root/telegram_bot/Data"),
    Path("/root/vk_bot"),
    Path("/root/vk_bot/bot"),
    Path("/root/dashboard"),
    Path("/root"),  # cross_monitor.sh.bak.* и пр.
]

# stem.bak<sep>... где <sep>: . _ -
BAK_RE = re.compile(r"^(.+?)\.bak[\._\-]")

# Timestamp-суффикс: 20YYMMDD_HHMMSS или 10-значный unix ts
TIMESTAMP_RE = re.compile(r"\.bak[\._\-](?:\d{8}_\d{6}|\d{10})$")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--keep", type=int, default=5,
                    help="Сколько последних timestamp-бэкапов оставить. Default: 5")
    ap.add_argument("--dry-run", action="store_true",
                    help="Только показать, что бы удалили")
    ap.add_argument("--include-labeled", action="store_true",
                    help="Удалять также labeled бэкапы (default: они НЕ удаляются)")
    args = ap.parse_args()

    by_stem = defaultdict(list)
    total_scanned = 0
    seen_paths = set()

    for d in WATCHED_DIRS:
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if not f.is_file() or f in seen_paths:
                continue
            m = BAK_RE.match(f.name)
            if not m:
                continue
            stem_path = str(d / m.group(1))
            by_stem[stem_path].append(f)
            seen_paths.add(f)
            total_scanned += 1

    deleted = 0
    freed = 0
    preserved_labeled = 0

    for stem, files in sorted(by_stem.items()):
        if args.include_labeled:
            candidates = files
        else:
            candidates = [f for f in files if TIMESTAMP_RE.search(f.name)]
            preserved_labeled += len(files) - len(candidates)

        candidates.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        if len(candidates) <= args.keep:
            continue
        to_delete = candidates[args.keep:]
        for f in to_delete:
            size = f.stat().st_size
            if args.dry_run:
                print(f"[DRY] would delete: {f}  ({size} bytes)")
            else:
                try:
                    f.unlink()
                    print(f"DELETED: {f}  ({size} bytes)")
                except Exception as e:
                    print(f"FAILED to delete {f}: {e}")
                    continue
            deleted += 1
            freed += size

    suffix = " (dry-run)" if args.dry_run else ""
    print(f"\nSummary{suffix}:")
    print(f"  scanned: {total_scanned} backup files")
    print(f"  deleted: {deleted}")
    print(f"  freed:   {freed:,} bytes ({freed/1024:.1f} KB)")
    if not args.include_labeled:
        print(f"  labeled preserved: {preserved_labeled}")


if __name__ == "__main__":
    main()
