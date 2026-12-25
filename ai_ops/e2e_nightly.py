#!/usr/bin/env python3
"""e2e_nightly.py — ночной прогон Mini App в настоящем браузере (vk_e2e.py) + проверка версий пакетов.

• Все режимы (TG, VK Android/iPhone/браузер, публичный адрес) — как при ручном запуске.
• Упало → через 2 мин повтор (разовый сбой сети не будит). Упало дважды →
  сообщение в топик AI-Ops со списком проблем. Отдельные снимки остаются на сервере.
• Итог → /root/ai_ops/e2e_status.json → /api/health/watch → внешний сторож.
• Заодно: изменились ли версии пакетов с момента фиксации (pip_lock.py) — только сообщение, не тревога.
Всё только на чтение (vk_e2e.py перехватывает любые записи).  Вручную:  \\python3 /root/ai_ops/e2e_nightly.py
"""
import fcntl
import json
import os
import re
import signal
import tempfile
import secrets
import subprocess
import sys
import time

E = os.environ.get
PY = E("EN_PY", "/root/e2e/bin/python")
E2E = E("EN_E2E", "/root/ai_ops/vk_e2e.py")
OUT = E("EN_OUT", "/tmp/vk_e2e")
STATUS = E("EN_STATUS", "/root/ai_ops/e2e_status.json")
TG_TOKEN_P = E("EN_TG_TOKEN", "/root/telegram_bot/Data/bot_token.txt")
SOCKS = E("EN_SOCKS", "127.0.0.1:1081")
RETRY_SLEEP = int(E("EN_RETRY_SLEEP", "120"))
CHAT, TOPIC = -1003710661511, 14212
ENV = {**os.environ, "LD_PRELOAD": "", "E2E_OUT": OUT}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# Keep the child and its Playwright/Chromium descendants within one attempt.
ATTEMPT_TIMEOUT = 1200

def run_child(run_id, timeout=ATTEMPT_TIMEOUT):
    # A file rather than PIPE avoids a hang if a descendant inherits stdout.
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(
            [PY, E2E], stdout=output, stderr=subprocess.STDOUT,
            env={**ENV, "E2E_RUN_ID": run_id, "PYTHONUNBUFFERED": "1",
                 "E2E_SKIP_SHEET": "1"},
            start_new_session=True,
        )
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=10)
        output.seek(max(0, output.seek(0, os.SEEK_END)-65536))
        tail = output.read().decode("utf-8", errors="replace")
    return proc.returncode, timed_out, tail


def last_phase(tail):
    # Only fixed markers and bounded indexes; never log browser output or URLs.
    matches = re.findall(
        r"(?m)^NPCORE_E2E_PHASE=(network|browser-launch|mode-[0-9]{1,2}-(?:start|tab-[0-9]{1,3}|shim|finish)|parity|sheet|report)$",
        tail,
    )
    return matches[-1] if matches else "unknown"


def run_once():
    if not os.path.exists(PY):
        return 2, {"fails": [f"нет браузерного окружения {PY} (playwright)"]}, ""
    run_id = secrets.token_hex(16)
    try:
        rc, timed_out, output = run_child(run_id)
    except OSError as exc:
        # Keep the nightly report and retry path alive if process creation fails.
        # Do not include command arguments or arbitrary process output.
        return 2, {"fails": [f"не удалось запустить E2E (код ОС {exc.errno or 'неизвестен'})"]}, ""
    phase = last_phase(output)
    if timed_out:
        log("E2E timeout; phase=" + phase)
        return 3, {"fails": ["E2E не уложился в 20 минут; этап: " + phase]}, ""
    tail = output[-1500:]
    try:
        rep = json.load(open(os.path.join(OUT, "report.json"), encoding="utf-8"))
        if rep.get("run_id") != run_id:
            raise ValueError('report belongs to another attempt')
    except Exception:
        rep = {"fails": [f"отчёт не создан (код {rc}); этап: {phase}"]}
        rc = rc or 4
    return rc, rep, tail


def tg(method, fields, files=None):
    try:
        tok = open(TG_TOKEN_P, encoding="utf-8").read().strip()
    except Exception:
        return
    cfg = f'url = "https://api.telegram.org/bot{tok}/{method}"\n'
    for k, v in fields.items():
        v = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        cfg += f'form-string = "{k}={v}"\n'
    for k, p in (files or {}).items():
        cfg += f'form = "{k}=@{p}"\n'
    cmd = ["curl", "-s", "-m", "60", "-K", "-"]
    if SOCKS:
        cmd[1:1] = ["--socks5-hostname", SOCKS]
    try:
        subprocess.run(cmd, input=cfg, capture_output=True, text=True, timeout=90, env=ENV)
    except Exception:
        pass


def pkg_drift():
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import pip_lock
        return pip_lock.check()
    except Exception as e:
        return {"pip_lock": [f"проверка не удалась: {type(e).__name__}"]}


def main():
    t0 = time.time()
    try:
        prev = json.load(open(STATUS, encoding="utf-8"))
    except Exception:
        prev = {}
    rc, rep, tail = run_once()
    attempts = 1
    first_fails = []  # FIRST-FAILS v1: почему упала 1-я попытка (даже если повтор прошёл)
    if rc != 0:
        first_fails = [str(f) for f in rep.get("fails", [])][:10]
        log(f"E2E упал (код {rc}), повтор через {RETRY_SLEEP} с")
        time.sleep(RETRY_SLEEP)
        rc, rep, tail = run_once()
        attempts = 2
    ok = rc == 0
    fails = [] if ok else [str(f) for f in rep.get("fails", [])][:15]
    modes = rep.get("modes", {})
    speed = {k: v.get("t_idle") for k, v in modes.items() if isinstance(v, dict) and v.get("t_idle")}
    drift = pkg_drift()
    drift = {k: v for k, v in drift.items() if v and v != ["lock-файла нет"]} or {}
    detail = ("всё зелёное" + ((" (со 2-й попытки; 1-я: " + "; ".join(first_fails[:2])[:150] + ")") if attempts == 2 else "")) if ok else "; ".join(fails[:5])
    res = {"ts": int(time.time()), "ok": ok, "attempts": attempts, "fails": fails,
           "detail": detail[:300], "speed_s": speed, "pkg_drift": drift,
           "duration_s": int(time.time() - t0), "first_fails": first_fails}
    res['invocation_id'] = os.environ.get('INVOCATION_ID', '')
    write_json_atomic(STATUS, res)
    log(("✅ " if ok else "❌ ") + detail)
    if not ok:
        text = "🚨 Ночная проверка Mini App не прошла (2 попытки):\n• " + "\n• ".join(fails[:8])
        # Nightly checks intentionally omit the optional contact sheet.
        # Never attach a potentially stale or concurrent manual screenshot.
        tg("sendMessage", {"chat_id": CHAT, "message_thread_id": TOPIC, "text": text[:4000]})
    if drift and drift != prev.get("pkg_drift"):  # сообщаем только о НОВОМ наборе изменений
        lines = [f"{svc}: " + ", ".join(ch[:4]) + (" …" if len(ch) > 4 else "") for svc, ch in drift.items()]
        tg("sendMessage", {"chat_id": CHAT, "message_thread_id": TOPIC,
                           "text": "ℹ️ Версии пакетов изменились с момента фиксации:\n• " + "\n• ".join(lines)
                                   + "\n\nЕсли всё работает — зафиксируй: \\python3 /root/ai_ops/pip_lock.py"})
    return 0 if ok else 1


def write_json_atomic(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp = tempfile.mkstemp(prefix=".e2e-status.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_service_failure():
    result = os.environ.get("SERVICE_RESULT", "")
    invocation = os.environ.get("INVOCATION_ID", "")
    if result not in {"timeout", "exit-code", "signal", "core-dump",
                      "watchdog", "resources", "oom-kill"} or not invocation:
        return 0
    marker = read_json(STATUS + ".run")
    # Only the matching service invocation may publish its fallback.
    if marker.get("invocation_id") != invocation:
        return 0
    current = read_json(STATUS)
    if current.get("invocation_id") == invocation:
        return 0  # the real report already exists, including real failed reports
    try:
        if os.stat(STATUS).st_mtime_ns > marker["started_ns"]:
            return 0  # a newer manual report must not be overwritten
    except FileNotFoundError:
        pass
    detail = "Ночная проверка прервана systemd: " + result
    write_json_atomic(STATUS, {
        "ts": int(time.time()), "ok": False, "attempts": None,
        "fails": [detail], "detail": detail, "invocation_id": invocation,
    })
    log(detail)
    return 0


def entrypoint():
    # Protect complete nightly runs (including delay between attempts), not only
    # the inner browser process. Manual runs keep the same lock.
    with open(STATUS + ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("E2E nightly already running")
            return 0 if "--record-service-failure" in sys.argv[1:] else 2
        if "--record-service-failure" in sys.argv[1:]:
            return record_service_failure()
        invocation = os.environ.get("INVOCATION_ID", "")
        if invocation:
            write_json_atomic(STATUS + ".run", {
                "invocation_id": invocation, "started_ns": time.time_ns(),
            })
        return main()


if __name__ == "__main__":
    sys.exit(entrypoint())
