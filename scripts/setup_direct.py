#!/usr/bin/env python3
"""setup_direct.py — прямой вход в MiniApp без Tailscale (для тех, у кого оператор режет *.ts.net).

Что делает (каждый шаг проверяется, при сбое — откат):
  1. адрес  https://45-15-252-19.sslip.io  (sslip.io просто превращает имя в IP сервера);
  2. бесплатный сертификат Let's Encrypt (certbot, автопродление уже встроено в certbot);
  3. nginx :443 на этом адресе → тот же dashboard (только MiniApp и его API);
  4. кнопка меню в Telegram у выбранных пользователей ведёт на новый адрес
     (по умолчанию — у всех, кроме владельца; у тебя остаётся Tailscale).

Запуск:   python3 /root/setup_direct.py            — всё
          python3 /root/setup_direct.py --check    — только проверки, ничего не меняет
          python3 /root/setup_direct.py --all      — новая кнопка и у владельца тоже
          python3 /root/setup_direct.py --undo     — вернуть как было (кнопки и nginx)
"""
import json
import os
import re
import subprocess
import sys
import time

if "proxychains" in os.environ.get("LD_PRELOAD", "") and not os.environ.get("_SD_RE"):
    env = dict(os.environ, _SD_RE="1")
    env.pop("LD_PRELOAD", None)
    os.execve(sys.executable, [sys.executable] + sys.argv, env)

OWNER = 507121583
TG = "/root/telegram_bot"
SOCKS = "127.0.0.1:1081"                       # AdGuard VPN: проверка «снаружи» и Telegram API
WEBROOT = "/var/www/letsencrypt"
SITE = "/etc/nginx/sites-available/miniapp-direct"
LINK = "/etc/nginx/sites-enabled/miniapp-direct"
STATE = "/root/.miniapp_direct.json"
ARGS = set(sys.argv[1:])
fails = 0


def say(s=""):
    print(s, flush=True)


def step(ok, title, detail=""):
    global fails
    say(("  ✅ " if ok else "  ❌ ") + title + (f" — {detail}" if detail else ""))
    if not ok:
        fails += 1
    return ok


def sh(cmd, t=60):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=t)
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "таймаут"


def stop(msg):
    say(f"\n❌ {msg}")
    sys.exit(1)


def public_ip():
    rc, out = sh("ip -4 route get 1.1.1.1")
    m = re.search(r"src (\d+\.\d+\.\d+\.\d+)", out)
    return m.group(1) if m else ""


def tg_api(method, payload):
    tok = open(f"{TG}/Data/bot_token.txt", encoding="utf-8").read().strip()
    data = json.dumps(payload).replace("'", "'\\''")
    rc, out = sh(f"curl -s -m 25 --socks5-hostname {SOCKS} -H 'Content-Type: application/json' "
                 f"-d '{data}' https://api.telegram.org/bot{tok}/{method}", 40)
    try:
        return json.loads(out)
    except Exception:
        return {"ok": False, "description": out[:200] or f"код {rc}"}


def users():
    try:
        d = json.load(open(f"{TG}/Data/users.json", encoding="utf-8"))
    except Exception:
        return []
    return [(int(k), (v or {}).get("name", k), (v or {}).get("chat_id") or int(k)) for k, v in d.items()]


def nginx_site(domain, ip):
    return f"""# miniapp-direct: прямой вход в MiniApp без Tailscale (setup_direct.py). Удалить: setup_direct.py --undo
server {{
    listen 80;                      # общий: остальные хосты по-прежнему уходят в default_server
    server_name {domain};
    location /.well-known/acme-challenge/ {{ root {WEBROOT}; }}
    location / {{ return 301 https://$host$request_uri; }}
}}
""" + ("" if not os.path.exists(f"/etc/letsencrypt/live/{domain}/fullchain.pem") else f"""
server {{
    listen {ip}:443 ssl http2;
    server_name {domain};
    ssl_certificate     /etc/letsencrypt/live/{domain}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/{domain}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 25m;

    location = /telegram-web-app.js {{
        alias /var/www/static/telegram-web-app.js;
        expires 7d;
        add_header Cache-Control "public";
    }}
    location /miniapp {{
        proxy_pass http://127.0.0.1:8081/miniapp;
        proxy_set_header Host $host;
    }}
    location /api/ {{
        proxy_pass http://127.0.0.1:8081/api/;
        proxy_set_header Host $host;
        proxy_read_timeout 120s;
    }}
    location /vkapp {{
        proxy_pass http://127.0.0.1:8081/vkapp;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }}
    # NP Runner shares the same authenticated origin; expose only its public runtime files.
    location = / {{
        root /var/www/nprunner;
        try_files /index.html =404;
        add_header Cache-Control "no-cache";
    }}
    location = /js/three.min.js {{
        root /var/www/nprunner;
        try_files $uri =404;
        add_header Cache-Control "no-cache";
    }}
    location = /js/progress.js {{
        root /var/www/nprunner;
        try_files $uri =404;
        add_header Cache-Control "no-cache";
    }}
    location / {{ return 404; }}
}}
""")


def write_site(domain, ip):
    old = open(SITE, encoding="utf-8").read() if os.path.exists(SITE) else None
    open(SITE, "w", encoding="utf-8").write(nginx_site(domain, ip))
    if not os.path.islink(LINK):
        os.symlink(SITE, LINK)
    rc, out = sh("nginx -t")
    if rc != 0:
        if old is None:
            os.remove(LINK)
            os.remove(SITE)
        else:
            open(SITE, "w", encoding="utf-8").write(old)
        step(False, "nginx -t", out[-300:])
        stop("Конфиг nginx не прошёл проверку — вернул как было, ничего не сломано.")
    rc, out = sh("systemctl reload nginx")
    return step(rc == 0, "nginx перечитал настройки", out[-200:])


def undo():
    say("== откат")
    st = json.load(open(STATE)) if os.path.exists(STATE) else {}
    for chat in st.get("buttons", []):
        r = tg_api("setChatMenuButton", {"chat_id": chat})          # без menu_button = как в BotFather
        step(r.get("ok"), f"кнопка меню у {chat} — как в BotFather", r.get("description", ""))
    for p in (LINK, SITE):
        if os.path.lexists(p):
            os.remove(p)
    rc, out = sh("nginx -t && systemctl reload nginx")
    step(rc == 0, "nginx без прямого входа", out[-200:])
    if os.path.exists(STATE):
        os.remove(STATE)
    say("Сертификат оставил (не мешает). Удалить: certbot delete")


if "--undo" in ARGS:
    undo()
    sys.exit(0)

ip = public_ip()
domain = ip.replace(".", "-") + ".sslip.io" if ip else ""
say(f"== прямой вход: https://{domain}/miniapp")

# ── 1. проверки ──
say("\n== проверки")
step(bool(ip) and not ip.startswith(("10.", "100.", "172.", "192.168.")), "публичный IP сервера", ip or "не нашёл")
rc, out = sh(f"getent hosts {domain}")
step(out.split()[:1] == [ip], f"{domain} указывает на сервер", out or "не резолвится")
rc, out = sh("ss -ltnp | grep -E ':(80|443) '")
# мешает только то, что слушает 443 на всех адресах или на нашем публичном IP;
# tailscaled на своём 100.x:443 не мешает — nginx встанет на {ip}:443
busy443 = [l for l in out.splitlines() if "nginx" not in l and
           re.search(r"(0\.0\.0\.0|\*|\[::\]|" + re.escape(ip) + r"):443\s", l)]
other443 = [l for l in out.splitlines() if ":443 " in l and "nginx" not in l and l not in busy443]
step(not busy443, f"порт 443 на {ip} свободен", busy443[0][:120] if busy443 else
     ("рядом tailscaled на своём адресе — не мешает" if other443 else ""))
rc, out = sh("command -v ufw && ufw status | head -3")
if "Status: active" in out and not re.search(r"\b(80|443)[/ ].*ALLOW", out):
    say("    ⚠️ ufw включён — откроет порты 80 и 443")
if fails:
    stop("Проверки не прошли — ничего не менял.")
if "--check" in ARGS:
    say("\n✅ проверки прошли (режим --check — ничего не менял)")
    sys.exit(0)

# ── 2. порт 80 для Let's Encrypt + доступность снаружи ──
say("\n== порт 80 для Let's Encrypt")
if "Status: active" in out:
    sh("ufw allow 80/tcp; ufw allow 443/tcp")
os.makedirs(f"{WEBROOT}/.well-known/acme-challenge", exist_ok=True)
probe = f"ping-{int(time.time())}"
open(f"{WEBROOT}/.well-known/acme-challenge/{probe}", "w").write("ok")
write_site(domain, ip)
rc, out = sh(f"curl -s -m 20 --socks5-hostname {SOCKS} http://{domain}/.well-known/acme-challenge/{probe}", 30)
os.remove(f"{WEBROOT}/.well-known/acme-challenge/{probe}")
if not step(out == "ok", "порт 80 открыт снаружи (проверка через VPN из-за рубежа)", out[:80] or f"код {rc}"):
    undo()
    stop("Снаружи сервер по порту 80 не виден — у хостера, скорее всего, закрыт порт. Откатил. Пришли вывод.")

# ── 3. сертификат ──
say("\n== сертификат Let's Encrypt")
rc, out = sh("command -v certbot")
if rc != 0:
    say("  ставлю certbot…")
    rc, out = sh("DEBIAN_FRONTEND=noninteractive apt-get install -y certbot", 300)
    if not step(rc == 0, "certbot установлен", out[-200:] if rc else ""):
        undo()
        stop("Не поставился certbot. Откатил.")
if not os.path.exists(f"/etc/letsencrypt/live/{domain}/fullchain.pem"):
    rc, out = sh(f"certbot certonly --webroot -w {WEBROOT} -d {domain} --agree-tos "
                 f"--register-unsafely-without-email -n --deploy-hook 'systemctl reload nginx'", 240)
    if not step(rc == 0, "сертификат выпущен", out.splitlines()[-1][:160] if out else ""):
        say("\n".join("    " + l for l in out.splitlines()[-8:]))
        undo()
        stop("Let's Encrypt не выдал сертификат. Откатил.")
else:
    step(True, "сертификат уже есть")
rc, out = sh("systemctl list-timers --all | grep -i certbot")
step(bool(out), "автопродление сертификата (таймер certbot)", out.split()[-1] if out else "нет таймера")

# ── 4. HTTPS ──
say("\n== HTTPS")
write_site(domain, ip)
time.sleep(1)
rc, out = sh(f"curl -s -o /dev/null -w '%{{http_code}} %{{time_total}}s' -m 15 --resolve {domain}:443:{ip} https://{domain}/miniapp")
ok1 = step(out.startswith("200"), "MiniApp по новому адресу (с сервера)", out)
rc, out = sh(f"curl -s -o /dev/null -w '%{{http_code}} %{{time_total}}s' -m 25 --socks5-hostname {SOCKS} https://{domain}/miniapp", 35)
ok2 = step(out.startswith("200"), "MiniApp по новому адресу снаружи (через VPN)", out)
rc, out = sh(f"curl -s -m 15 --resolve {domain}:443:{ip} https://{domain}/api/notes")
step("Доступ только" in out, "API без входа закрыт (как и раньше)", out[:80])
rc, out = sh(f"curl -s -o /dev/null -w '%{{http_code}}' -m 10 --resolve {domain}:443:{ip} https://{domain}/dash/")
step(out == "404", "панель /dash/ по новому адресу не открывается (только MiniApp)", out)
if not (ok1 and ok2):
    undo()
    stop("HTTPS по новому адресу не заработал. Откатил.")

# ── 5. кнопка меню ──
say("\n== кнопка «MiniApp» в Telegram")
url = f"https://{domain}/miniapp"
cur = tg_api("getChatMenuButton", {})
cur_url = ((cur.get("result") or {}).get("web_app") or {}).get("url", "")
title = ((cur.get("result") or {}).get("text")) or "Открыть"
say(f"  сейчас по умолчанию (BotFather): {cur_url or cur.get('result')} «{title}»")
done = []
for uid, name, chat in users():
    if uid == OWNER and "--all" not in ARGS:
        continue
    r = tg_api("setChatMenuButton", {"chat_id": chat, "menu_button": {"type": "web_app", "text": title, "web_app": {"url": url}}})
    chk = tg_api("getChatMenuButton", {"chat_id": chat})
    got = ((chk.get("result") or {}).get("web_app") or {}).get("url", "")
    if step(r.get("ok") and got == url, f"{name}: кнопка ведёт на прямой адрес", r.get("description", "")):
        done.append(chat)
json.dump({"domain": domain, "buttons": done}, open(STATE, "w"))

say(f"\n{'✅ готово' if not fails else '⚠️ готово с замечаниями'}: {url}")
say("Маме: закрыть MiniApp и открыть заново кнопкой меню внизу чата с ботом (не из старой ссылки).")
say("Вернуть как было: python3 /root/setup_direct.py --undo")
