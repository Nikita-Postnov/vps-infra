#!/usr/bin/env python3
"""vk_e2e.py — сквозная проверка Mini App в настоящем браузере (headless Chromium).

ТОЛЬКО ЧТЕНИЕ: кликает по вкладкам и вызывает API шима. Все НЕ-GET запросы
приложения к /api/* перехватываются и НЕ доходят до сервера (запись невозможна).

Режимы (одни и те же данные владельца):
  tg          — TG Android, эталон (initData в #tgWebAppData, как даёт Telegram)
  vk_android  — VK Android (мост window.AndroidBridge)
  vk_iphone   — VK iOS (мост window.webkit.messageHandlers)
  vk_web      — vk.com в браузере (приложение в iframe, мост через postMessage)
  vk_public   — VK Android через ПУБЛИЧНЫЙ адрес (Tailscale Funnel), если найден

Отделяет сеть от приложения: браузер ходит на 127.0.0.1, поэтому всё, что
падает здесь, — проблема приложения, а не твоей сети. Отдельный блок меряет
публичный адрес и внешние CDN.

Установка (один раз):
  apt-get install -y chromium && \\python3 -m venv /root/e2e && /root/e2e/bin/pip install -q playwright
Запуск:
  /root/e2e/bin/python /tmp/vk_e2e.py
Результаты: /tmp/vk_e2e/  (sheet.png — все экраны всех режимов, report.json)
"""
import base64
import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from e2e_reporting import RequestLog, api_tuple

os.environ.pop("LD_PRELOAD", None)  # proxychains не нужен: всё локально

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8081")
NGINX = os.environ.get("E2E_NGINX", "http://127.0.0.1:8080")
HTML_PATH = os.environ.get("E2E_HTML", "/root/dashboard/miniapp.html")
TOKEN_FILE = os.environ.get("E2E_TOKEN_FILE", "/root/telegram_bot/Data/bot_token.txt")
VKSEC_FILE = os.environ.get("E2E_VKSEC_FILE", "/root/telegram_bot/Data/vk_app_secret.txt")
OUT = os.environ.get("E2E_OUT", "/tmp/vk_e2e")
PUBLIC = os.environ.get("E2E_PUBLIC", "")  # иначе автоопределение из tailscale
OWNER_TG, OWNER_VK, APP_ID = 507121583, 508804553, 54698496

# Code deployment and concurrent manual/timer checks share this lock.
_run_lock = open(os.environ.get('E2E_LOCK', os.path.join(os.path.dirname(__file__), 'e2e-run.lock')), 'a')
try:
    fcntl.flock(_run_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print('E2E уже выполняется или обновляется. Повтори после завершения.')
    sys.exit(2)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("Нет playwright. Установка:\n  apt-get install -y chromium && \\python3 -m venv /root/e2e"
          " && /root/e2e/bin/pip install -q playwright\nЗапуск: /root/e2e/bin/python /tmp/vk_e2e.py")
    sys.exit(2)

TOKEN = open(TOKEN_FILE, encoding="utf-8").read().strip()
VKSEC = open(VKSEC_FILE, encoding="utf-8").read().strip()
os.makedirs(OUT, exist_ok=True)
for f in os.listdir(OUT):
    if f.endswith(".png"):
        os.unlink(os.path.join(OUT, f))

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
FAILS, WARNS, FAIL_DETAILS = [], [], []
REPORT = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "net": {}, "modes": {},
          "run_id": os.environ.get("E2E_RUN_ID", "")}


def ok(msg, info=""):
    print("  ✅ " + msg + (f"  [{info}]" if info else ""))


def warn(msg, info=""):
    WARNS.append(msg)
    print("  ⚠️  " + msg + (f"  [{info}]" if info else ""))


def fail(msg, info=""):
    FAILS.append(msg)
    if info:
        # Details are already printed in the private E2E log; include
        # their sanitized, bounded form in the JSON report too.
        safe = re.sub(
            r"(?i)(token|secret|tgauth|initdata|password)=([^\s&]+)",
            lambda match: match.group(1) + "=[HIDDEN]",
            str(info),
        )[:240]
        FAIL_DETAILS.append({"message": str(msg)[:120], "detail": safe})
    print("  ❌ " + msg + (f"  [{info}]" if info else ""))


def check(cond, msg, info=""):
    (ok if cond else fail)(msg, info)
    return cond


def http(url, headers=None, timeout=15):
    t = time.time()
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers), time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers or {}), time.time() - t
    except Exception as e:
        return 0, str(e).encode(), {}, time.time() - t


# ── подписи ─────────────────────────────────────────────────────────────────
def tg_init(uid=OWNER_TG):
    p = {"auth_date": str(int(time.time())), "query_id": "AAe2e", "chat_type": "sender",
         "user": json.dumps({"id": uid, "first_name": "E2E", "language_code": "ru"},
                            separators=(",", ":"), ensure_ascii=False)}
    cs = "\n".join(f"{k}={p[k]}" for k in sorted(p))
    sk = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    p["hash"] = hmac.new(sk, cs.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(p)


def vk_params(platform, uid=OWNER_VK):
    q = {"vk_access_token_settings": "", "vk_app_id": str(APP_ID),
         "vk_are_notifications_enabled": "0", "vk_is_app_user": "1", "vk_is_favorite": "0",
         "vk_language": "ru", "vk_platform": platform, "vk_ref": "other",
         "vk_ts": str(int(time.time())), "vk_user_id": str(uid)}
    s = base64.urlsafe_b64encode(hmac.new(
        VKSEC.encode(), urllib.parse.urlencode(sorted(q.items())).encode(),
        hashlib.sha256).digest()).decode().rstrip("=")
    return urllib.parse.urlencode(q) + "&sign=" + s


TG_THEME = {"bg_color": "#17212b", "text_color": "#f5f5f5", "hint_color": "#708499",
            "link_color": "#6ab3f3", "button_color": "#5288c1", "button_text_color": "#ffffff",
            "secondary_bg_color": "#232e3c", "header_bg_color": "#17212b",
            "section_bg_color": "#17212b", "destructive_text_color": "#ec3942"}

UA_ANDROID = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/128.0.0.0 Mobile Safari/537.36")
UA_IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Mobile/15E148")
MOBILE = dict(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
              device_scale_factor=1)

INIT_COMMON = r"""
window.__errs = [];
window.addEventListener('error', function (e) {
  window.__errs.push(String(e.message) + ' @' + String(e.filename || '').split('?')[0].split('/').pop() + ':' + e.lineno);
});
window.addEventListener('unhandledrejection', function (e) {
  var r = e.reason; window.__errs.push('unhandledrejection: ' + (r && (r.stack || r.message) || String(r)).slice(0, 200));
});
window.__bridge = [];
"""
INIT_ANDROID = INIT_COMMON + r"""
window.AndroidBridge = new Proxy({}, { get: function (t, k) {
  if (typeof k !== 'string') return undefined;
  return function (p) { var v; try { v = JSON.parse(p); } catch (e) { v = p; }
    window.__bridge.push([k, v, Math.round(performance.now())]); };
}});
"""
INIT_IOS = INIT_COMMON + r"""
window.webkit = { messageHandlers: new Proxy({}, { get: function (t, k) {
  if (typeof k !== 'string') return undefined;
  return { postMessage: function (p) { window.__bridge.push([k, p, Math.round(performance.now())]); } };
}})};
"""
# хост-страница «как vk.com»: другой origin (localhost ≠ 127.0.0.1), но тоже loopback —
# иначе Chromium режет iframe на 127.0.0.1 политикой Private Network Access
HOST_URL = None  # задаётся после выбора UI
HOST_HTML = r"""<!doctype html><html><head><meta charset="utf-8"></head>
<body style="margin:0;background:#19191a"><iframe id="f" src="__SRC__"
 style="border:0;width:100vw;height:100vh;display:block" allow="clipboard-write; microphone; geolocation"></iframe>
<script>window.__bridge=[];addEventListener('message',function(e){var d=e.data;
 if(d&&d.handler)window.__bridge.push([d.handler,d.params,Math.round(performance.now())]);});</script>
</body></html>"""

JS_VISIBLE = "e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden'"
# NPCore's compact navigation hides the entire .tabs grid until the user presses
# "☰ Разделы". Open that actual UI control before each tab lookup/click: after
# showTab() the application closes the menu again. Never bypass visibility by
# enumerating hidden tabs: user-hidden sections must remain inaccessible.
JS_REVEAL_TABS = """const menu = document.querySelector('.tabs');
  const toggle = document.getElementById('np-next-menu-button');
  if (menu && !vis(menu) && toggle && vis(toggle)) toggle.click();"""
JS_TABS = """() => { const vis = %s;
  %s
  return [...document.querySelectorAll('.tabs > .tab[data-tab]')].filter(vis)
    .map(e => [e.dataset.tab, (e.innerText || e.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 28)]); }""" % (JS_VISIBLE, JS_REVEAL_TABS)
JS_CLICK_TAB = """id => { const vis = %s;
  %s
  const t = [...document.querySelectorAll('.tabs > .tab[data-tab]')].find(e => e.dataset.tab === id && vis(e));
  if (!t) return false; try { t.scrollIntoView({block: 'nearest', inline: 'center'}); } catch (e) {}
  t.click(); return true; }""" % (JS_VISIBLE, JS_REVEAL_TABS)
JS_STATE = r"""() => { const vis = %s;
  const leaves = [...document.querySelectorAll('body *')].filter(e => e.childElementCount === 0 && vis(e));
  const lists = [...document.querySelectorAll('[id$="-list"]')].filter(vis)
      .map(e => ({id: e.id, n: e.childElementCount}));
  const stuck = leaves.filter(e => /^\s*Загрузка/.test(e.textContent || '')).length;
  const errTxt = leaves.map(e => (e.textContent || '').trim())
      .filter(t => /^[❌⚠️🔒\s]*(Доступ только администратору|Пароли только для владельца|Ошибка загрузки|Не удалось загрузить|Failed to fetch|HTTP [45]\d\d|Load failed)/.test(t))
      .map(t => t.slice(0, 90)).slice(0, 4);
  const imgs = [...document.images].filter(vis).filter(i => i.src && !i.src.startsWith('data:'));
  const broken = imgs.filter(i => i.complete && i.naturalWidth === 0).map(i => i.src.slice(0, 140));
  const authImgs = imgs.filter(i => /[?&]tgauth=/.test(i.src)).map(i => i.src);
  const hscroll = document.documentElement.scrollWidth > window.innerWidth + 2;
  return {lists, stuck, errTxt, imgs: imgs.length, broken, authImgs: authImgs.slice(0, 3), hscroll}; }""" % JS_VISIBLE
JS_ENV = r"""() => { const W = (window.Telegram && window.Telegram.WebApp) || {};
  return { sdk: !!(window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.version),
    initLen: (W.initData || '').length, initVK: /(^|&)vk_app_id=/.test(W.initData || ''),
    initTG: /(^|&)hash=/.test(W.initData || ''),
    uid: W.initDataUnsafe && W.initDataUnsafe.user && W.initDataUnsafe.user.id,
    platform: W.platform, isVK: !!window._isVK,
    clsVK: document.documentElement.classList.contains('is-vk'),
    shim: typeof window._vkSend === 'function',
    errs: window.__errs || [], bridge: window.__bridge || [] }; }"""
JS_SHIM_TEST = r"""async () => { const W = Telegram.WebApp, r = {};
  r.confirm_no  = await new Promise(res => W.showConfirm('E2E: подтверждение (отмена)', v => res(v)));
  r.confirm_yes = await new Promise(res => W.showConfirm('E2E: подтверждение (ок)', v => res(v)));
  r.popup = await new Promise(res => W.showPopup({title: 'E2E', message: 'Удалить?',
      buttons: [{id: 'del', type: 'destructive', text: 'Удалить'}, {type: 'cancel'}]}, v => res(v)));
  r.alert = await new Promise(res => W.showAlert('E2E: alert', () => res(true)));
  W.HapticFeedback.impactOccurred('medium');
  W.HapticFeedback.notificationOccurred('success');
  r.dl = await new Promise(res => W.downloadFile({url: location.origin + '/api/health', file_name: 'e2e.txt'},
      v => res(v)));
  return r; }"""


def launch(p):
    exe = os.environ.get("E2E_CHROME") or next(
        (x for x in ("/usr/lib/chromium/chromium", shutil.which("chromium") or "",
                     shutil.which("chromium-browser") or "", shutil.which("google-chrome") or "")
         if x and os.path.exists(x)), None)
    args = ["--disable-dev-shm-usage", "--disable-gpu", "--mute-audio",
            "--autoplay-policy=user-gesture-required",
            # только для стенда: iframe «vk.com» → 127.0.0.1 иначе ждёт разрешения Local Network
            # Access (Chromium 141+). На настоящем vk.com оба адреса публичные — там этого нет.
            "--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessSendPreflights,"
            "PrivateNetworkAccessRespectPreflightResults,BlockInsecurePrivateNetworkRequests"]
    errs = []
    for e in ([None, exe] if not exe else [exe, None]):
        try:
            return p.chromium.launch(executable_path=e, args=args) if e else p.chromium.launch(args=args)
        except Exception as ex:
            errs.append(f"{e or 'bundled'}: {str(ex).splitlines()[0]}")
    print("❌ Не удалось запустить Chromium:\n  " + "\n  ".join(errs))
    print("   Поставь: apt-get install -y chromium")
    sys.exit(2)


# ════════════════════════════════════════════════════════════════════════════
# 1. СЕТЬ / ДОСТАВКА (без браузера)
# ════════════════════════════════════════════════════════════════════════════
print("NPCORE_E2E_PHASE=network", flush=True)
print("1. Доставка и сеть (сервер)")
html_src = open(HTML_PATH, encoding="utf-8").read()
s, b, h, dt = http(BASE + "/api/health")
check(s == 200, "dashboard /api/health", f"{s}, {dt * 1000:.0f} мс")
s1, b1, _, dt1 = http(BASE + "/vkapp")
check(s1 == 200 and b"VK-SHIM v1" in b1, "dashboard /vkapp с шимом", f"{s1}, {len(b1) // 1024} КБ")
s2, b2, h2, dt2 = http(NGINX + "/vkapp", {"Accept-Encoding": "gzip"})
if s2 == 0:
    warn("nginx :8080 недоступен", b2.decode(errors="replace")[:80])
else:
    enc = h2.get("Content-Encoding", "") or h2.get("content-encoding", "")
    same = (b2 == b1) or (enc == "gzip" and __import__("gzip").decompress(b2) == b1)
    check(s2 == 200 and same, "nginx /vkapp отдаёт то же, что dashboard",
          f"{s2}, по сети {len(b2) // 1024} КБ{' gzip' if enc == 'gzip' else ' без gzip'}")
    if enc != "gzip" and len(b1) > 200_000:
        warn("nginx отдаёт страницу без gzip — на мобильной сети это лишние секунды",
             f"{len(b1) // 1024} КБ")
REPORT["net"]["page_kb"] = len(b1) // 1024

pub = PUBLIC
if not pub:
    try:
        out = subprocess.run(["tailscale", "funnel", "status"], capture_output=True, text=True,
                             timeout=10).stdout
        m = re.search(r"https://[\w.-]+\.ts\.net", out)
        pub = m.group(0) if m else ""
    except Exception:
        pub = ""
REPORT["net"]["public"] = pub
if pub:
    sp, bp, _, dtp = http(pub.rstrip("/") + "/vkapp", timeout=25)
    if sp == 200 and b"VK-SHIM v1" in bp:
        ok("публичный адрес /vkapp (Funnel) отдаёт страницу с шимом", f"{pub}, {dtp * 1000:.0f} мс")
    else:
        warn("публичный адрес /vkapp с самого сервера не открылся (может быть hairpin Funnel)",
             f"{sp} {bp[:60]!r}")
    sh, bh, _, dth = http(pub.rstrip("/") + "/api/health", timeout=25)
    (ok if sh == 200 else warn)("публичный /api/health", f"{sh}, {dth * 1000:.0f} мс")
else:
    warn("публичный адрес не найден (tailscale funnel status) — пропуск", "E2E_PUBLIC=https://… чтобы задать")

ext = sorted(set(re.findall(r"""(?:src|href)\s*=\s*["'](https?://[^"'\s]+)["']""", html_src)))
ext = [u for u in ext if not u.startswith((BASE, NGINX)) and not re.search(r"\.ts\.net", u)]
ext_res = [u for u in ext if re.search(r"\.(js|css)(\?|$)", u)]
REPORT["net"]["external"] = {}
for u in ext_res[:12]:
    se, be, _, dte = http(u, timeout=15)
    REPORT["net"]["external"][u] = se
    (ok if se == 200 else warn)(f"внешний ресурс {urllib.parse.urlparse(u).netloc}"
                                f"{urllib.parse.urlparse(u).path[:40]}", f"{se}, {dte * 1000:.0f} мс")
if ext_res:
    print("     (внешние CDN грузит телефон сам — если на телефоне они режутся, пострадает только то, что на них завязано)")

# Telegram SDK: страница грузит его по относительному пути — раздаёт его nginx или dashboard?
sdk_m = re.search(r"""<script[^>]*\bsrc=["']([^"']*telegram-web-app[^"']*)["']""", html_src, re.I)
sdk_src = sdk_m.group(1) if sdk_m else ""
UI = NGINX if s2 == 200 and same else BASE  # game root is served by nginx
if sdk_src and not sdk_src.startswith("http"):
    sdk_path = "/" + sdk_src.lstrip("/")
    sd, bd, _, _ = http(BASE + sdk_path)
    sn, bn, _, _ = http(NGINX + sdk_path)
    sdk_ok = lambda st_, b_: st_ == 200 and b"WebApp" in b_
    if sdk_ok(sd, bd):
        if not sdk_ok(sn, bn):
            UI = BASE
        ok("Telegram SDK раздаётся", f"{sdk_path} через dashboard")
    elif sdk_ok(sn, bn):
        UI = NGINX
        ok("Telegram SDK раздаётся", f"{sdk_path} через nginx (dashboard: {sd}) — браузер пойдёт через nginx, как Telegram")
    else:
        fail("Telegram SDK не раздаётся ни dashboard, ни nginx", f"{sdk_path}: {sd}/{sn}")
REPORT["net"]["ui_base"] = UI

# формат ссылки на скачивание из хранилища (для проверки «нативного» скачивания)
raw_param = (re.search(r"/api/storage/raw\?(\w+)=", html_src) or [None, "path"])[1]

# ════════════════════════════════════════════════════════════════════════════
# 2. БРАУЗЕР
# ════════════════════════════════════════════════════════════════════════════
TG_INIT = tg_init()
MODES = [
    dict(key="tg", title="TG Android (эталон)", kind="tg", ctx=dict(user_agent=UA_ANDROID, **MOBILE),
         init=INIT_COMMON,
         url=UI + "/miniapp#" + urllib.parse.urlencode({
             "tgWebAppData": TG_INIT, "tgWebAppVersion": "8.0", "tgWebAppPlatform": "android",
             "tgWebAppThemeParams": json.dumps(TG_THEME, separators=(",", ":"))})),
    dict(key="vk_android", title="VK Android", kind="vk", plat="mobile_android",
         ctx=dict(user_agent=UA_ANDROID, **MOBILE), init=INIT_ANDROID),
    dict(key="vk_iphone", title="VK iPhone", kind="vk", plat="mobile_iphone",
         ctx=dict(user_agent=UA_IPHONE, **MOBILE), init=INIT_IOS),
    dict(key="vk_web", title="VK в браузере (iframe)", kind="vk", plat="desktop_web", iframe=True,
         ctx=dict(viewport={"width": 1280, "height": 800}, device_scale_factor=1), init=INIT_COMMON),
]
for m in MODES:
    if m["kind"] == "vk":
        m["vkq"] = vk_params(m["plat"])
        m["url"] = UI + "/vkapp?" + m["vkq"]
if pub:
    MODES.append(dict(key="vk_public", title="VK Android через публичный адрес", kind="vk",
                      plat="mobile_android", ctx=dict(user_agent=UA_ANDROID, **MOBILE),
                      init=INIT_ANDROID, public=True, tabs=False))
    MODES[-1]["vkq"] = vk_params("mobile_android")
    MODES[-1]["url"] = pub.rstrip("/") + "/vkapp?" + MODES[-1]["vkq"]

HOST_URL = "http://localhost:%s/__e2e_vk_host" % (urllib.parse.urlparse(UI).port or 80)
APP_HOSTS = {urllib.parse.urlparse(BASE).netloc, urllib.parse.urlparse(NGINX).netloc}
if pub:
    APP_HOSTS.add(urllib.parse.urlparse(pub).netloc)


def run_mode(p_browser, m):
    key = m["key"]
    print(f"\n2.{MODES.index(m) + 1} Режим: {m['title']}")
    st = dict(api=[], writes_blocked=[], ext_failed=[], app_failed=[], console=[], pageerr=[],
              dialogs=[], plan=[], popups=[], downloads=[], hdr=None, inflight={}, t0=time.time(),
              phase="Загрузка", requests=RequestLog(), runner_launch_mocked=False)
    R = dict(title=m["title"], tabs=[], ok=True)
    ctx = p_browser.new_context(color_scheme="dark", locale="ru-RU",
                                timezone_id="Europe/Moscow", **m["ctx"])
    ctx.add_init_script(m["init"])

    def on_route(route):
        rq = route.request
        u = urllib.parse.urlparse(rq.url)
        if u.path == "/api/nprunner/v2/session" and rq.method == "POST":
            # Session creation writes to the real player's database. Keep it blocked;
            # let the game load as a fresh guest and verify the actual 401 contract.
            st["runner_launch_mocked"] = st.get("phase") or "Игра"
            st["writes_blocked"].append(f"{rq.method} {u.path}")
            return route.fulfill(status=200, content_type="application/json",
                                 body='{"ok":true,"e2e_blocked":true}')
        if u.path == "/api/memes/online/feed" and rq.method == "POST":
            #НП: Поиск мемов через POST записывает историю показов; E2E не должен менять её.
            #НП: Подменяем только этот запрос корректной выдачей без загрузки медиа извне.
            st["writes_blocked"].append(f"{rq.method} {u.path}")
            return route.fulfill(
                status=200, content_type="application/json",
                headers={"Cache-Control": "no-store"},
                body=json.dumps({
                    "ok": True,
                    "items": [{
                        "id": "e2e-meme-00000001",
                        "kind": "image",
                        "title": "E2E: проверочный мем",
                        "url": "https://example.invalid/e2e-meme",
                        "source": "https://example.invalid/e2e-meme",
                    }],
                    "page": 1,
                    "exhausted": True,
                }, ensure_ascii=False),
            )
        if "/restart/" in u.path or (rq.method not in ("GET", "HEAD", "OPTIONS") and u.path.startswith("/api/")):
            st["writes_blocked"].append(f"{rq.method} {u.path}")
            return route.fulfill(status=200, content_type="application/json",
                                 body='{"ok":true,"e2e_blocked":true}')
        return route.continue_()

    for host in APP_HOSTS:
        ctx.route(re.compile(r"^https?://" + re.escape(host) + r"/.*"), on_route)
    if m.get("iframe"):
        ctx.route(HOST_URL, lambda r: r.fulfill(
            status=200, content_type="text/html", body=HOST_HTML.replace("__SRC__", m["url"])))

    def is_app(url):
        return urllib.parse.urlparse(url).netloc in APP_HOSTS

    def on_req(rq):
        if is_app(rq.url):
            st["inflight"][id(rq)] = time.time()
            if urllib.parse.urlparse(rq.url).path.startswith("/api/"):
                st["requests"].start(id(rq), rq.method, rq.url, st["phase"], time.time())
            if "/api/" in rq.url and st["hdr"] is None:
                h = rq.headers.get("x-telegram-init-data")
                if h:
                    st["hdr"] = h

    def on_done(rq, failed=False):
        t = st["inflight"].pop(id(rq), None)
        if failed:
            err = (rq.failure or "")
            if is_app(rq.url):
                if "e2e_blocked" not in err and "ERR_ABORTED" not in err:
                    st["app_failed"].append(f"{urllib.parse.urlparse(rq.url).path} {err}")
                    st["requests"].finish(id(rq), 0, time.time())
                else:
                    st["requests"].discard(id(rq))
            else:
                st["ext_failed"].append(f"{urllib.parse.urlparse(rq.url).netloc} {err}")
            return
        if is_app(rq.url) and "/api/" in rq.url:
            payload = None
            try:
                resp = rq.response()
                code = resp.status if resp else 0
                if (code >= 400 and (urllib.parse.urlparse(rq.url).path.startswith('/api/memes/online/')
                                        or urllib.parse.urlparse(rq.url).path == '/api/nprunner/v2/state')
                        and 'application/json' in resp.headers.get('content-type', '')):
                    try:
                        payload = resp.json()
                    except Exception:
                        pass
            except Exception:
                code = 0
            st["api"].append((rq.method, urllib.parse.urlparse(rq.url).path, code,
                              int((time.time() - t) * 1000) if t else -1))
            record = st["requests"].finish(id(rq), code, time.time(), payload)
            if (record and record["phase"] == st.get("runner_launch_mocked") and record["method"] == "GET"
                    and record["path"] == "/api/nprunner/v2/state" and code == 401
                    and isinstance(payload, dict) and payload.get("detail") == "not_signed_in"):
                record["expected"] = True

    ctx.on("request", on_req)
    ctx.on("requestfinished", lambda rq: on_done(rq))
    ctx.on("requestfailed", lambda rq: on_done(rq, True))

    page = ctx.new_page()
    page.on("console", lambda c: st["console"].append(c.text[:200]) if c.type == "error" else None)
    page.on("pageerror", lambda e: st["pageerr"].append(str(e)[:200]))

    def on_dialog(d):
        act = st["plan"].pop(0) if st["plan"] else "dismiss"
        st["dialogs"].append({"type": d.type, "msg": d.message[:80], "act": act})
        try:
            d.accept() if act == "accept" else d.dismiss()
        except Exception:
            pass

    page.on("dialog", on_dialog)
    page.on("download", lambda d: st["downloads"].append(d.suggested_filename))

    def on_popup(pg):
        st["popups"].append(pg.url[:120])
        try:
            pg.close()
        except Exception:
            pass

    ctx.on("page", lambda pg: on_popup(pg) if pg is not page else None)

    def wait_idle(max_s=8.0, quiet=0.7):
        t_end = time.time() + max_s
        quiet_since = None
        while time.time() < t_end:
            page.wait_for_timeout(100)
            if not st["inflight"]:
                quiet_since = quiet_since or time.time()
                if time.time() - quiet_since >= quiet:
                    return True
            else:
                quiet_since = None
        return False

    def app_frame():
        if not m.get("iframe"):
            return page.main_frame
        for _ in range(150):
            for f in page.frames:
                if "/vkapp" in f.url:
                    return f
            page.wait_for_timeout(100)
        return None

    # ── загрузка ──
    t0 = time.time()
    try:
        page.goto(HOST_URL if m.get("iframe") else m["url"], wait_until="domcontentloaded",
                  timeout=45000)
    except Exception as e:
        fail(f"{key}: страница не открылась", str(e).splitlines()[0][:120])
        ctx.close()
        R["ok"] = False
        return R
    fr = app_frame()
    if not fr:
        fail(f"{key}: iframe приложения не появился")
        ctx.close()
        R["ok"] = False
        return R
    try:
        fr.wait_for_selector(".tab", state="attached", timeout=25000)
        t_ui = time.time() - t0
    except Exception:
        page.screenshot(path=f"{OUT}/{key}_00_fail.png")
        fail(f"{key}: интерфейс не появился за 25 с (белый экран?)",
             "; ".join((st["pageerr"] + st["console"])[:3])[:200])
        ctx.close()
        R["ok"] = False
        return R
    idle = wait_idle(12)
    t_idle = time.time() - t0
    R["t_ui"], R["t_idle"] = round(t_ui, 2), round(t_idle, 2)
    env = fr.evaluate(JS_ENV)
    bridge_win = page.main_frame if m.get("iframe") else fr
    bridge = bridge_win.evaluate("() => window.__bridge || []")
    R["env"] = {k: env[k] for k in ("initLen", "initVK", "initTG", "uid", "platform", "isVK", "clsVK")}
    (ok if t_ui < 5 else warn)(f"интерфейс появился за {t_ui:.1f} с, всё догрузилось за {t_idle:.1f} с",
                               "локально, без твоей сети" if not m.get("public") else "через публичный адрес")
    if not idle:
        warn("фоновые запросы не затихли за 12 с (поллинг/стрим?)", ", ".join(
            urllib.parse.urlparse(str(x)).path for x in list(st["inflight"])[:3]))

    if m["kind"] == "tg":
        check(env["sdk"], "Telegram SDK загрузился на странице")
        check(env["initTG"] and env["initLen"] > 0, "Telegram SDK прочитал initData из #tgWebAppData")
        check(not env["isVK"] and not env["shim"] and not env["clsVK"], "шим в TG НЕ активировался")
        check(env["uid"] == OWNER_TG, "uid владельца", str(env["uid"]))
        check(bool(st["hdr"]) and "hash=" in (st["hdr"] or ""), "запросы /api идут с TG-подписью")
    else:
        check(env["isVK"] and env["clsVK"] and env["initVK"], "шим активен, initData = VK-параметры")
        check(env["uid"] == OWNER_TG, "uid → владелец TG", str(env["uid"]))
        exp_pl = {"mobile_android": "android", "mobile_iphone": "ios"}.get(m["plat"], "weba")
        check(env["platform"] == exp_pl, "tg.platform", f"{env['platform']} (ждём {exp_pl})")
        check(bool(st["hdr"]) and "vk_app_id=" in (st["hdr"] or "") and "sign=" in (st["hdr"] or ""),
              "запросы /api идут с VK-подписью")
        names = [b_[0] for b_ in bridge]
        if check("VKWebAppInit" in names, "VKWebAppInit ушёл в мост VK (иначе белый сплэш)",
                 f"через {bridge[names.index('VKWebAppInit')][2]} мс" if "VKWebAppInit" in names else "не ушёл"):
            pass
    # API failures are collected after all phases: a slow response can arrive later.
    bad_api = st["requests"].failures().get("Загрузка", [])
    if not bad_api:
        ok("все /api при загрузке ответили успешно", f"{len(st['api'])} запросов")
    errs0 = env["errs"] + st["pageerr"]
    if not check(not errs0, "нет JS-ошибок при загрузке", "; ".join(errs0[:3])[:240]):
        R["ok"] = False
    if st["app_failed"]:
        fail("сетевые сбои запросов к серверу приложения", "; ".join(st["app_failed"][:3]))

    # ── вкладки ──
    tabs = fr.evaluate(JS_TABS) if m.get("tabs", True) else []
    # The game navigates away from MiniApp, so run it only after every other
    # section and native bridge probe. Identify tabs by stable ID, never index.
    game = next((tab for tab in tabs if tab[0] == "game"), None)
    tabs = [tab for tab in tabs if tab[0] != "game"] + ([game] if game else [])
    R["tab_labels"] = [label for _, label in tabs]
    if m.get("tabs", True) and not tabs:
        # A rendered shell with zero accessible tabs is NOT a successful E2E run.
        # Report structural metadata only, never authentication parameters.
        nav = fr.evaluate("""() => ({
          tab_nodes: document.querySelectorAll('.tabs .tab').length,
          menu_button: !!document.getElementById('np-next-menu-button'),
          menu_expanded: document.getElementById('np-next-menu-button')?.getAttribute('aria-expanded'),
          compact: document.body.classList.contains('np-next-compact')
        })""")
        fail(f"{key}: вкладки MiniApp недоступны после открытия меню", str(nav)[:160])
        R["ok"] = False
    def test_tab(i, ident, label):
        print(f"NPCORE_E2E_PHASE=mode-{MODES.index(m)+1}-tab-{i+1}", flush=True)
        e0 = len(fr.evaluate("() => window.__errs || []"))
        pageerr0 = len(st["pageerr"])
        st["phase"] = label
        st["console"].clear()
        clicked = fr.evaluate(JS_CLICK_TAB, ident)
        runner_ready = False
        if clicked and ident == "game":
            try:
                fr.wait_for_function("""() => location.pathname === '/' &&
                    !!window.NPRProgress && document.querySelector('#pbtn')?.getClientRects().length &&
                    document.querySelector('#runner-sync-status')?.textContent.includes('Гостевой режим')""",
                    timeout=15000)
                runner_ready = True
            except Exception:
                pass
        elif clicked:
            clicked = fr.evaluate("id => document.body.dataset.npView === id", ident)
        quiet = wait_idle(10)
        page.wait_for_timeout(350)
        s_ = fr.evaluate(JS_STATE)
        errs_now = fr.evaluate("() => window.__errs || []")
        new_errs = errs_now[(0 if ident == "game" else e0):] + st["pageerr"][pageerr0:]
        records = st["requests"].for_phase(label)
        api = [api_tuple(record) for record in records]
        bad = st["requests"].failures().get(label, [])
        shot = f"{OUT}/{key}_{i:02d}.png"
        try:
            page.screenshot(path=shot)
        except Exception:
            shot = ""
        t = dict(label=label, api=[list(x) for x in api], bad_api=bad, errs=new_errs[:5],
                 lists=s_["lists"], stuck=s_["stuck"], errTxt=s_["errTxt"], imgs=s_["imgs"],
                 broken=s_["broken"], authImgs=s_["authImgs"], hscroll=s_["hscroll"],
                 quiet=quiet, shot=shot, clicked=clicked)
        R["tabs"].append(t)
        probs = []
        if not clicked:
            probs.append("не кликнулась")
        if ident == "game":
            guest_denied = any(r.get("expected") for r in st["requests"].for_phase(label))
            R["runner_guest_check"] = bool(st["runner_launch_mocked"] and runner_ready and guest_denied)
            if not R["runner_guest_check"]:
                probs.append("игра: не подтверждены запуск без записи и отказ гостю 401")
        if bad:
            print("   API: " + ", ".join(bad[:3]))
        if new_errs:
            probs.append("JS: " + new_errs[0][:100])
        if s_["stuck"]:
            probs.append("залипло «Загрузка…»")
        if s_["errTxt"]:
            probs.append("на экране: " + s_["errTxt"][0])
        if s_["broken"]:
            probs.append(f"битых картинок {len(s_['broken'])}")
        if "Мемы" in label and not fr.evaluate(
                "() => !!document.querySelector('#memes-gallery .meme-card')"):
            probs.append("тестовая карточка мемов не отобразилась")
        mark = "❌" if probs or bad else "✅"
        if probs:
            FAILS.append(f"{key}/{label}: {'; '.join(probs)}")
            R["ok"] = False
        lst = ",".join(f"{x['id'].replace('-list', '')}={x['n']}" for x in s_["lists"][:3])
        ms = [x[3] for x in api if x[3] >= 0]
        print(f"   {mark} {label:<28} api {len(api):>2}"
              f"{f' (медиана {int(statistics.median(ms))} мс)' if ms else '':<20}"
              f"{('  ' + lst) if lst else ''}{('  ⟶ ' + '; '.join(probs)) if probs else ''}")

    if m.get("tabs", True):
        print(f"   вкладок: {len(tabs)}")
        for i, (ident, label) in enumerate(tabs):
            if ident != "game":
                test_tab(i, ident, label)

    st["phase"] = "Проверка шима и файлов"
    # ── API шима (только VK) ──
    if m["kind"] == "vk" and not m.get("public"):
        st["plan"] = ["dismiss", "accept", "accept", "accept"]
        st["dialogs"].clear()
        print(f"NPCORE_E2E_PHASE=mode-{MODES.index(m)+1}-shim", flush=True)
        b_before = len(bridge_win.evaluate("() => window.__bridge || []"))
        try:
            r = fr.evaluate(JS_SHIM_TEST)
        except Exception as e:
            r = {"error": str(e)[:200]}
        page.wait_for_timeout(600)
        br = bridge_win.evaluate("() => window.__bridge || []")[b_before:]
        names = [x[0] for x in br]
        R["shim"] = dict(result=r, dialogs=list(st["dialogs"]), bridge=br[:10])
        types = [d["type"] for d in st["dialogs"]]
        check(r.get("confirm_no") is False and r.get("confirm_yes") is True,
              "showConfirm → системный confirm, «Отмена»=false / «ОК»=true",
              f"{r.get('confirm_no')}/{r.get('confirm_yes')}")
        check(r.get("popup") == "del", "showPopup (удаление) → id кнопки", str(r.get("popup")))
        check(r.get("alert") is True and types[:4] == ["confirm", "confirm", "confirm", "alert"],
              "showAlert + реальные диалоги браузера", ",".join(types))
        check("VKWebAppTapticImpactOccurred" in names and "VKWebAppTapticNotificationOccurred" in names,
              "вибро → VKWebAppTaptic*", ",".join(n for n in names if "Taptic" in n) or "нет")
        if m["plat"].startswith("mobile_"):
            dl = [x for x in br if x[0] == "VKWebAppDownloadFile"]
            check(bool(dl) and dl[0][1].get("url", "").endswith("/api/health"),
                  "downloadFile → VKWebAppDownloadFile с URL", (dl[0][1].get("filename") if dl else "нет"))
        else:
            check(bool(st["downloads"] or st["popups"]), "downloadFile в браузере → скачивание/новая вкладка",
                  (st["downloads"] or st["popups"] or ["ничего"])[0])

    # ── «нативное» скачивание: VK качает файл сам, БЕЗ наших заголовков ──
    if m["kind"] == "vk" and not m.get("public") and m["plat"] == "mobile_android":
        hdr = {"X-Telegram-Init-Data": m["vkq"]}
        sl, bl, _, _ = http(BASE + "/api/storage/list", hdr)
        target = None
        try:
            data = json.loads(bl)
            items = data if isinstance(data, list) else next(
                (data[k] for k in ("items", "files", "entries", "children", "list") if isinstance(data.get(k), list)), [])
            for it in items:
                if isinstance(it, dict) and not (it.get("is_dir") or it.get("dir") or it.get("isDir")
                                                 or it.get("type") in ("dir", "folder", "directory")):
                    target = it.get("path") or it.get("name")
                    break
        except Exception:
            pass
        if sl == 200 and target:
            u = f"{BASE}/api/storage/raw?{raw_param}={urllib.parse.quote(target)}&tgauth={urllib.parse.quote(m['vkq'])}"
            sr, br_, _, _ = http(u)
            check(sr == 200 and len(br_) > 0, "файл из хранилища качается по ссылке с VK-подписью без заголовков",
                  f"{target} → {sr}, {len(br_)} Б")
            s403, _, _, _ = http(u.split("&tgauth=")[0])
            check(s403 == 403, "та же ссылка без подписи → 403", str(s403))
        else:
            warn("хранилище пустое/формат не распознан — нативное скачивание проверено только через /api/health",
                 f"list→{sl}")
        imgs = [x for t in R["tabs"] for x in t["authImgs"]]
        if imgs:
            si, bi, _, _ = http(imgs[0])
            check(si == 200 and len(bi) > 0, "вложение-картинка по tgauth без заголовков (как в <img>)",
                  f"{si}, {len(bi)} Б")

    if game:
        test_tab(len(tabs)-1, *game)
    if st["writes_blocked"]:
        print(f"   ℹ️  перехвачено запросов на запись (до сервера НЕ дошли): {len(st['writes_blocked'])} — "
              + ", ".join(sorted(set(st["writes_blocked"]))[:5]))
    if st["ext_failed"]:
        print("   ℹ️  внешние ресурсы не загрузились с сервера (это сеть сервера, не приложение): "
              + ", ".join(sorted(set(st["ext_failed"]))[:4]))
    R["writes_blocked"] = st["writes_blocked"]
    R["ext_failed"] = st["ext_failed"]
    wait_idle(10)
    st["requests"].expire_pending(time.time())
    for tab in R["tabs"]:
        records = st["requests"].for_phase(tab["label"])
        tab["api"] = [list(api_tuple(record)) for record in records]
        tab["bad_api"] = st["requests"].failures().get(tab["label"], [])
    R["api_details"] = st["requests"].records
    R["api_ms"] = [record["ms"] for record in st["requests"].records]
    for phase, errors in st["requests"].failures().items():
        fail(f"{key}/{phase}: API: " + "; ".join(errors[:5]))
        R["ok"] = False
    ctx.close()
    return R


print("NPCORE_E2E_PHASE=browser-launch", flush=True)
with sync_playwright() as p:
    br = launch(p)
    print(f"\nChromium {br.version}")
    for m in MODES:
        print(f"NPCORE_E2E_PHASE=mode-{MODES.index(m)+1}-start", flush=True)
        try:
            REPORT["modes"][m["key"]] = run_mode(br, m)
        except Exception as e:
            fail(f"{m['key']}: сбой прогона", str(e).splitlines()[0][:200])
    print("NPCORE_E2E_PHASE=parity", flush=True)
    br.close()

    # ════════════════════════════════════════════════════════════════════════
    # 3. ПАРИТЕТ TG ↔ VK
    # ════════════════════════════════════════════════════════════════════════
    print("\n3. Паритет с TG")
    norm = lambda labels: [re.sub(r"\s+\d+$", "", x) for x in labels]
    tg = REPORT["modes"].get("tg")
    if tg and tg.get("tab_labels"):
        for k in ("vk_android", "vk_iphone", "vk_web"):
            vk = REPORT["modes"].get(k)
            if not vk or not vk.get("tab_labels"):
                fail(f"{k}: нет данных для сравнения")
                continue
            nt, nv = norm(tg["tab_labels"]), norm(vk["tab_labels"])
            check(nv == nt, f"{k}: тот же набор вкладок",
                  f"{len(nv)} vs {len(nt)}" + ("" if nv == nt else
                     f"; нет в VK: {sorted(set(nt) - set(nv))}; лишние: {sorted(set(nv) - set(nt))}"))
            if k == "vk_web":
                continue  # другой размер экрана — счётчики элементов не сравниваем
            diffs = []
            for tt, vt in zip(tg["tabs"], vk["tabs"]):
                a = {x["id"]: x["n"] for x in tt["lists"]}
                b_ = {x["id"]: x["n"] for x in vt["lists"]}
                if a != b_:
                    diffs.append(f"{tt['label']}: TG {a} / VK {b_}")
                sa = sorted({(x[1], x[2]) for x in tt["api"]})
                sb = sorted({(x[1], x[2]) for x in vt["api"]})
                only_vk_bad = [x for x in sb if x[1] >= 400 and x not in sa]
                if only_vk_bad:
                    diffs.append(f"{tt['label']}: только в VK ошибки {only_vk_bad}")
            check(not diffs, f"{k}: во всех вкладках те же данные, что в TG",
                  "; ".join(diffs[:4])[:400])
            both_bad = [f"{t['label']}" for t in tg["tabs"] if t["bad_api"]]
            if both_bad:
                warn("ошибки API есть и в TG (общая проблема, не VK)", ", ".join(both_bad))
    else:
        fail("эталонный TG-прогон не удался — сравнивать не с чем")

    # Nightly checks retain individual screenshots, but do not launch a second
    # browser for optional presentation work inside the test deadline.
    if os.environ.get("E2E_SKIP_SHEET") != "1":
        print("NPCORE_E2E_PHASE=sheet", flush=True)
        # ── сводный скриншот ──
        try:
            rows = []
            for k, R in REPORT["modes"].items():
                cells = []
                for t in R.get("tabs", []):
                    if t.get("shot") and os.path.exists(t["shot"]):
                        d = base64.b64encode(open(t["shot"], "rb").read()).decode()
                        cells.append(f'<td><div class="l">{t["label"]}</div><img src="data:image/png;base64,{d}"></td>')
                if cells:
                    rows.append(f'<tr><th>{R["title"]}</th>{"".join(cells)}</tr>')
            if rows:
                br2 = launch(p)
                pg = br2.new_page(viewport={"width": 1600, "height": 900})
                pg.set_content('<html><body style="margin:0;background:#0b0b12;color:#ddd;font:12px sans-serif">'
                               '<style>td{vertical-align:top;padding:4px}th{writing-mode:vertical-rl;'
                               'transform:rotate(180deg);padding:6px;font-size:14px;color:#9cf}'
                               'img{width:160px;display:block;border:1px solid #333}'
                               '.l{height:16px;overflow:hidden;white-space:nowrap;width:160px}</style>'
                               f'<table>{"".join(rows)}</table></body></html>')
                pg.wait_for_timeout(300)
                pg.screenshot(path=f"{OUT}/sheet.png", full_page=True)
                br2.close()
        except Exception as e:
            print("   (сводный скриншот не собран:", str(e).splitlines()[0][:100], ")")

    else:
        print("   (ночной прогон: сводный скриншот пропущен; отдельные снимки сохранены)")

# ════════════════════════════════════════════════════════════════════════════
print("NPCORE_E2E_PHASE=report", flush=True)
REPORT["fails"], REPORT["warns"] = FAILS, WARNS
REPORT["fail_details"] = FAIL_DETAILS
json.dump(REPORT, open(f"{OUT}/report.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
print("\n" + "═" * 60)
loc = [REPORT["modes"][k].get("t_idle") for k in ("tg", "vk_android") if k in REPORT["modes"]]
if loc and all(loc):
    print(f"Эталон скорости (сервер, без сети): TG {loc[0]} с, VK {loc[-1]} с до полной загрузки.")
    print("Если на телефоне заметно дольше или «висит» — это сеть/VPN телефона, а не приложение.")
print(f"ИТОГ: {'✅ всё зелёное' if not FAILS else f'❌ провалов: {len(FAILS)}'}"
      f"{f', предупреждений: {len(WARNS)}' if WARNS else ''}")
for f_ in FAILS[:15]:
    print("   ❌ " + f_)
if os.environ.get("E2E_SKIP_SHEET") == "1":
    print(f"Отдельные скриншоты: {OUT}/   Отчёт: {OUT}/report.json")
else:
    print(f"Скриншоты: {OUT}/sheet.png   Отчёт: {OUT}/report.json")
sys.exit(1 if FAILS else 0)
