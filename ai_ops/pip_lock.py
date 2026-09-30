#!/usr/bin/env python3
"""pip_lock.py — фиксация версий пакетов для каждого сервиса (requirements.lock).

venv берётся из ExecStart systemd-юнита, lock кладётся в WorkingDirectory сервиса
(это git-репо → ~/gitpush.sh закоммитит). Если после обновления pip/Debian что-то
сломалось — вернуть рабочие версии:
    <venv>/bin/python -m pip install -r requirements.lock

  \\python3 /root/ai_ops/pip_lock.py           записать/обновить lock-файлы (текущее = рабочее)
  \\python3 /root/ai_ops/pip_lock.py --check   что изменилось с момента фиксации (ничего не пишет)
"""
import json
import os
import re
import subprocess
import sys
import time

SERVICES = os.environ.get("PL_SERVICES", "united_bot vk_bot dashboard tg_userbot").split()
LOCK = "requirements.lock"
ENV = {**os.environ, "LD_PRELOAD": ""}


def svc_info(svc):
    """(python, workdir) из systemctl show; None если не python-сервис."""
    try:
        out = subprocess.run(["systemctl", "show", svc, "-p", "ExecStart", "-p", "WorkingDirectory"],
                             capture_output=True, text=True, timeout=10, env=ENV).stdout
    except Exception:
        return None
    m = re.search(r"argv\[\]=(\S+)(?:\s+(\S+))?", out)
    wd = (re.search(r"^WorkingDirectory=(.*)$", out, re.M) or [None, ""])[1].strip()
    if not m:
        return None
    exe, arg1 = m.group(1), m.group(2) or ""
    py = None
    if "python" in os.path.basename(exe):
        py = exe
    else:  # uvicorn/gunicorn из venv → python рядом
        cand = os.path.join(os.path.dirname(exe), "python3")
        if os.path.exists(cand):
            py = cand
    if not py or py.startswith("/usr/bin"):
        return None  # системный python — не наш venv
    if not wd:
        wd = os.path.dirname(arg1) if arg1.endswith(".py") and "/" in arg1 else os.path.dirname(os.path.dirname(os.path.dirname(py)))
    return py, wd


def freeze(py):
    r = subprocess.run([py, "-m", "pip", "freeze", "--all", "--disable-pip-version-check"],
                       capture_output=True, text=True, timeout=120, env=ENV)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-200:] or "pip freeze failed")
    return sorted(l.strip() for l in r.stdout.splitlines() if l.strip() and not l.startswith("#"))


def pyver(py):
    try:
        return subprocess.run([py, "-c", "import sys;print(sys.version.split()[0])"],
                              capture_output=True, text=True, timeout=20, env=ENV).stdout.strip()
    except Exception:
        return "?"


def targets():
    seen, res = set(), []
    for s in SERVICES:
        inf = svc_info(s)
        if inf and inf[0] not in seen:
            seen.add(inf[0])
            res.append((s,) + inf)
    return res


def parse_lock(path):
    pk = {}
    for l in open(path, encoding="utf-8"):
        l = l.strip()
        if not l or l.startswith("#"):
            continue
        name = re.split(r"[=<>@ ]", l, 1)[0].lower()
        pk[name] = l
    return pk


def diff(old, new_lines):
    new = {re.split(r"[=<>@ ]", l, 1)[0].lower(): l for l in new_lines}
    ch = []
    for n in sorted(set(old) | set(new)):
        if old.get(n) != new.get(n):
            ch.append(f"{old.get(n, '—')} → {new.get(n, 'удалён')}")
    return ch


def check():
    """{svc: [изменения]} по сервисам, где lock есть и отличается."""
    res = {}
    for svc, py, wd in targets():
        lp = os.path.join(wd, LOCK)
        if not os.path.exists(lp):
            res[svc] = ["lock-файла нет"]
            continue
        try:
            ch = diff(parse_lock(lp), freeze(py))
        except Exception as e:
            ch = [f"pip freeze не удался: {e}"]
        if ch:
            res[svc] = ch
    return res


def write():
    ts = time.strftime("%Y-%m-%d %H:%M")
    for svc, py, wd in targets():
        try:
            lines = freeze(py)
        except Exception as e:
            print(f"  ⚠ {svc}: {e}")
            continue
        lp = os.path.join(wd, LOCK)
        old = parse_lock(lp) if os.path.exists(lp) else None
        body = (f"# {svc}: рабочие версии пакетов на {ts} (python {pyver(py)})\n"
                f"# Откат к ним:  {py} -m pip install -r {lp}\n" + "\n".join(lines) + "\n")
        with open(lp + ".tmp", "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(lp + ".tmp", lp)
        note = "новый" if old is None else (f"изменений: {len(diff(old, lines))}" if diff(old, lines) else "без изменений")
        print(f"  ✓ {svc}: {len(lines)} пакетов → {lp} ({note})")


if __name__ == "__main__":
    if "--check" in sys.argv:
        r = check()
        print(json.dumps(r, ensure_ascii=False, indent=1) if r else "✓ версии пакетов совпадают с зафиксированными")
    else:
        write()
