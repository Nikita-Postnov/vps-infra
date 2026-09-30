#!/usr/bin/env python3
"""rem_canary.py — сквозная проверка доставки напоминаний (раз в сутки, таймер).

Создаёт одноразовое напоминание владельцу в служебный топик AI-Ops и будит поллер.
Ждёт, пока НАСТОЯЩИЙ поллер united_bot отправит его в TG (rem_msgs) и в VK
(rem_vk_msgs). Затем сразу гасит напоминание (иначе пойдёт эскалация
«Повторно N»), удаляет оба сообщения и записывает результат в canary.json.
Этот файл читает /api/health/watch, а внешний сторож (GitHub) поднимает тревогу,
если проверка упала или давно не запускалась.

Запуск вручную:  \\python3 /root/ai_ops/rem_canary.py
"""
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request

E = os.environ.get
DB = E("CANARY_DB", "/root/telegram_bot/Data/reminders.db")
OUT = E("CANARY_OUT", "/root/ai_ops/canary.json")
CONFIG_PY = E("CANARY_CONFIG", "/root/telegram_bot/config.py")
TG_TOKEN_P = E("CANARY_TG_TOKEN", "/root/telegram_bot/Data/bot_token.txt")
VK_TOKEN_P = E("CANARY_VK_TOKEN", "/root/vk_bot/Data/vk_token.txt")
VK_PEER_P = E("CANARY_VK_PEER", "/root/telegram_bot/Data/vk_notify_peer_id.txt")
WAKE = E("CANARY_WAKE", "http://127.0.0.1:9102/wake")
TG_API = E("CANARY_TG_API", "https://api.telegram.org")
VK_API = E("CANARY_VK_API", "https://api.vk.com/method")
SOCKS = E("CANARY_SOCKS", "127.0.0.1:1081")  # Telegram из РФ — только через AdGuard
CHAT, TOPIC, OWNER = -1003710661511, 14212, 507121583
TIMEOUT = int(E("CANARY_TIMEOUT", "150"))
VK_AFTER_TG = int(E("CANARY_VK_AFTER_TG", "25"))  # VK шлётся в том же проходе поллера сразу за TG
TEXT = "🧪 Проверка доставки напоминаний — автоматическая, сообщение удалится само"

direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def enabled_value():
    try:
        m = re.search(r"^ENABLED_ACTIVE\s*=\s*(\d+)", open(CONFIG_PY, encoding="utf-8").read(), re.M)
        return int(m.group(1)) if m else 1
    except Exception:
        return 1


def tg_call(method, params):
    """Bot API через SOCKS (curl), токен не светится в argv."""
    tok = open(TG_TOKEN_P, encoding="utf-8").read().strip()
    cfg = f'url = "{TG_API}/bot{tok}/{method}"\n' + "".join(
        f'data-urlencode = "{k}={v}"\n' for k, v in params.items())
    cmd = ["curl", "-s", "-m", "20", "-K", "-"]
    if SOCKS:
        cmd[1:1] = ["--socks5-hostname", SOCKS]
    try:
        r = subprocess.run(cmd, input=cfg, capture_output=True, text=True, timeout=30,
                           env={**os.environ, "LD_PRELOAD": ""})
        return json.loads(r.stdout or "{}")
    except Exception as e:
        return {"ok": False, "description": repr(e)}


def vk_call(method, params):
    try:
        tok = open(VK_TOKEN_P, encoding="utf-8").read().strip()
        data = urllib.parse.urlencode({**params, "access_token": tok, "v": "5.199"}).encode()
        with direct.open(f"{VK_API}/{method}", data=data, timeout=20) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"error": repr(e)}


def main():
    lock = open("/tmp/rem_canary.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("уже запущено — выхожу")
        return 0
    try:
        peer = int(open(VK_PEER_P, encoding="utf-8").read().strip())
    except Exception:
        peer = None
    t0 = time.time()
    now = int(t0)
    db = sqlite3.connect(DB, timeout=15)
    db.execute("PRAGMA busy_timeout=15000")
    cur = db.execute(
        "INSERT INTO reminders (chat_id, user_id, thread_id, text, kind, interval_seconds, "
        "weekday_time_hhmm, next_run_utc_ts, enabled, created_at_utc_ts, source, vk_peer_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (CHAT, OWNER, TOPIC, TEXT, "once", None, None, now, enabled_value(), now, "tg", peer))
    rid = cur.lastrowid
    db.commit()
    log(f"создано напоминание #{rid}, VK peer={peer}")
    tg_rows, vk_rows, tg_s, vk_s = [], [], None, None
    try:
        try:
            direct.open(urllib.request.Request(WAKE, data=b"", method="POST"), timeout=5).read()
        except Exception as e:
            log("wake не ответил (поллер проснётся сам):", repr(e)[:80])
        while time.time() - t0 < TIMEOUT:
            if not tg_rows:
                tg_rows = db.execute("SELECT chat_id, msg_id FROM rem_msgs WHERE rem_id=?", (rid,)).fetchall()
                if tg_rows:
                    tg_s = round(time.time() - t0, 1)
            if not vk_rows and peer:
                vk_rows = db.execute("SELECT peer_id, msg_id FROM rem_vk_msgs WHERE rem_id=?", (rid,)).fetchall()
                if vk_rows:
                    vk_s = round(time.time() - t0, 1)
            if tg_rows and (vk_rows or not peer):
                break
            if tg_rows and time.time() - t0 - tg_s > VK_AFTER_TG:
                break  # VK так и не ушёл — не ждём эскалацию («Повторно N»)
            # TG ушёл, VK отправляется следом в том же проходе — ещё чуть-чуть ждём
            time.sleep(0.5)
    finally:
        # гасим СРАЗУ: одноразовое после отправки остаётся активным ради эскалации
        db.execute("UPDATE reminders SET enabled=0 WHERE id=?", (rid,))
        db.commit()
        db.execute("DELETE FROM reminders WHERE id=?", (rid,))
        db.commit()
        log("напоминание погашено и удалено")

    # уборка сообщений: перечитываем ВСЁ по этому напоминанию (вдруг успел повтор)
    all_tg = db.execute("SELECT chat_id, msg_id FROM rem_msgs WHERE rem_id=?", (rid,)).fetchall()
    all_vk = db.execute("SELECT peer_id, msg_id FROM rem_vk_msgs WHERE rem_id=?", (rid,)).fetchall()
    for chat_id, mid in all_tg:
        r = tg_call("deleteMessage", {"chat_id": chat_id, "message_id": mid})
        log("TG удалено" if r.get("ok") else f"TG удалить не вышло: {r.get('description', '')[:80]}")
    for pid, mid in all_vk:
        r = vk_call("messages.delete", {"peer_id": pid, "message_ids": mid, "delete_for_all": 1})
        log("VK удалено" if "response" in r else f"VK удалить не вышло: {str(r)[:100]}")
    db.execute("DELETE FROM rem_msgs WHERE rem_id=?", (rid,))
    db.execute("DELETE FROM rem_vk_msgs WHERE rem_id=?", (rid,))
    db.commit()
    db.close()

    problems = []
    if not tg_rows:
        problems.append(f"TG не доставлено за {TIMEOUT} с")
    if peer and not vk_rows:
        problems.append("VK не доставлено" + (f" (TG ушёл, VK нет {VK_AFTER_TG} с)" if tg_rows else f" за {TIMEOUT} с"))
    if not peer:
        problems.append("не найден VK peer владельца — VK не проверен")
    ok = not problems
    res = {"ts": int(time.time()), "ok": ok, "rid": rid, "tg_s": tg_s, "vk_s": vk_s,
           "detail": "; ".join(problems) or f"TG {tg_s} с, VK {vk_s} с"}
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    os.replace(tmp, OUT)
    log(("✅ " if ok else "❌ ") + res["detail"])
    if not ok:
        tg_call("sendMessage", {"chat_id": CHAT, "message_thread_id": TOPIC,
                                "text": "🚨 Проверка доставки напоминаний не прошла: " + res["detail"]})
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
