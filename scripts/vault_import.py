#!/usr/bin/env python3
"""Импорт паролей из CSV браузера в хранилище бота.

Формат CSV — как экспортирует Chromium/Яндекс/Chrome:
    name,url,username,password[,note]

Запуск (только на сервере, файл не должен уходить в сеть):
    /root/telegram_bot/venv/bin/python /root/vault_import.py /path/passwords.csv

Мастер-пароль вводится скрыто. После импорта исходный файл
затирается (shred), чтобы не остался на диске.
"""
from __future__ import annotations

import csv
import getpass
import os
import subprocess
import sqlite3
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

DB_PATH = Path("/root/telegram_bot/Data/vault.db")
USER_ID = 507121583


PBKDF2_ITERS = 600000   # должно совпадать с vault_addon.py


def derive(password: str, salt: bytes) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32,
                      salt=salt, iterations=PBKDF2_ITERS).derive(password.encode())


def encrypt(key: bytes, text: str) -> tuple[bytes, bytes]:
    nonce = os.urandom(12)
    return nonce, AESGCM(key).encrypt(nonce, text.encode(), None)


def decrypt(key: bytes, nonce: bytes, blob: bytes) -> str:
    return AESGCM(key).decrypt(nonce, blob, None).decode()


def wipe(path: Path) -> None:
    try:
        subprocess.run(["shred", "-u", "-z", str(path)], check=True,
                       capture_output=True, timeout=60)
        print(f"Исходный файл затёрт: {path}")
    except Exception:
        try:
            path.unlink()
            print(f"Исходный файл удалён: {path}")
        except Exception as e:
            print(f"ВНИМАНИЕ: не удалось удалить {path}: {e}")
            print("Удали вручную — там пароли открытым текстом!")


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1

    csv_path = Path(sys.argv[1])
    if not csv_path.exists():
        print(f"Файл не найден: {csv_path}")
        return 1

    if not DB_PATH.exists():
        print("Хранилище не создано. Сначала /vault_init в боте.")
        return 1

    # 1. Читаем CSV
    rows = []
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        cols = {c.lower().strip(): c for c in (reader.fieldnames or [])}
        need = ("password",)
        if not all(n in cols for n in need):
            print(f"Не похоже на экспорт браузера. Колонки: {reader.fieldnames}")
            return 1
        for r in reader:
            title = (r.get(cols.get("name", ""), "") or
                     r.get(cols.get("url", ""), "") or "").strip()
            login = (r.get(cols.get("username", ""), "") or "").strip()
            pwd = (r.get(cols.get("password", ""), "") or "").strip()
            url = (r.get(cols.get("url", ""), "") or "").strip()
            note = (r.get(cols.get("note", ""), "") or "").strip()
            if not pwd:
                continue
            if not title:
                title = "без названия"
            parts = [p for p in (login, pwd) if p]
            if url and url != title:
                parts.append(url)
            if note:
                parts.append(note)
            rows.append((title[:120], " | ".join(parts)))

    if not rows:
        print("В файле нет записей с паролями.")
        return 1

    print(f"Найдено записей: {len(rows)}")

    # 2. Мастер-пароль
    conn = sqlite3.connect(str(DB_PATH))
    meta = conn.execute("SELECT salt, check_blob FROM meta WHERE user_id=?",
                        (USER_ID,)).fetchone()
    if not meta:
        print("Мастер-пароль не задан. Сначала /vault_init в боте.")
        conn.close()
        return 1

    salt, check = meta
    master = getpass.getpass("Мастер-пароль: ")
    key = derive(master, salt)
    try:
        decrypt(key, check[:12], check[12:])
    except Exception:
        print("Неверный мастер-пароль.")
        conn.close()
        return 1

    # 3. Существующие названия — чтобы не плодить дубли
    existing = {r[0] for r in conn.execute(
        "SELECT title FROM items WHERE user_id=?", (USER_ID,))}
    fresh = [(t, p) for t, p in rows if t not in existing]
    skipped = len(rows) - len(fresh)

    if not fresh:
        print(f"Все {len(rows)} записей уже есть в хранилище.")
        conn.close()
        wipe(csv_path)
        return 0

    print(f"К импорту: {len(fresh)}" + (f", пропущено дублей: {skipped}" if skipped else ""))
    ans = input("Импортировать? [y/N] ").strip().lower()
    if ans not in ("y", "yes", "д", "да"):
        print("Отменено. Файл не тронут.")
        conn.close()
        return 0

    # 4. Импорт одной транзакцией
    now = int(time.time())
    try:
        conn.execute("BEGIN")
        for title, payload in fresh:
            nonce, blob = encrypt(key, payload)
            conn.execute(
                "INSERT INTO items (user_id, title, nonce, blob, created) "
                "VALUES (?,?,?,?,?)", (USER_ID, title, nonce, blob, now))
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"Ошибка, ничего не импортировано: {e}")
        conn.close()
        return 1
    finally:
        conn.close()

    print(f"Импортировано: {len(fresh)}")
    wipe(csv_path)
    print("\nПроверь в боте: /vault")
    return 0


if __name__ == "__main__":
    sys.exit(main())
