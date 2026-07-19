#!/usr/bin/env bash
# Применяет патч к файлу. Патч читается со stdin:
#
#   bash /root/apply_patch.sh /path/to/file << 'EOF'
#   --- OLD ---
#   старый фрагмент
#   --- NEW ---
#   новый фрагмент
#   EOF
#
# Проверяет: якорь встречается ровно 1 раз, делает бэкап,
# после замены валидирует синтаксис (py/js/html/sh) и откатывает при ошибке.
set -uo pipefail

TARGET="${1:-}"
[ -z "$TARGET" ] && { echo "Usage: apply_patch.sh <file>  (патч со stdin)"; exit 1; }
[ -f "$TARGET" ] || { echo "Нет файла: $TARGET"; exit 1; }

PATCH=$(mktemp)
cat > "$PATCH"

python3 - "$TARGET" "$PATCH" << 'PYEOF'
import sys, shutil, datetime, subprocess, os

target, patch_file = sys.argv[1], sys.argv[2]
raw = open(patch_file, encoding="utf-8").read()

if "--- OLD ---" not in raw or "--- NEW ---" not in raw:
    print("ОШИБКА: нужны маркеры '--- OLD ---' и '--- NEW ---'"); sys.exit(1)

head, rest = raw.split("--- OLD ---", 1)
old, new = rest.split("--- NEW ---", 1)
old = old.strip("\n")
new = new.strip("\n")

if not old:
    print("ОШИБКА: пустой OLD"); sys.exit(1)

src = open(target, encoding="utf-8").read()

if new and new in src and old not in src:
    print("Уже применён (NEW найден, OLD нет)"); sys.exit(0)

cnt = src.count(old)
if cnt != 1:
    print(f"ОШИБКА: якорь найден {cnt} раз (нужен ровно 1). Файл не изменён.")
    sys.exit(1)

bak = target + ".bak." + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
shutil.copy2(target, bak)
open(target, "w", encoding="utf-8").write(src.replace(old, new, 1))
print(f"Применено. Бэкап: {bak}")

ext = os.path.splitext(target)[1].lower()
check = None
if ext == ".py":
    check = ["python3", "-c", f"import ast; ast.parse(open({target!r}, encoding='utf-8').read())"]
elif ext == ".sh":
    check = ["bash", "-n", target]
elif ext in (".html", ".js"):
    js = "/root/vps-infra/scripts/js_check.sh"
    if os.path.exists(js):
        check = ["bash", js, target]

if check:
    r = subprocess.run(check, capture_output=True, text=True)
    if r.returncode != 0:
        shutil.copy2(bak, target)
        print("ОШИБКА синтаксиса — ОТКАЧЕНО:")
        print((r.stderr or r.stdout)[-600:])
        sys.exit(1)
    print("Синтаксис OK")
PYEOF

rc=$?
rm -f "$PATCH"
exit $rc
