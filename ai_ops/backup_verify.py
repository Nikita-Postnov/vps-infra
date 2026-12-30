#!/usr/bin/env python3
"""backup_verify.py — ежедневная проверка, что из бэкапов РЕАЛЬНО можно восстановиться.

Ничего не восстанавливает и боевые данные не трогает: всё читается во временную папку.
  • ежедневный (Data/backups/ДАТА): свежесть, integrity reminders.db и vault.db,
    число напоминаний против боевой БД, все JSON парсятся и ни один не потерян;
  • недельный полный (telegram_bot_backup_*, vk_bot_backup_*): архив читается целиком
    (ловит битый gzip), БД целы и не пустые, ключевые JSON на месте;
  • ежечасные снимки: свежий и целый;
  • офсайт (offsite.json от offsite_backup.sh): последний прогон успешен и не старше 8 дней.
Итог → /root/ai_ops/backup_status.json (его читает /api/health/watch → внешний сторож)
и при провале — сообщение в топик AI-Ops.

Запуск вручную:  \\python3 /root/ai_ops/backup_verify.py
"""
import contextlib
import glob
import gzip
import json
import math
import os
import re
import sqlite3
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

E = os.environ.get
DATA = E("BV_DATA", "/root/telegram_bot/Data")
ROOT = E("BV_ROOT", "/root")
STATUS = E("BV_STATUS", "/root/ai_ops/backup_status.json")
OFFSITE = E("BV_OFFSITE", "/root/ai_ops/offsite.json")
TG_TOKEN_P = E("BV_TG_TOKEN", "/root/telegram_bot/Data/bot_token.txt")
SOCKS = E("BV_SOCKS", "127.0.0.1:1086")
CHAT, TOPIC = -1003710661511, 14212
NOW = time.time()
MIN_RATIO = 0.5  # бэкап должен содержать ≥50% напоминаний боевой БД

fails, notes = [], []


def ok(msg):
    notes.append(msg)
    print("  ✅ " + msg)


def bad(msg):
    fails.append(msg)
    print("  ❌ " + msg)


def db_check(path, table="reminders"):
    """(integrity, count|None)"""
    try:
        with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)) as c:
            integ = c.execute("PRAGMA integrity_check").fetchone()[0]
            if integ != "ok":
                return integ, None
            if table:
                try:
                    return integ, c.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                except sqlite3.Error:
                    return f"нет таблицы или не читается {table}", None
            return integ, None
    except Exception as e:
        return f"не открывается: {type(e).__name__}", None


def live_count():
    return db_check(os.path.join(DATA, "reminders.db"))[1] or 0


def age_h(path):
    return (NOW - os.path.getmtime(path)) / 3600


def check_daily(live):
    print("Ежедневный бэкап")
    dirs = sorted(d for d in glob.glob(os.path.join(DATA, "backups", "*"))
                  if re.search(r"/\d{4}-\d{2}-\d{2}$", d) and os.path.isdir(d))
    if not dirs:
        return bad("ежедневных бэкапов нет")
    d = dirs[-1]
    a = age_h(os.path.join(d, "reminders.db")) if os.path.exists(os.path.join(d, "reminders.db")) else 999
    if a > 26:
        bad(f"ежедневный бэкап старый: {os.path.basename(d)} ({a:.0f} ч)")
    integ, cnt = db_check(os.path.join(d, "reminders.db"))
    if integ != "ok":
        return bad(f"ежедневный reminders.db: {integ}")
    if live > 20 and (cnt or 0) < live * MIN_RATIO:
        bad(f"ежедневный reminders.db подозрительно мал: {cnt} против {live} в боевой")
    else:
        ok(f"{os.path.basename(d)}: reminders.db цела, {cnt} записей (боевая {live}), {a:.0f} ч назад")
    live_json = {os.path.basename(p) for p in glob.glob(os.path.join(DATA, "*.json"))}
    bak_json = {os.path.basename(p) for p in glob.glob(os.path.join(d, "*.json"))}
    broken = []
    for f in sorted(bak_json):
        try:
            json.load(open(os.path.join(d, f), encoding="utf-8"))
        except Exception:
            broken.append(f)
    missing = sorted(live_json - bak_json)
    if broken:
        bad("битые JSON в бэкапе: " + ", ".join(broken[:5]))
    if missing:
        bad(f"в ежедневном бэкапе нет {len(missing)} JSON: " + ", ".join(missing[:6]))
    if not broken and not missing:
        ok(f"все {len(bak_json)} JSON на месте и читаются")
    if os.path.exists(os.path.join(DATA, "vault.db")):
        vi, _ = db_check(os.path.join(d, "vault.db"), table=None) if os.path.exists(os.path.join(d, "vault.db")) else ("нет файла", None)
        (ok if vi == "ok" else bad)(f"vault.db (пароли, шифротекст): {vi}")


def check_archive(prefix, live, need_json):
    arcs = sorted(glob.glob(os.path.join(ROOT, f"{prefix}_*.tar.gz")), key=os.path.getmtime)
    if not arcs:
        return bad(f"{prefix}: архивов нет")
    arc = arcs[-1]
    a = age_h(arc) / 24
    if a > 8:
        bad(f"{prefix}: последний архив старый ({a:.0f} дн)")
    want = {"reminders.db"} | set(need_json)
    found = {}
    with tempfile.TemporaryDirectory() as td:
        try:
            with gzip.open(arc, "rb") as compressed:
                with tarfile.open(fileobj=compressed, mode="r|") as t:
                    n = 0
                    for m in t:
                        n += 1
                        base = os.path.basename(m.name)
                        if m.isfile() and base in want and "backups" not in m.name.split("/") and base not in found:
                            path = os.path.join(td, base)
                            with t.extractfile(m) as src, open(path, "wb") as dst:
                                shutil.copyfileobj(src, dst)
                            found[base] = path
                # tar ends before gzip; continue to physical EOF to verify CRC and length.
                while compressed.read(1024 * 1024):
                    pass
        except Exception as e:
            return bad(f"{prefix}: архив не читается ({type(e).__name__}: {str(e)[:80]})")
        if "reminders.db" not in found:
            return bad(f"{prefix}: в архиве нет reminders.db")
        integ, cnt = db_check(found["reminders.db"])
        if integ != "ok":
            return bad(f"{prefix}: reminders.db {integ}")
        if live and live > 20 and (cnt or 0) < live * MIN_RATIO:
            bad(f"{prefix}: reminders.db мал ({cnt} против {live})")
        miss = [j for j in need_json if j not in found]
        brk = []
        for j in need_json:
            if j in found:
                try:
                    json.load(open(found[j], encoding="utf-8"))
                except Exception:
                    brk.append(j)
        if miss or brk:
            bad(f"{prefix}: " + "; ".join(filter(None, [("нет " + ", ".join(miss)) if miss else "",
                                                        ("битые " + ", ".join(brk)) if brk else ""])))
        else:
            ok(f"{os.path.basename(arc)}: читается целиком ({n} файлов), БД цела ({cnt} записей), {a:.0f} дн")


def check_hourly():
    print("Ежечасные снимки")
    snaps = glob.glob(os.path.join(DATA, "backups", "hourly", "reminders_*.db"))
    if not snaps:
        return bad("ежечасных снимков нет")
    s = max(snaps, key=os.path.getmtime)
    a = age_h(s)
    integ, cnt = db_check(s)
    if a > 2:
        bad(f"последний ежечасный снимок {a:.1f} ч назад")
    elif integ != "ok":
        bad(f"ежечасный снимок битый: {integ}")
    else:
        ok(f"{os.path.basename(s)}: цел, {cnt} записей, {a * 60:.0f} мин назад ({len(snaps)} снимков)")


def check_offsite():
    print("Офсайт (GitHub, GPG)")
    try:
        with open(OFFSITE, encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        return bad("офсайт ещё ни разу не отчитался (offsite_backup.sh v2 не запускался)")
    except Exception as e:
        return bad(f"offsite.json не читается: {type(e).__name__}")
    if not isinstance(st, dict) or type(st.get("ok")) is not bool:
        return bad("offsite.json: некорректный статус")
    ts = st.get("ts")
    if type(ts) not in (int, float) or not 0 < ts <= NOW + 300 or not math.isfinite(ts):
        return bad("offsite.json: некорректная дата")
    a = max(0, NOW - ts) / 86400
    if not st["ok"]:
        bad("офсайт: " + str(st.get("detail", ""))[:150])
    elif a > 8:
        bad(f"офсайт не обновлялся {a:.0f} дн")
    else:
        ok(f"офсайт: {st.get('detail', '')}, {a:.1f} дн назад")


def tg_alert(text):
    try:
        tok = open(TG_TOKEN_P, encoding="utf-8").read().strip()
    except Exception:
        return
    cfg = (f'url = "https://api.telegram.org/bot{tok}/sendMessage"\n'
           f'data-urlencode = "chat_id={CHAT}"\ndata-urlencode = "message_thread_id={TOPIC}"\n'
           f'data-urlencode = "text={text}"\n')
    cmd = ["curl", "-s", "-m", "20", "-K", "-"]
    if SOCKS:
        cmd[1:1] = ["--socks5-hostname", SOCKS]
    try:
        subprocess.run(cmd, input=cfg, capture_output=True, text=True, timeout=30,
                       env={**os.environ, "LD_PRELOAD": ""})
    except Exception:
        pass


def main():
    live = live_count()
    check_daily(live)
    print("Недельный полный")
    check_archive("telegram_bot_backup", live, ["notes.json", "todos.json", "birthdays.json", "users.json"])
    check_archive("vk_bot_backup", 0, [])
    check_hourly()
    check_offsite()
    okk = not fails
    res = {"ts": int(time.time()), "ok": okk, "fails": fails,
           "detail": "; ".join(fails) if fails else f"всё восстанавливается ({len(notes)} проверок)"}
    os.makedirs(os.path.dirname(STATUS), exist_ok=True)
    with open(STATUS + ".tmp", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    os.replace(STATUS + ".tmp", STATUS)
    print(("\nИТОГ: ✅ " if okk else "\nИТОГ: ❌ ") + res["detail"])
    if not okk:
        tg_alert("🚨 Проверка бэкапов не прошла:\n• " + "\n• ".join(fails[:8]))
    return 0 if okk else 1


if __name__ == "__main__":
    sys.exit(main())
