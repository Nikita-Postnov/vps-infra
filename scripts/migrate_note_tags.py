#!/usr/bin/env python3
"""Миграция notes.json: привести теги к каноническому виду (первая заглавная),
схлопнуть регистровые дубли. Dry-run по умолчанию; --apply для записи с бэкапом."""
import json, sys, shutil, time
from pathlib import Path

NOTES = Path("/root/telegram_bot/Data/notes.json")

def normalize_tag(tag: str) -> str:
    t = tag.lstrip("#").strip()
    return (t[:1].upper() + t[1:]) if t else t

def dedupe(tags):
    seen, out = set(), []
    for t in tags or []:
        n = normalize_tag(t); k = n.casefold()
        if k and k not in seen:
            seen.add(k); out.append(n)
    return out

def main(apply: bool):
    notes = json.loads(NOTES.read_text(encoding="utf-8"))
    changes = []
    for n in notes:
        if not isinstance(n, dict): continue
        old = n.get("tags") or []
        new = dedupe(old)
        if old != new:
            changes.append((n.get("id"), old, new))
    # сводка коллизий по всей базе
    all_new = set()
    for n in notes:
        for t in dedupe(n.get("tags") or []): all_new.add(t)
    low = {}
    for t in all_new: low.setdefault(t.casefold(), []).append(t)
    residual = {k:v for k,v in low.items() if len(v) > 1}

    print(f"Заметок: {len(notes)} | изменится: {len(changes)}")
    for nid, o, nw in changes:
        print(f"  #{nid}: {o} → {nw}")
    print(f"Остаточные коллизии после миграции: {residual or 'нет'}")

    if not apply:
        print("\n[DRY-RUN] запись не выполнена. Для применения: --apply")
        return
    if residual:
        print("[ABORT] остались коллизии — не пишу"); sys.exit(1)
    bak = NOTES.with_name(NOTES.name + f".bak.{time.strftime('%Y%m%d_%H%M%S')}")
    shutil.copy2(NOTES, bak)
    for n in notes:
        if isinstance(n, dict):
            n["tags"] = dedupe(n.get("tags") or [])
    NOTES.write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] записано. бэкап: {bak.name}")

if __name__ == "__main__":
    main("--apply" in sys.argv)
