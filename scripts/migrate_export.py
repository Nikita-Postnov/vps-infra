#!/usr/bin/env python3
"""migrate_export.py — всё для переезда на другой VPS одним зашифрованным архивом.

Ничего не меняет на сервере (кроме --final / --undo-final, см. ниже) — только читает и пишет архив.

  python3 /root/migrate_export.py --check        что попадёт в архив, размеры, чего не хватает (ничего не пишет)
  python3 /root/migrate_export.py                сделать архив /root/migrate_<дата>.tar.gz.gpg (спросит пароль)
  python3 /root/migrate_export.py --final        ДЕНЬ ПЕРЕЕЗДА: остановить ботов здесь (и выключить автозапуск),
                                                 потом архив — данные в нём самые свежие, два бота не работают сразу
  python3 /root/migrate_export.py --undo-final   передумал / новый сервер не поднялся — вернуть всё как было

Что внутри: код и данные ботов, dashboard, userbot (с сессией), AI-Ops, vps-infra, NP Runner,
секреты (/root/*, .ssh, .gnupg), НАСТОЯЩИЕ юниты systemd и crontab (не замаскированные, как в vps-infra),
nginx, proxychains, logrotate, Prometheus/Grafana, adguardvpn-cli; manifest.json — версии ОС и Python,
пакеты apt и pip, включённые сервисы, адреса, хэш каждого файла.
Не внутри: venv (новый сервер пересобирает их по requirements.lock), кэши, *.bak, локальные бэкапы.

Шифрование: gpg, AES-256, пароль спрашивается здесь и на новом сервере. Без пароля архив не прочитать.
Переносить: scp /root/migrate_*.tar.gz.gpg /root/migrate_bootstrap.py root@НОВЫЙ_IP:/root/   (сервер → сервер)
Дальше на новом сервере: python3 migrate_bootstrap.py /root/migrate_*.tar.gz.gpg --check
"""
import argparse
import getpass
import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time

VERSION = "MIGRATE v1"
ROOT = os.environ.get("MIG_SRC_ROOT", "/").rstrip("/") or ""      # тесты подставляют свой «сервер»
NOSYS = os.environ.get("MIG_NO_SYSTEM") == "1"                     # тесты: без systemctl/crontab/apt

# каталоги целиком (без исключённого ниже)
DIRS = [
    "root/telegram_bot", "root/vk_bot", "root/dashboard", "root/tg_userbot", "root/ai_ops", "root/vps-infra",
    "var/www/nprunner",
    "root/.ssh", "root/.gnupg", "root/.local/share/adguardvpn-cli", "root/.config/adguardvpn-cli",
    "etc/nginx/sites-available", "etc/ssh/sshd_config.d", "etc/prometheus", "etc/grafana", "var/lib/grafana",
    "etc/letsencrypt",
]
# отдельные файлы
FILES = [
    "etc/proxychains4.conf", "etc/logrotate.d/telegram_bot", "usr/local/bin/adguardvpn-cli",
    "root/.gitconfig", "root/.bashrc", "root/.profile",
]
# всё лишнее и пересобираемое
EXCLUDE_PARTS = {"venv", ".venv", "__pycache__", ".pytest_cache", "node_modules", ".mypy_cache"}
EXCLUDE_SUFFIX = (".pyc", ".pyo")
EXCLUDE_PREFIX = ("root/telegram_bot/Data/backups/",)
TOP_SKIP_SUFFIX = (".tar.gz", ".tgz", ".gpg", ".log", ".zip")
MAX_TOP_FILE = 50 * 1024 * 1024
# остановить на время переезда (--final): всё, что пишет данные или шлёт сообщения
FINAL_UNITS = ["united_bot.service", "vk_bot.service", "tg_userbot.service", "dashboard.service",
               "cross_monitor.service", "ai_ops.timer", "rem_canary.timer", "e2e_nightly.timer",
               "db_snapshot.timer", "backup_verify.timer"]
FINAL_MARK = "root/.migrated_away.json"
EMPTY_DIRS = []                                            # заполняет collect()


def P(rel):
    return os.path.join(ROOT + "/", rel) if ROOT else "/" + rel


def sh(cmd, timeout=60, input=None):
    try:
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout,
                           input=input, env={**os.environ, "LD_PRELOAD": ""})
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, repr(e)


def excluded(rel):
    parts = rel.split("/")
    if EXCLUDE_PARTS & set(parts):
        return True
    if rel.endswith(EXCLUDE_SUFFIX) or ".bak" in parts[-1]:
        return True
    return rel.startswith(EXCLUDE_PREFIX)


def collect():
    """→ (files: [rel], symlinks: {rel: target}, missing: [rel])"""
    files, links, missing = [], {}, []
    EMPTY_DIRS.clear()

    def add(rel):
        full = P(rel)
        if os.path.islink(full):
            links[rel] = os.readlink(full)
        elif os.path.isfile(full):
            files.append(rel)

    for d in DIRS:
        base = P(d)
        if not os.path.isdir(base):
            missing.append(d + "/")
            continue
        for dp, dns, fns in os.walk(base):
            rel_dp = os.path.relpath(dp, P("")) if ROOT else dp.lstrip("/")
            for x in dns + fns:                       # ссылки (и на папки) — до фильтра папок
                rel = f"{rel_dp}/{x}"
                if os.path.islink(os.path.join(dp, x)) and not excluded(rel):
                    links[rel] = os.readlink(os.path.join(dp, x))
            dns[:] = [x for x in dns if not excluded(f"{rel_dp}/{x}") and not os.path.islink(os.path.join(dp, x))]
            if not dns and not fns and not excluded(rel_dp):
                EMPTY_DIRS.append(rel_dp)                # пустые папки тоже нужны (Data/storage, .git/refs/tags…)
            for f in fns:
                rel = f"{rel_dp}/{f}"
                if not excluded(rel) and not os.path.islink(os.path.join(dp, f)):
                    files.append(rel)
    for f in FILES:
        if os.path.lexists(P(f)):
            add(f)
        else:
            missing.append(f)
    # верхний уровень /root: скрипты и секреты (*.txt, .watch_key, gitpush.sh …), без архивов и логов
    for f in sorted(os.listdir(P("root"))) if os.path.isdir(P("root")) else []:
        full = P("root/" + f)
        if os.path.islink(full) and not f.startswith("migrate_"):
            links["root/" + f] = os.readlink(full)
            continue
        if os.path.isfile(full) and not os.path.islink(full) and not f.endswith(TOP_SKIP_SUFFIX) \
                and ".bak" not in f and not (f.startswith("migrate_") and ".tar" in f) and f != os.path.basename(FINAL_MARK) \
                and os.path.getsize(full) <= MAX_TOP_FILE:
            files.append("root/" + f)
    # свои юниты systemd (пакетные лежат в /lib — их ставит apt)
    sd = P("etc/systemd/system")
    if os.path.isdir(sd):
        for f in sorted(os.listdir(sd)):
            full = os.path.join(sd, f)
            if f.endswith((".service", ".timer")) and os.path.isfile(full) and not os.path.islink(full):
                files.append("etc/systemd/system/" + f)
            elif f.endswith(".d") and os.path.isdir(full) and not f.endswith(".wants.d"):
                for c in sorted(os.listdir(full)):
                    if c.endswith(".conf") and os.path.isfile(os.path.join(full, c)):
                        files.append(f"etc/systemd/system/{f}/{c}")
    return sorted(set(files)), links, missing


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def public_ip():
    if NOSYS:
        return os.environ.get("MIG_TEST_IP", "")
    for cmd in ("curl -s --max-time 6 https://api.ipify.org", "curl -s --max-time 6 https://ifconfig.me"):
        rc, out = sh(cmd, 10)
        out = out.strip()
        if rc == 0 and out.count(".") == 3 and len(out) <= 15:
            return out
    rc, out = sh("hostname -I")
    return (out.split() or [""])[0]


def manifest(files, links):
    m = {"version": VERSION, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "hostname": socket.gethostname(),
         "ip": public_ip(), "python": platform.python_version(), "files": {}, "symlinks": links,
         "dirs": sorted(EMPTY_DIRS)}
    try:
        m["os"] = dict(l.strip().split("=", 1) for l in open(P("etc/os-release")) if "=" in l)
    except Exception:
        m["os"] = {}
    if not NOSYS:
        m["enabled_units"] = [l.split()[0] for l in sh("systemctl list-unit-files --state=enabled --no-legend "
                                                          "--no-pager")[1].splitlines() if l.strip()]
        m["apt_manual"] = sh("apt-mark showmanual")[1].split()
        # пакеты, поставленные pip в системный Python (dashboard запускается /usr/local/bin/uvicorn)
        d = "/usr/local/lib/python%s/dist-packages" % ".".join(platform.python_version_tuple()[:2])
        m["pip_system"] = sh(f"/usr/bin/python3 -m pip freeze --path {d}")[1].split() if os.path.isdir(d) else []
        m["nginx_enabled"] = sorted(os.listdir("/etc/nginx/sites-enabled")) if os.path.isdir("/etc/nginx/sites-enabled") else []
        rc, ts = sh("tailscale status --json", 15)
        try:
            self_ = json.loads(ts).get("Self") or {}
            m["tailscale"] = {"hostname": self_.get("HostName", ""), "dns": (self_.get("DNSName") or "").rstrip(".")}
        except Exception:
            m["tailscale"] = {}
        rc, ct = sh("crontab -l")
        m["crontab"] = ct if rc == 0 else ""
    else:
        t = json.loads(os.environ.get("MIG_TEST_SYS", "{}"))
        m.update({k: t.get(k, d) for k, d in (("enabled_units", []), ("apt_manual", []), ("pip_system", []),
                                               ("nginx_enabled", []), ("tailscale", {}), ("crontab", ""))})
    m["venvs"] = []
    for proj in ("root/telegram_bot", "root/vk_bot", "root/tg_userbot", "root/dashboard"):
        vpy = P(proj + "/venv/bin/python")
        lock = next((x for x in ("requirements.lock", "requirements.txt") if os.path.isfile(P(f"{proj}/{x}"))), "")
        if os.path.exists(vpy) or lock:
            ver = sh([vpy, "-c", "import sys;print(sys.version.split()[0])"])[1].strip() if os.path.exists(vpy) else ""
            m["venvs"].append({"dir": "/" + proj, "venv": os.path.exists(vpy), "lock": lock, "python": ver})
    m["git"] = {}
    for repo in ("root/telegram_bot", "root/vk_bot", "root/dashboard", "root/vps-infra", "var/www/nprunner",
                 "root/backups-offsite", "root/tg_userbot", "root/ai_ops"):
        if os.path.isdir(P(repo + "/.git")):
            rc, url = sh(["git", "-C", P(repo), "remote", "get-url", "origin"])
            m["git"]["/" + repo] = url.strip() if rc == 0 else ""
    for rel in files:
        st = os.stat(P(rel))
        m["files"][rel] = {"sha256": sha(P(rel)), "size": st.st_size, "mode": st.st_mode & 0o7777}
    return m


def human(n):
    for u in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024:
            return f"{n:.0f} {u}"
        n /= 1024
    return f"{n:.1f} ТБ"


def check():
    files, links, missing = collect()
    total = sum(os.path.getsize(P(f)) for f in files)
    groups = {}
    for f in files:
        parts = f.split("/")
        k = ("etc/systemd" if f.startswith("etc/systemd") else
             "root/* (скрипты, секреты)" if parts[0] == "root" and len(parts) == 2 else "/".join(parts[:2]))
        g = groups.setdefault(k, [0, 0])
        g[0] += 1
        g[1] += os.path.getsize(P(f))
    print(f"== {VERSION}: что попадёт в архив")
    for k, (n, s) in sorted(groups.items(), key=lambda x: -x[1][1]):
        print(f"  {k:<40} {n:>6} файлов  {human(s):>9}")
    print(f"  {'итого':<40} {len(files):>6} файлов  {human(total):>9}  (+ ссылок: {len(links)})")
    if missing:
        print("== нет на этом сервере (это нормально, если не пользуешься):")
        for m in missing:
            print("  –", m)
    need = ["root/telegram_bot/Data/bot_token.txt", "root/telegram_bot/main.py", "etc/systemd/system/united_bot.service"]
    bad = [n for n in need if n not in files]
    print("== главное:", "всё на месте" if not bad else "НЕ ХВАТАЕТ: " + ", ".join(bad))
    free = shutil.disk_usage(P("root") if os.path.isdir(P("root")) else "/").free
    print(f"== места на диске: {human(free)} свободно, архив будет примерно до {human(total)}"
          + ("" if free > total * 1.2 else "  ⚠️ может не хватить"))
    return 0 if not bad else 1


def ask_pass():
    p = os.environ.get("MIG_PASS")
    if p:
        return p
    while True:
        a = getpass.getpass("Пароль для архива (запомни — без него архив не открыть): ")
        if len(a) < 8:
            print("  короче 8 символов — придумай подлиннее")
            continue
        if getpass.getpass("Ещё раз: ") == a:
            return a
        print("  не совпало, ещё раз")


def export(out_dir, final=False, stopped=()):
    files, links, missing = collect()
    print(f"== собираю: {len(files)} файлов…")
    m = manifest(files, links)
    m["missing"] = missing
    m["final"] = final            # старый сервер уже остановлен — новый может сразу стартовать
    # --final выключил автозапуск ботов ДО сборки — на новом сервере они должны включиться, как было
    m["enabled_units"] = sorted(set(m.get("enabled_units", [])) | set(stopped))
    pw = ask_pass()
    ts = time.strftime("%Y%m%d_%H%M")
    out = os.path.join(out_dir, f"migrate_{ts}.tar.gz.gpg")
    tmp = tempfile.mkdtemp(prefix="mig_")
    try:
        os.makedirs(os.path.join(tmp, "MIGRATE"))
        with open(os.path.join(tmp, "MIGRATE", "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(m, fh, ensure_ascii=False, indent=1)
        lst = os.path.join(tmp, "list")
        with open(lst, "w", encoding="utf-8") as fh:
            fh.write("\n".join(files + sorted(links)) + "\n")
        pwf = os.path.join(tmp, "pw")
        fd = os.open(pwf, os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, pw.encode())
        os.close(fd)
        tar = subprocess.Popen(["tar", "-czf", "-", "--no-recursion", "-C", ROOT or "/", "-T", lst,
                                "-C", tmp, "MIGRATE/manifest.json"], stdout=subprocess.PIPE)
        gpg = subprocess.run(["gpg", "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase-file", pwf,
                              "--symmetric", "--cipher-algo", "AES256", "-o", out], stdin=tar.stdout,
                             capture_output=True, text=True, env={**os.environ, "LD_PRELOAD": ""})
        tar.stdout.close()
        trc = tar.wait()
        if trc != 0 or gpg.returncode != 0:
            print("❌ архив не собрался:", gpg.stderr[-300:])
            try:
                os.remove(out)
            except OSError:
                pass
            return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    os.chmod(out, 0o600)
    print(f"✅ {out}  ({human(os.path.getsize(out))}, файлов: {len(files)}, сервер {m['hostname']} / {m['ip']})")
    boot = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrate_bootstrap.py")
    print("   перенести:  scp", out, boot if os.path.exists(boot) else "/root/migrate_bootstrap.py", "root@НОВЫЙ_IP:/root/")
    print("   на новом:   python3 /root/migrate_bootstrap.py", "/root/" + os.path.basename(out), "--check")
    return 0


def final(undo=False, out_dir=""):
    mark = P(FINAL_MARK)
    if undo:
        if not os.path.exists(mark):
            print("Отметки о переезде нет — нечего возвращать.")
            return 0
        units = json.load(open(mark)).get("units", [])
        for u in units:
            if not NOSYS:
                sh(["systemctl", "enable", "--now", u])
            print("  ▶️", u)
        os.remove(mark)
        print("✅ всё запущено обратно, этот сервер снова основной")
        return 0
    if not os.environ.get("MIG_YES"):
        a = input("Остановить ботов на ЭТОМ сервере и выключить их автозапуск? (да/нет) ").strip().lower()
        if a not in ("да", "y", "yes"):
            print("Отменено.")
            return 1
    stopped = []
    for u in FINAL_UNITS:
        if NOSYS:
            stopped.append(u)
            continue
        rc, out = sh(["systemctl", "is-enabled", u])
        if out.strip() in ("enabled", "static") or sh(["systemctl", "is-active", u])[1].strip() == "active":
            sh(["systemctl", "disable", "--now", u])
            stopped.append(u)
            print("  ⏹", u)
    with open(mark, "w") as fh:
        json.dump({"ts": time.time(), "units": stopped}, fh)
    print("== боты остановлены, автозапуск выключен (вернуть: --undo-final)")
    return export(out_dir or os.path.dirname(P("root/x")), final=True, stopped=stopped)


def main():
    ap = argparse.ArgumentParser(description="архив для переезда на другой VPS")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--undo-final", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if not NOSYS and os.geteuid() != 0:
        print("Нужен root.")
        return 1
    if a.check:
        return check()
    if a.undo_final:
        return final(undo=True)
    if a.final:
        return final(out_dir=a.out)
    return export(a.out or os.path.dirname(P("root/x")))


if __name__ == "__main__":
    sys.exit(main())
