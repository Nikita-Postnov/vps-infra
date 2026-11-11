#!/usr/bin/env python3
"""NPCore cross-component regression: isolated tests + read-only production probes.

No deployments, restarts, data migrations, scheduled jobs or real Telegram messages.
Full logs are kept private under /root/npcore-regression-reports.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

os.umask(0o077)
STAMP = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
BASE = Path("/root/npcore-regression-reports") / STAMP
BASE.mkdir(parents=True, exist_ok=False, mode=0o700)
SOURCES = {
    "dashboard": Path("/root/dashboard"),
    "telegram-bot": Path("/root/telegram_bot"),
    "vk-bot": Path("/root/vk_bot"),
    "np-runner": Path("/root/np-runner"),
    "bot-watchdog": Path("/root/bot-watchdog"),
    "vps-infra": Path("/root/vps-infra"),
}
STATS = []
INFO = {}
WORK = tempfile.TemporaryDirectory(prefix="npcore-regression-")
ROOT = Path(WORK.name)
ENV = {
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "PYTHONPATH": "",
    "PYTHONNOUSERSITE": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "CI": "1",
    "HOME": str(ROOT / "home"),
    "TMPDIR": str(ROOT),
    "NODE_ENV": "test",
}
Path(ENV["HOME"]).mkdir(parents=True, exist_ok=True)
PY = next((s for s in ("/usr/local/bin/python3", "/usr/bin/python3")
           if Path(s).is_file()), sys.executable)
NODE = shutil.which("node")
START = time.monotonic()


def result(section, name, status, detail="", seconds=0.0):
    entry = {"section": section, "name": name, "status": status,
             "detail": detail, "seconds": round(seconds, 1)}
    STATS.append(entry)
    sign = {"PASS": "OK", "FAIL": "FAIL", "WARN": "WARN",
            "SKIP": "SKIP"}.get(status, status)
    print(f"[{sign}] {section}: {name}" +
          (f" — {detail}" if detail else ""), flush=True)


def run(section, name, cmd, cwd=None, seconds=600, env=None):
    started = time.monotonic()
    logname = re.sub(r"[^a-zA-Z0-9_-]", "_", section + "-" + name)
    logfile = BASE / (logname + ".log")
    process = None
    try:
        with logfile.open("wb") as output:
            process = subprocess.Popen(
                cmd, cwd=cwd, env=env or ENV, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
            )
            try:
                exitcode = process.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
                result(section, name, "FAIL", f"превышен лимит {seconds} с",
                       time.monotonic() - started)
                return "FAIL"
        status = "PASS" if exitcode == 0 else "FAIL"
        raw = logfile.read_text(encoding="utf-8", errors="replace")
        counts = [line.strip() for line in raw.splitlines()
                  if re.search(r"\b\d+ passed\b|\b\d+ failed\b|^# (?:pass|fail|tests)\s+\d+|^Ran \d+ tests", line)]
        detail = f"код {exitcode}"
        if counts:
            detail += "; " + ", ".join(counts[-3:])[:220]
        result(section, name, status, detail, time.monotonic()-started)
        return status
    except Exception as exc:
        result(section, name, "FAIL", f"не удалось запустить ({type(exc).__name__})",
               time.monotonic()-started)
        return "FAIL"


def system_check():
    for service, essential in [
        ("dashboard", True), ("united_bot", True), ("vk_bot", False),
        ("cross_monitor", False), ("adguardvpn", False),
        ("e2e_nightly.timer", False)
    ]:
        try:
            proc = subprocess.run(["systemctl", "is-active", service],
                                  capture_output=True, text=True, timeout=8)
            state = proc.stdout.strip() or "unknown"
            result("LIVE", service, "PASS" if state == "active"
                   else "FAIL" if essential else "WARN", state)
        except Exception:
            result("LIVE", service, "WARN", "статус недоступен")
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:8081/api/health", timeout=8) as response:
            status = response.status
        result("LIVE", "Dashboard HTTP /api/health",
               "PASS" if status == 200 else "FAIL", f"HTTP {status}")
    except Exception as exc:
        result("LIVE", "Dashboard HTTP /api/health", "FAIL", type(exc).__name__)


def snapshot(key, folder):
    if not folder.is_dir():
        result(key, "исходный код", "SKIP", f"отсутствует {folder}")
        return None
    revision = subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=15)
    if revision.returncode:
        result(key, "исходный код", "FAIL", "нет Git-репозитория")
        return None
    sha = revision.stdout.strip()
    status = subprocess.run(["git", "-C", str(folder), "diff", "--quiet"],
                            timeout=15).returncode
    INFO[key] = {"sha": sha, "tracked_dirty": status != 0}
    target = ROOT / key
    target.mkdir()
    try:
        archive = subprocess.Popen(["git", "-C", str(folder), "archive",
                                    "--format=tar", "HEAD"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        extracted = subprocess.run(["tar", "-xf", "-", "-C", str(target)],
                                   stdin=archive.stdout, stderr=subprocess.DEVNULL,
                                   timeout=120, check=False)
        archive.stdout.close()
        ret = archive.wait(timeout=15)
        if extracted.returncode or ret:
            raise RuntimeError("git archive/tar failed")
        result(key, "снимок исходного кода", "PASS", sha[:12] +
               (" (рабочие файлы изменены)" if status else ""))
        return target
    except Exception as exc:
        result(key, "снимок исходного кода", "FAIL", type(exc).__name__)
        return None


def syntax_checks(key, target):
    run(key, "Python syntax", [PY, "-m", "compileall", "-q", str(target)],
        cwd=target, seconds=180)
    if NODE and any(target.rglob("*.js")):
        files = [p for pattern in ("*.js", "*.cjs", "*.mjs")
                 for p in target.rglob(pattern) if "node_modules" not in p.parts]
        files.sort()
        if not files:
            return
        # Node's --check parses JavaScript without running any application code.
        checks = [NODE, "--check"]
        start = time.monotonic()
        bad = []
        log = BASE / (key + "-js-syntax.log")
        with log.open("wb") as stream:
            for file in files[:600]:
                try:
                    proc = subprocess.run(checks + [str(file)], cwd=target,
                                          stdout=stream, stderr=subprocess.STDOUT,
                                          timeout=12, env=ENV)
                    if proc.returncode:
                        bad.append(str(file.relative_to(target)))
                except subprocess.TimeoutExpired:
                    bad.append(str(file.relative_to(target)) + " (timeout)")
        status = "FAIL" if bad else "PASS"
        result(key, "JavaScript syntax", status,
               f"файлов {min(len(files),600)}, ошибок {len(bad)}" +
               (", первые: " + ", ".join(bad[:3]) if bad else ""),
               time.monotonic()-start)


def regression(key, target):
    # Python integration tests also spawn Node and require jsdom.
    # Create the same dependency layout as the gated production deploy
    # before starting pytest, not only before the separate JS suite.
    if key == "dashboard":
        modules = target / "node_modules"
        host_modules = SOURCES[key] / "node_modules"
        if (host_modules / "jsdom").is_dir() and not modules.exists():
            modules.symlink_to(host_modules, target_is_directory=True)
    pytests = list(target.rglob("test_*.py"))
    if pytests:
        venv = SOURCES[key] / "venv"
        packages = [str(p) for p in (venv / "lib").glob("python*/site-packages")] if venv.is_dir() else []
        testenv = {**ENV, "PYTHONPATH": os.pathsep.join([str(target), *packages])}
        run(key, "полный Python pytest", [PY, "-m", "pytest", "-q",
                                           "--disable-warnings", "--maxfail=20"],
            cwd=target, seconds=600, env=testenv)
    else:
        result(key, "полный Python pytest", "SKIP", "тесты не найдены")
    if key == "dashboard":
        if not NODE:
            result(key, "полный MiniApp Node test suite", "SKIP", "Node.js отсутствует")
        else:
            files = sorted(str(p.name) for p in target.glob("test_*.cjs"))
            host_modules = SOURCES[key] / "node_modules"
            if files and (host_modules / "jsdom").is_dir():
                # Node resolves imports from the test file location. A symlink
                # matches the known-good gated deployment test setup.
                modules = target / "node_modules"
                if not modules.exists():
                    modules.symlink_to(host_modules, target_is_directory=True)
                batch_size = 6
                failed_batches = []
                for i in range(0, len(files), batch_size):
                    batch = files[i:i + batch_size]
                    part = i // batch_size + 1
                    status = run(key, f"MiniApp JavaScript группа {part:03d}",
                                 [NODE, "--test", "--test-concurrency=2", *batch],
                                 cwd=target, seconds=150,
                                 env={**ENV, "NODE_PATH": str(host_modules)})
                    if status != "PASS":
                        failed_batches.append({"group": part, "files": batch})
                INFO["miniapp_node"] = {
                    "files": len(files), "groups": (len(files) + batch_size - 1) // batch_size,
                    "failed_groups": failed_batches,
                }
                result(key, "полный MiniApp Node test suite",
                       "FAIL" if failed_batches else "PASS",
                       f"файлов {len(files)}, ошибочных групп {len(failed_batches)}")
            elif files:
                result(key, "полный MiniApp Node test suite", "SKIP",
                       "нет установленного jsdom в /root/dashboard/node_modules")
            else:
                result(key, "полный MiniApp Node test suite", "SKIP", "нет test_*.cjs")
        asset = target / "build_miniapp_assets.py"
        html = target / "miniapp.html"
        if asset.exists() and html.exists():
            original = hashlib.sha256(html.read_bytes()).hexdigest()
            run(key, "сборка ресурсов MiniApp", [PY, str(asset)],
                cwd=target, seconds=80)
            current = hashlib.sha256(html.read_bytes()).hexdigest()
            result(key, "идемпотентность сборки", "PASS" if original == current
                   else "FAIL", "miniapp.html не изменяется" if original == current
                   else "генератор изменил miniapp.html")


def infrastructure(target):
    files = list(target.rglob("*.sh"))
    started = time.monotonic()
    failed = []
    for file in files[:500]:
        try:
            p = subprocess.run(["bash", "-n", str(file)], cwd=target,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=12, check=False)
            if p.returncode:
                failed.append(str(file.relative_to(target)))
        except Exception:
            failed.append(str(file.relative_to(target)))
    result("vps-infra", "Bash syntax", "FAIL" if failed else "PASS",
           f"проверено {min(500,len(files))}; ошибки: " +
           (", ".join(failed[:5]) if failed else "0"), time.monotonic()-started)


def storage_checks():
    """Check recent bot heartbeat and SQLite integrity without changing data."""
    import sqlite3
    heartbeat = Path("/root/telegram_bot/Data/healthcheck.txt")
    if heartbeat.is_file():
        age = int(time.time() - heartbeat.stat().st_mtime)
        result("LIVE", "Telegram heartbeat", "PASS" if age < 300 else "WARN",
               f"последнее обновление {age} с назад")
    else:
        result("LIVE", "Telegram heartbeat", "WARN", "файл отсутствует")
    try:
        disk = shutil.disk_usage("/")
        free = disk.free / disk.total * 100
        result("LIVE", "свободное место диска", "PASS" if free >= 10 else "WARN",
               f"{free:.1f}% свободно")
    except Exception:
        result("LIVE", "свободное место диска", "WARN", "не удалось измерить")
    roots = [Path("/root/dashboard/Data"), Path("/root/telegram_bot/Data")]
    files = sorted((p for root in roots if root.is_dir()
                    for p in root.rglob("*") if p.suffix.lower() in
                    (".sqlite3", ".sqlite", ".db") and p.is_file()))
    tested = 0
    for path in files[:40]:
        if path.stat().st_size > 200 * 1024 * 1024:
            continue
        try:
            connection = sqlite3.connect("file:" + str(path) + "?mode=ro",
                                         uri=True, timeout=2)
            try:
                connection.execute("PRAGMA query_only=ON")
                check = connection.execute("PRAGMA quick_check(1)").fetchone()
                if not check or check[0] != "ok":
                    result("LIVE", "SQLite integrity", "FAIL",
                           f"ошибка базы {path.name}")
                tested += 1
            finally:
                connection.close()
        except Exception:
            result("LIVE", "SQLite integrity", "WARN",
                   f"база недоступна для проверки {path.name}")
    result("LIVE", "SQLite read-only quick_check", "PASS",
           f"проверено {tested} баз из {len(files)} обнаруженных")


def browser_e2e():
    script = Path("/root/ai_ops/vk_e2e.py")
    python = Path("/root/e2e/bin/python")
    if not python.is_file() or not script.is_file():
        result("E2E", "TG/VK Chromium", "SKIP", "браузерный раннер не установлен")
        return
    output = BASE / "browser"
    output.mkdir(mode=0o700)
    run("E2E", "TG/VK Chromium (записи API перехватываются)",
        [str(python), str(script)], cwd=script.parent, seconds=900,
        env={**ENV, "E2E_OUT": str(output), "E2E_BASE": "http://127.0.0.1:8081"})
    report = output / "report.json"
    if report.exists():
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
            summary = {"modes": sorted(data.get("modes", {}).keys()),
                       "fail_count": len(data.get("fails", [])),
                       "warn_count": len(data.get("warns", []))}
            INFO["browser_e2e"] = summary
            result("E2E", "отчёт сценариев", "PASS" if not summary["fail_count"]
                   else "FAIL", json.dumps(summary, ensure_ascii=False))
        except Exception:
            result("E2E", "отчёт сценариев", "WARN", "невозможно разобрать JSON")
    else:
        result("E2E", "отчёт сценариев", "WARN", "файл report.json не создан")


try:
    print("NPCore full regression | только проверка | " + STAMP, flush=True)
    print("Отчёт: " + str(BASE), flush=True)
    system_check()
    storage_checks()
    snapshots = {}
    for key, path in SOURCES.items():
        snapshots[key] = snapshot(key, path)
    bot_source = snapshots.get("telegram-bot")
    if bot_source is not None:
        # Shared widget integration expects ../telegram_bot/db.py next
        # to Dashboard. Point only at another isolated Git snapshot.
        (ROOT / "telegram_bot").symlink_to(bot_source, target_is_directory=True)
    for key, target in snapshots.items():
        if target is None:
            continue
        print("=== " + key + " ===", flush=True)
        syntax_checks(key, target)
        regression(key, target)
        if key == "vps-infra":
            infrastructure(target)
    print("=== Браузерная проверка ===", flush=True)
    browser_e2e()
except BaseException as exc:
    result("AUDIT", "выполнение", "FAIL", type(exc).__name__)
finally:
    report = {"generated_at": STAMP, "duration_sec": round(time.monotonic()-START, 1),
              "scope": "snapshots, tests, syntax, production health, read-only E2E",
              "checks": STATS, "versions": INFO}
    (BASE / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    counts = {status: sum(1 for x in STATS if x["status"] == status)
              for status in ("PASS", "FAIL", "WARN", "SKIP")}
    print("\n=== NPCore regression summary ===")
    print(" ".join(f"{k}: {v}" for k, v in counts.items()))
    print("Папка подробностей: " + str(BASE))
    print("Службы и данные не изменялись.")
    WORK.cleanup()
    if counts["FAIL"]:
        sys.exit(1)
