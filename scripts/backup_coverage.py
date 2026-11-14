#!/usr/bin/env python3
"""Проверка полноты резервной копии NPCore без восстановления поверх рабочих данных."""

import argparse
import glob
import json
import tarfile
from pathlib import Path

# Постнов Никита
# Файлы данных, необходимые для основных функций NPCore.
REQUIRED = (
    "reminders.db",
    "notes.json",
    "todos.json",
    "birthdays.json",
    "users.json",
    "map_places.json",
)

def inspect_archive(path):
    # Постнов Никита
    # Читаем список файлов архива без извлечения данных на сервер.
    with tarfile.open(path, "r:gz") as archive:
        members = {
            Path(member.name).name
            for member in archive.getmembers()
            if member.isfile()
            and "/Data/" in "/" + member.name
        }

    missing = [name for name in REQUIRED if name not in members]
    return missing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive")
    args = parser.parse_args()

    paths = (
        [args.archive] if args.archive else
        glob.glob("/root/telegram_bot_backup_*.tar.gz")
    )
    if not paths:
        print("ERROR: резервные архивы не найдены")
        return 1

    archive = Path(max(paths, key=lambda item: Path(item).stat().st_mtime))
    if not archive.is_file():
        print("ERROR: архив не найден")
        return 1

    try:
        missing = inspect_archive(archive)
    except (OSError, tarfile.TarError) as error:
        print("ERROR:", type(error).__name__)
        return 1

    print("Архив:", archive.name)
    print("Обязательных файлов:", len(REQUIRED))
    print("Найдено:", len(REQUIRED) - len(missing))

    if missing:
        print("Отсутствуют:")
        for name in missing:
            print(" -", name)
        print("BACKUP_COVERAGE_FAILED")
        return 1

    print("BACKUP_COVERAGE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
