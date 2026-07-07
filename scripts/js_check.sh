#!/bin/bash
# JS-гейт для Mini App: извлекает inline <script> (без src), прогоняет node --check.
# Аналог ast.parse для JS — ловит синтаксис до рестарта/пуша. Usage: js_check.sh [file.html]
set -euo pipefail
HTML="${1:-/root/dashboard/miniapp.html}"
if [ ! -f "$HTML" ]; then
  echo "JS-CHECK: файл не найден: $HTML" >&2
  exit 2
fi
TMP=$(mktemp /tmp/jscheck_XXXXXX.js)
trap 'rm -f "$TMP"' EXIT
python3 - "$HTML" "$TMP" << 'PY'
import re, sys
s = open(sys.argv[1], encoding="utf-8").read()
blocks = re.findall(r'<script(?![^>]*\bsrc\b)[^>]*>(.*?)</script>', s, re.DOTALL)
open(sys.argv[2], "w", encoding="utf-8").write("\n;\n".join(blocks))
print(f"extracted {len(blocks)} inline script block(s)", file=sys.stderr)
PY
if node --check "$TMP"; then
  echo "JS-CHECK OK"
else
  echo "JS-CHECK FAILED — синтаксис-ошибка в inline JS" >&2
  exit 1
fi
