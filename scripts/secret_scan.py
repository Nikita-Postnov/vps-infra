#!/usr/bin/env python3
"""
secret_scan.py — блокирует коммит при обнаружении секретов в staged-диффе.
Запуск в корне репо (после `git add`, до `git commit`):
    python3 secret_scan.py   → exit 0 чисто / exit 1 если найдено.

Сканирует только ДОБАВЛЯЕМЫЕ строки (git diff --cached), не всю историю.
Само значение секрета в вывод НЕ печатается (маскируется) — иначе анти-утечка
сама бы утекла в лог гейта.
"""
from __future__ import annotations
import re
import subprocess
import sys

PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r'api_hash\s*[=:]\s*["\']?[0-9a-fA-F]{32}'), "telegram api_hash"),
    (re.compile(r'\bsocks[45]\s+\d{1,3}(?:\.\d{1,3}){3}\s+\d+\s+\S+\s+\S+'), "socks proxy с логином/паролем"),
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'), "private key"),
    (re.compile(r'\b(?:password|passwd|secret|token|api_key)\s*[=:]\s*["\'][^"\']{8,}["\']', re.I), "inline secret"),
    (re.compile(r'\bbot\d{6,}:[A-Za-z0-9_-]{30,}'), "telegram bot token"),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), "AWS access key"),
]

# Подстроки-исключения: если строка содержит любую — не триггерим (легитимный код).
ALLOW: tuple[str, ...] = (
    "placeholder", "example", "your_", "<pass>", "<user>", "<port>", "redacted",
    "xxx", "os.environ", "getenv", "cat ", "dummy", "fake", "test",
    ".txt", "\\$", "= key", "=key", "api_key=key", "read_text", "open(",
)


def staged_added_lines():
    """(path, added_line) по каждой '+'-строке staged-диффа."""
    out = subprocess.run(
        ["git", "diff", "--cached", "--unified=0", "--no-color"],
        capture_output=True, text=True,
    ).stdout
    cur = None
    skip = False
    for line in out.splitlines():
        if line.startswith("+++ b/"):
            cur = line[6:]
            # test_*.py — фикстуры содержат фейковые креды (моки), не сканируем
            skip = cur.split("/")[-1].startswith("test_")
        elif line.startswith("+") and not line.startswith("+++") and not skip:
            yield cur, line[1:]


def _mask(s: str) -> str:
    s = s.strip()
    head = s[:10]
    return f"{head}…[{len(s)} chars]"


def scan_lines(lines) -> list[tuple[str, str, str]]:
    """lines: iterable of (path, text). Возвращает список находок (path, тип, маска)."""
    hits = []
    for path, text in lines:
        low = text.lower()
        if any(a in low for a in ALLOW):
            continue
        for rx, name in PATTERNS:
            if rx.search(text):
                hits.append((path, name, _mask(text)))
                break
    return hits


def main() -> int:
    hits = scan_lines(staged_added_lines())
    if hits:
        print("🚫 SECRET SCAN: возможные секреты в staged-изменениях:")
        for path, name, masked in hits:
            print(f"   {path}: [{name}] {masked}")
        print("Пуш заблокирован. Убери секрет из коммита "
              "или добавь исключение в ALLOW при ложном срабатывании.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
