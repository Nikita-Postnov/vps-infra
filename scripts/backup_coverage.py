#!/usr/bin/env python3
"""Изолированная проверка содержимого резервного архива NPCore."""
import argparse
import json
import sqlite3
import tarfile
import tempfile
from pathlib import Path

REQUIRED = ('reminders.db', 'notes.json', 'todos.json', 'birthdays.json', 'users.json', 'map_places.json')
PREFIX = 'telegram_bot/Data/'

def inspect_archive(path):
    errors = []
    with tarfile.open(path, 'r:gz') as archive:
        members = {m.name.removeprefix('./'): m for m in archive.getmembers() if m.isfile()}
        for name in REQUIRED:
            member = members.get(PREFIX + name)
            if member is None:
                errors.append(f'Отсутствует: {PREFIX}{name}')
                continue
            if member.size == 0:
                errors.append(f'Пустой файл: {name}')
                continue
            source = archive.extractfile(member)
            if source is None:
                errors.append(f'Не читается: {name}')
                continue
            if name.endswith('.json'):
                try:
                    json.load(source)
                except (ValueError, UnicodeError) as exc:
                    errors.append(f'Некорректный JSON: {name}: {type(exc).__name__}')
            elif name.endswith('.db'):
                with tempfile.TemporaryDirectory() as folder:
                    dest = Path(folder) / name
                    with dest.open('wb') as out:
                        import shutil
                        shutil.copyfileobj(source, out)
                    try:
                        con = sqlite3.connect(f'file:{dest}?mode=ro', uri=True)
                        try:
                            integrity = con.execute('PRAGMA integrity_check').fetchone()[0]
                        finally:
                            con.close()
                        if integrity != 'ok':
                            errors.append(f'SQLite integrity_check: {name}: {integrity}')
                    except sqlite3.Error as exc:
                        errors.append(f'Ошибка SQLite: {name}: {type(exc).__name__}')
    return errors

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    try:
        errors = inspect_archive(args.archive)
    except (OSError, tarfile.TarError) as exc:
        errors = [f'Невозможно прочитать архив: {type(exc).__name__}']
    print('\n'.join(errors) if errors else 'BACKUP_COVERAGE_OK')
    raise SystemExit(bool(errors))
