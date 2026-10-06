#!/usr/bin/env python3
"""migrate_bootstrap.py — поднять всё на НОВОМ сервере из архива migrate_export.py.

  python3 migrate_bootstrap.py ARCHIVE --check    расшифровать, сверить хэши, проверить сервер — ничего не ставит
  python3 migrate_bootstrap.py ARCHIVE            поставить всё (пакеты, файлы, venv, юниты, cron, nginx),
                                                  НО НЕ ЗАПУСКАТЬ — старый сервер ещё работает (репетиция)
  python3 migrate_bootstrap.py ARCHIVE --start    день переезда: то же + запуск сервисов и живые проверки
                                                  (архив должен быть сделан с --final на старом сервере)

Повторный запуск безопасен: совпадающие файлы не трогает, отличающиеся сохраняет в /root/migrate_backup_<дата>/.
Что зависит от адреса сервера (прямой вход sslip.io, ссылки с IP в коде) — показывает и чинит --fix-ip.
"""
import argparse
import getpass
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

VERSION = "MIGRATE v1"
ROOT = os.environ.get("MIG_DST_ROOT", "").rstrip("/")             # тесты: свой «новый сервер»
NOSYS = os.environ.get("MIG_NO_SYSTEM") == "1"                     # тесты: без apt/systemctl/crontab/nginx
BASE_APT = ["python3", "python3-venv", "python3-pip", "python3-dev", "build-essential", "git", "curl", "gnupg",
            "nginx", "proxychains4", "certbot", "sqlite3", "ffmpeg", "cron", "logrotate", "rsync", "jq"]
START_ORDER = ["adguardvpn.service", "united_bot.service", "vk_bot.service", "dashboard.service",
               "tg_userbot.service", "cross_monitor.service", "bot_exporter.service", "alert_monitor.service"]
_res = []


def D(rel):
    return (ROOT + "/" + rel) if ROOT else "/" + rel


def say(s=""):
    print(s, flush=True)


def step(title, ok, detail=""):
    _res.append(bool(ok))
    say(("  ✅ " if ok else "  ❌ ") + title + (f" — {detail}" if detail else ""))
    return ok


def warn(title, detail=""):
    say("  ⚠️  " + title + (f" — {detail}" if detail else ""))


def sh(cmd, timeout=600, input=None):
    if NOSYS and not (isinstance(cmd, list) and cmd[0] in ("gpg", "tar", "nginx")):
        return 0, "(тест: не запускаю) " + (cmd if isinstance(cmd, str) else " ".join(cmd))
    try:
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout,
                           input=input, env={**os.environ, "LD_PRELOAD": "", "DEBIAN_FRONTEND": "noninteractive"})
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "таймаут"
    except Exception as e:
        return 1, repr(e)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def public_ip():
    if NOSYS:
        return os.environ.get("MIG_TEST_NEW_IP", "")
    for cmd in ("curl -s --max-time 6 https://api.ipify.org", "curl -s --max-time 6 https://ifconfig.me"):
        rc, out = sh(cmd, 10)
        out = out.strip()
        if rc == 0 and out.count(".") == 3 and len(out) <= 15:
            return out
    return (sh("hostname -I")[1].split() or [""])[0]


# ── 1. расшифровка и сверка ────────────────────────────────────────────────
def unpack(archive, stage):
    pw = os.environ.get("MIG_PASS") or getpass.getpass("Пароль архива: ")
    tmp = tempfile.mkdtemp(prefix="migpw_")
    pwf = os.path.join(tmp, "pw")
    fd = os.open(pwf, os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, pw.encode())
    os.close(fd)
    try:
        g = subprocess.Popen(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase-file", pwf, "-d", archive],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "LD_PRELOAD": ""})
        t = subprocess.run(["tar", "-xzf", "-", "-C", stage], stdin=g.stdout, capture_output=True, text=True)
        g.stdout.close()
        grc = g.wait()
        gerr = g.stderr.read().decode("utf-8", "replace")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if grc != 0:
        return None, "не расшифровался — неверный пароль?" if "decrypt" in gerr.lower() or "bad" in gerr.lower() else gerr[-200:]
    if t.returncode != 0:
        return None, "tar: " + t.stderr[-200:]
    try:
        return json.load(open(os.path.join(stage, "MIGRATE", "manifest.json"), encoding="utf-8")), ""
    except Exception as e:
        return None, "нет manifest.json: " + repr(e)


def verify(stage, m):
    bad = [rel for rel, meta in m["files"].items()
           if not os.path.isfile(os.path.join(stage, rel)) or sha(os.path.join(stage, rel)) != meta["sha256"]]
    return bad


# ── 2. сервер ──────────────────────────────────────────────────────────────
def preflight(m, archive):
    say("\n== новый сервер")
    if not NOSYS:
        step("запущено от root", os.geteuid() == 0)
    osr = {}
    try:
        osr = dict(l.strip().split("=", 1) for l in open("/etc/os-release") if "=" in l)
    except Exception:
        pass
    old = (m.get("os") or {}).get("PRETTY_NAME", "?").strip('"')
    new = osr.get("PRETTY_NAME", "?").strip('"')
    step("ОС", osr.get("ID", "").strip('"') in ("debian", "ubuntu") or NOSYS, f"старый: {old} · новый: {new}")
    if old != new:
        warn("версия ОС другая", "venv пересоберутся по requirements.lock — это нормально")
    free = shutil.disk_usage(D("root") if os.path.isdir(D("root")) else "/").free
    need = sum(f["size"] for f in m["files"].values()) * 2 + 3 * 1024 ** 3
    step("места на диске", free > need, f"свободно {free // 1024 ** 3} ГБ, нужно ~{need // 1024 ** 3} ГБ (с venv)")
    if not NOSYS:
        rc, out = sh("ss -ltnH")
        busy = [p for p in ("8080", "8081", "9102", "443") if f":{p} " in out]
        if busy:
            warn("порты заняты", ", ".join(busy) + " — если это прошлый запуск bootstrap, ничего страшного")


def apt_install(m):
    say("\n== пакеты")
    rc, out = sh("apt-get update -qq", 600)
    step("apt-get update", rc == 0, "" if rc == 0 else out[-200:])
    rc, out = sh(["apt-get", "install", "-y", "-qq"] + BASE_APT, 1800)
    step("базовые пакеты", rc == 0, f"{len(BASE_APT)} шт." if rc == 0 else out[-300:])
    extra = [p for p in m.get("apt_manual", []) if p not in BASE_APT]
    if extra and not NOSYS:
        rc, out = sh("apt-cache pkgnames", 120)
        avail = set(out.split())
        have = [p for p in extra if p in avail]
        miss = [p for p in extra if p not in avail]
        if have:
            rc, out = sh(["apt-get", "install", "-y", "-qq"] + have, 3600)
            if rc != 0:      # по одному — чтобы один битый пакет не сорвал остальные
                for p in have:
                    sh(["apt-get", "install", "-y", "-qq", p], 900)
        if miss:
            warn("нет в apt этого сервера (ставились из своих репозиториев)", ", ".join(miss[:15]))
    if m.get("pip_system"):
        rc, out = sh(["/usr/bin/python3", "-m", "pip", "install", "-q", "--break-system-packages"] + m["pip_system"], 1800)
        step("pip в системный Python (dashboard/uvicorn)", rc == 0, f"{len(m['pip_system'])} пакетов" if rc == 0 else out[-300:])
    if not NOSYS and not shutil.which("tailscale"):
        rc, out = sh("curl -fsSL https://tailscale.com/install.sh | sh", 900)
        step("Tailscale", rc == 0, "" if rc == 0 else out[-200:])


# ── 3. файлы ───────────────────────────────────────────────────────────────
def _ip_swapped(src, old_ip, new_ip):
    """Содержимое файла из архива после замены IP (как делает --fix-ip) — или None."""
    if not (old_ip and new_ip and old_ip != new_ip):
        return None
    try:
        t = open(src, encoding="utf-8").read()
    except Exception:
        return None
    if old_ip not in t and old_ip.replace(".", "-") not in t:
        return None
    t = t.replace(old_ip.replace(".", "-") + ".sslip.io", new_ip.replace(".", "-") + ".sslip.io").replace(old_ip, new_ip)
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def place(stage, m, backup, old_ip="", new_ip=""):
    say("\n== файлы")
    new, same, replaced = 0, 0, 0
    for rel, meta in sorted(m["files"].items()):
        src, dst = os.path.join(stage, rel), D(rel)
        if os.path.isfile(dst) and not os.path.islink(dst):
            cur = sha(dst)
            if cur == meta["sha256"] or cur == _ip_swapped(src, old_ip, new_ip):   # тот же файл / уже с новым IP
                same += 1
                continue
            bk = os.path.join(backup, rel)
            os.makedirs(os.path.dirname(bk), exist_ok=True)
            shutil.copy2(dst, bk)
            replaced += 1
        else:
            new += 1
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        os.chmod(dst, meta.get("mode", 0o644))
    for rel in m.get("dirs") or []:
        os.makedirs(D(rel), exist_ok=True)
    for rel, target in (m.get("symlinks") or {}).items():
        dst = D(rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.lexists(dst) and not os.path.islink(dst):
            continue
        if os.path.islink(dst):
            os.remove(dst)
        os.symlink(target, dst)
    for d in ("root/.ssh", "root/.gnupg"):
        if os.path.isdir(D(d)):
            os.chmod(D(d), 0o700)
    step("разложены", True, f"новых {new}, уже совпадали {same}, заменено {replaced}"
         + (f" (старые копии: {backup})" if replaced else ""))


def git_repos(m):
    """backups-offsite не в архиве (там только огромный зашифрованный бэкап) — пустое репо с тем же remote."""
    url = (m.get("git") or {}).get("/root/backups-offsite")
    if url and not os.path.isdir(D("root/backups-offsite/.git")):
        os.makedirs(D("root/backups-offsite"), exist_ok=True)
        sh(["git", "-C", D("root/backups-offsite"), "init", "-q"])
        sh(["git", "-C", D("root/backups-offsite"), "remote", "add", "origin", url])
        step("backups-offsite: пустое репо с прежним remote", True, "следующий offsite_backup.sh запушит туда")


def unit_venvs():
    """Какие venv запускают юниты: /root/<проект>/venv/bin/… → {/root/<проект>}."""
    out, sd = set(), D("etc/systemd/system")
    if not os.path.isdir(sd):
        return out
    import re as _re
    for f in os.listdir(sd):
        p = os.path.join(sd, f)
        if f.endswith(".service") and os.path.isfile(p):
            for mm in _re.finditer(r"(/root/[\w.-]+)/venv/bin/", open(p, encoding="utf-8", errors="replace").read()):
                out.add(mm.group(1))
    return out


BUILT = set()          # venv, которые собраны (или в тесте — будут собраны): /root/<проект>


def venvs(m):
    say("\n== venv (по requirements.lock)")
    known = {v["dir"]: v for v in m.get("venvs", [])}
    need = {d for d, v in known.items() if v.get("venv")} | unit_venvs()
    for d in sorted(need):
        proj = D(d.lstrip("/"))
        v = known.get(d) or {"dir": d, "venv": True, "python": ""}
        if not v.get("lock"):
            v["lock"] = next((x for x in ("requirements.lock", "requirements.txt") if os.path.isfile(os.path.join(proj, x))), "")
        if not v["lock"]:
            step(f"{d}/venv", False, "нет requirements.lock/.txt — собрать нечем")
            continue
        py = os.path.join(proj, "venv", "bin", "python")
        lock = os.path.join(proj, v["lock"]) if v.get("lock") else ""
        if NOSYS:
            if step(f"{v['dir']}/venv", bool(lock and os.path.isfile(lock)), f"(тест) соберётся из {v.get('lock') or '—'}"):
                BUILT.add(d)
            continue
        if os.path.exists(py) and sh([py, "-c", "import sys"])[0] == 0 and \
                (not lock or sh([py, "-m", "pip", "install", "-q", "--dry-run", "-r", lock], 600)[1].count("Would install") == 0):
            step(f"{v['dir']}/venv", True, "уже собран")
            BUILT.add(d)
            continue
        shutil.rmtree(os.path.join(proj, "venv"), ignore_errors=True)
        rc, out = sh(["/usr/bin/python3", "-m", "venv", os.path.join(proj, "venv")], 300)
        if rc == 0 and lock:
            sh([py, "-m", "pip", "install", "-q", "--upgrade", "pip"], 600)
            rc, out = sh([py, "-m", "pip", "install", "-q", "-r", lock], 3600)
            if rc != 0 and v["lock"] == "requirements.lock":       # точные версии не встали (другой Python) —
                txt = os.path.join(proj, "requirements.txt")        # пробуем свободные
                if os.path.isfile(txt):
                    warn(f"{v['dir']}: точные версии не встали, ставлю requirements.txt", out[-150:])
                    rc, out = sh([py, "-m", "pip", "install", "-q", "-r", txt], 3600)
        if rc == 0:
            BUILT.add(d)
        step(f"{v['dir']}/venv", rc == 0, f"Python {sh([py, '-c', 'import sys;print(sys.version.split()[0])'])[1].strip()}"
             + (f" (был {v.get('python')})" if v.get("python") else "") if rc == 0 else out[-300:])


# ── 4. система ─────────────────────────────────────────────────────────────
def systemd(m, old_ip, new_ip):
    say("\n== systemd, cron, nginx")
    units = sorted(f for f in os.listdir(D("etc/systemd/system")) if f.endswith((".service", ".timer"))) \
        if os.path.isdir(D("etc/systemd/system")) else []
    mine = [u for u in units if f"etc/systemd/system/{u}" in m["files"]]
    bad = []
    for u in mine:
        for line in open(D("etc/systemd/system/" + u), encoding="utf-8", errors="replace"):
            if line.startswith("ExecStart=") and not line.startswith("ExecStart=-"):
                exe = line.split("=", 1)[1].strip().lstrip("@-+!").split()[0]
                if os.path.exists(D(exe.lstrip("/"))) or any(exe.startswith(b + "/venv/bin/") for b in BUILT if NOSYS):
                    continue
                if exe.startswith("/root/") or not NOSYS:          # системные пути в тесте не проверить
                    bad.append(f"{u}: {exe}")
    step(f"юниты ({len(mine)})", not bad, "; ".join(bad[:5]))
    sh("systemctl daemon-reload")
    want = [u for u in m.get("enabled_units", []) if u in units or u in ("nginx.service", "cron.service",
                                                                          "tailscaled.service", "prometheus.service",
                                                                          "grafana-server.service")]
    rc, out = sh(["systemctl", "enable"] + want) if want else (0, "")
    step("автозапуск как на старом", rc == 0, f"{len(want)} юнитов (запуск — только с --start)" if rc == 0 else out[-200:])
    cron = m.get("crontab", "")
    if cron:
        if NOSYS:
            os.makedirs(D("var/spool/cron/crontabs"), exist_ok=True)
            open(D("var/spool/cron/crontabs/root"), "w").write(cron)
            step("crontab", True, f"{len([l for l in cron.splitlines() if l.strip() and not l.startswith('#')])} задач")
        else:
            rc, cur = sh("crontab -l")
            if rc == 0 and cur.strip() and cur.strip() != cron.strip():
                open(D(f"root/crontab.before_migrate_{time.strftime('%Y%m%d_%H%M')}"), "w").write(cur)
            rc, out = sh(["crontab", "-"], input=cron)
            step("crontab", rc == 0, out[-200:])
    # nginx: сайты, где прописан старый IP (прямой вход), не включаем — их переделывает setup_direct.py
    en_dir = D("etc/nginx/sites-enabled")
    os.makedirs(en_dir, exist_ok=True)
    skipped = []
    for site in m.get("nginx_enabled", []):
        av = D("etc/nginx/sites-available/" + site)
        if not os.path.isfile(av):
            continue
        if old_ip and new_ip and old_ip != new_ip and old_ip in open(av, encoding="utf-8", errors="replace").read():
            skipped.append(site)
            continue
        link = os.path.join(en_dir, site)
        if not os.path.lexists(link):
            os.symlink("../sites-available/" + site, link)
    if skipped:
        warn("nginx: не включил (там старый IP)", ", ".join(skipped) + " → python3 /root/setup_direct.py после --start")
    if not NOSYS:
        rc, out = sh("nginx -t")
        step("nginx -t", rc == 0, "" if rc == 0 else out[-300:])
        if rc == 0:
            sh("systemctl reload-or-restart nginx")


def offline_checks(m):
    say("\n== проверки без запуска")
    tok = D("root/telegram_bot/Data/bot_token.txt")
    step("токен бота на месте", os.path.isfile(tok) and os.path.getsize(tok) > 20)
    for proj, entry in (("root/telegram_bot", "main.py"), ("root/vk_bot", "vk_bot.py"), ("root/dashboard", "dashboard.py")):
        f = D(f"{proj}/{entry}")
        if os.path.isfile(f):
            rc, out = sh(["python3", "-m", "py_compile", f]) if not NOSYS else (0, "")
            if NOSYS:
                import py_compile
                try:
                    py_compile.compile(f, doraise=True, cfile=os.devnull)
                    rc = 0
                except Exception as e:
                    rc, out = 1, repr(e)
            step(f"/{proj}/{entry} компилируется", rc == 0, out[-150:] if rc else "")
    if not NOSYS:
        py = D("root/telegram_bot/venv/bin/python")
        if os.path.exists(py):
            rc, out = sh([py, "-c", "import telegram, httpx; print(telegram.__version__)"])
            step("venv бота: telegram импортируется", rc == 0, out.strip()[-80:])
        rc, out = sh(["/usr/bin/python3", "-c", "import fastapi, uvicorn"])
        step("dashboard: fastapi/uvicorn в системном Python", rc == 0, out.strip()[-120:])


# ── 5. адрес сервера ───────────────────────────────────────────────────────
def ip_refs(old_ip):
    """Где в коде/конфигах зашит старый IP (в обоих видах: 1.2.3.4 и 1-2-3-4.sslip.io)."""
    if not old_ip:
        return []
    pats = (old_ip, old_ip.replace(".", "-"))
    hits = []
    for base in ("root/telegram_bot", "root/vk_bot", "root/dashboard", "root/tg_userbot", "root/ai_ops",
                 "etc/nginx/sites-available"):
        for dp, dns, fns in os.walk(D(base)):
            dns[:] = [x for x in dns if x not in (".git", "venv", "__pycache__", "Data", "node_modules")]
            for f in fns:
                if not f.endswith((".py", ".sh", ".json", ".html", ".js", ".conf", ".txt", ".md")) and "nginx" not in dp:
                    continue
                p = os.path.join(dp, f)
                try:
                    txt = open(p, encoding="utf-8").read()
                except Exception:
                    continue
                n = sum(txt.count(x) for x in pats)
                if n:
                    hits.append((p, n))
    return hits


def fix_ip(old_ip, new_ip, hits):
    for p, _ in hits:
        if "/nginx/" in p:
            continue                     # nginx прямого входа переписывает setup_direct.py (и сертификат)
        txt = open(p, encoding="utf-8").read()
        txt = txt.replace(old_ip.replace(".", "-") + ".sslip.io", new_ip.replace(".", "-") + ".sslip.io")
        txt = txt.replace(old_ip, new_ip)
        open(p, "w", encoding="utf-8").write(txt)
        say(f"  ✏️  {p}")


# ── 6. запуск ──────────────────────────────────────────────────────────────
def start(m):
    say("\n== запуск")
    for u in START_ORDER:
        if u in m.get("enabled_units", []) or os.path.isfile(D("etc/systemd/system/" + u)):
            rc, out = sh(["systemctl", "restart", u], 120)
            step(f"▶️ {u}", rc == 0, out[-150:] if rc else "")
    rc, out = sh("systemctl start $(systemctl list-unit-files --type=timer --state=enabled --no-legend | awk '{print $1}')")
    say("  ⏱ таймеры запущены" if rc == 0 else "  ⚠️ таймеры: " + out[-150:])
    if NOSYS:
        return

    def ok_url(url, t=60):
        end = time.time() + t
        while time.time() < end:
            try:
                with urllib.request.urlopen(url, timeout=5) as r:
                    if r.status == 200:
                        return True
            except Exception:
                pass
            time.sleep(3)
        return False
    step("бот отвечает (/healthz)", ok_url("http://127.0.0.1:9102/healthz", 90))
    step("dashboard (/miniapp)", ok_url("http://127.0.0.1:8081/miniapp"))
    step("nginx :8080 → MiniApp", ok_url("http://127.0.0.1:8080/miniapp", 20))


def next_steps(m, old_ip, new_ip, started):
    ts = m.get("tailscale") or {}
    say("\n== что осталось сделать руками")
    n = 1
    if ts.get("hostname"):
        say(f"  {n}. Tailscale: в https://login.tailscale.com/admin/machines удалить СТАРУЮ машину «{ts['hostname']}»,")
        say(f"     потом здесь:  tailscale up --hostname={ts['hostname']}  &&  tailscale funnel --bg 8080")
        say(f"     адрес останется прежним: https://{ts.get('dns') or ts['hostname']} — BotFather и сторож не трогаем")
        n += 1
    say(f"  {n}. AdGuard VPN (через него ходят боты):  adguardvpn-cli login  (если не подхватил вход), потом")
    say("     systemctl restart adguardvpn united_bot vk_bot")
    n += 1
    if old_ip and new_ip and old_ip != new_ip:
        say(f"  {n}. Прямой вход в MiniApp (без Tailscale): python3 /root/setup_direct.py  (новый адрес {new_ip.replace('.', '-')}.sslip.io,")
        say("     сертификат и кнопки меню — сам)")
        n += 1
    if not started:
        say(f"  {n}. День переезда: на СТАРОМ  python3 /root/migrate_export.py --final,  перенести архив, здесь")
        say("     python3 /root/migrate_bootstrap.py <архив> --start")
        n += 1
    say(f"  {n}. ~/gitpush.sh — убедиться, что пуш на GitHub с нового сервера работает (ключи из .ssh перенесены)")


def main():
    ap = argparse.ArgumentParser(description="поднять всё на новом сервере из архива migrate_export.py")
    ap.add_argument("archive")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--start", action="store_true")
    ap.add_argument("--fix-ip", action="store_true", help="заменить старый IP на новый в коде (кроме nginx)")
    ap.add_argument("--keep-stage", action="store_true")
    a = ap.parse_args()
    say(f"== {VERSION}: {a.archive}")
    stage = tempfile.mkdtemp(prefix="migstage_", dir=D("root") if os.path.isdir(D("root")) else None)
    try:
        m, err = unpack(a.archive, stage)
        if not step("архив расшифрован", m is not None, err):
            return 1
        say(f"  со старого: {m.get('hostname')} / {m.get('ip')}, {m.get('created')}, файлов {len(m['files'])}"
            + (" · ФИНАЛЬНЫЙ (старый остановлен)" if m.get("final") else ""))
        bad = verify(stage, m)
        if not step("хэши всех файлов сходятся", not bad, f"битых: {len(bad)}: " + ", ".join(bad[:3]) if bad else ""):
            return 1
        preflight(m, a.archive)
        old_ip, new_ip = m.get("ip", ""), public_ip()
        say(f"  адрес: был {old_ip or '?'}, теперь {new_ip or '?'}")
        if a.check:
            hits = ip_refs(old_ip) if os.path.isdir(D("root/telegram_bot")) else []
            say("\n== --check: ничего не ставил" + (f"; старый IP уже встречается здесь в {len(hits)} файлах" if hits else ""))
            return 0 if all(_res) else 1
        if a.start and not m.get("final"):
            if os.environ.get("MIG_YES") != "1" and input(
                    "Архив НЕ финальный: старый сервер, возможно, ещё работает, и два бота будут мешать друг другу.\n"
                    "Старый точно остановлен? (да/нет) ").strip().lower() not in ("да", "y", "yes"):
                say("Отменено. Сделай на старом: python3 /root/migrate_export.py --final")
                return 1
        apt_install(m)
        backup = D("root/migrate_backup_" + time.strftime("%Y%m%d_%H%M%S"))
        place(stage, m, backup, old_ip, new_ip)
        git_repos(m)
        venvs(m)
        hits = ip_refs(old_ip) if old_ip and new_ip and old_ip != new_ip else []
        if hits:
            say(f"\n== старый IP {old_ip} в коде: " + ", ".join(f"{os.path.relpath(p, D(''))}×{n}" for p, n in hits[:8]))
            if a.fix_ip:
                fix_ip(old_ip, new_ip, hits)
            else:
                warn("не менял", "запусти с --fix-ip, чтобы заменить на " + new_ip)
        systemd(m, old_ip, new_ip)
        offline_checks(m)
        if a.start:
            start(m)
        next_steps(m, old_ip, new_ip, a.start)
        ok = all(_res)
        say(f"\n== итог: {sum(_res)}/{len(_res)} ок" + ("" if ok else " — есть ❌, смотри выше"))
        return 0 if ok else 1
    finally:
        if not a.keep_stage:
            shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
