"""
dashboard.py — FastAPI мини-дашборд для мониторинга VPS.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
import calendar
from datetime import datetime, timezone, timedelta
from pathlib import Path
import logging
import shutil
import httpx
log = logging.getLogger("dashboard")

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI()

def _gate_uid_ok(uid) -> bool:
    """Пускать ли uid в MiniApp. Пока предохранитель изоляции
    (_USERS_ISOLATION_READY) не готов — только owner + legacy guest."""
    try:
        u = int(uid)
    except Exception:
        return False
    if u == _ADMIN_USER_ID:
        return True
    try:
        import json as _j
        d = _j.loads(open("/root/telegram_bot/Data/users.json", encoding="utf-8").read())
    except Exception:
        d = {}
    if str(u) not in d:
        return False
    _ISO = globals().get("_USERS_ISOLATION_READY", False)
    if not _ISO:
        return u == 993665110
    return True


# ISOLATION v2: кто делает запрос — для помощников, которые раньше жёстко подставляли владельца.
import contextvars as _iso_cv
_REQ_UID = _iso_cv.ContextVar("req_uid", default=None)


def _cur_uid() -> int:
    v = _REQ_UID.get()
    try:
        return int(v) if v is not None else _ADMIN_USER_ID
    except Exception:
        return _ADMIN_USER_ID


# Служебное (сервер, бот, AI-Ops, пользователи, синхронизация с десктопа) — только владельцу.
_OWNER_ONLY_PREFIXES = ("/restart/", "/api/system", "/api/aiops", "/api/guests", "/api/users",
                        "/api/monitor", "/api/sysnotify", "/api/doctor", "/api/qa_cache_clear",
                        "/api/prometheus", "/api/metrics", "/api/sync/", "/api/dev/")


@app.middleware("http")
async def _admin_gate(request, call_next):
    """Глобальный барьер: все /api/* кроме явно открытых требуют валидный
    Telegram initData владельца. Закрывает MiniApp ото всех, кроме админа."""
    from fastapi.responses import JSONResponse
    path = request.url.path
    # Открытые пути (игра NP Runner и т.п. — им initData взять неоткуда):
    _OPEN_PREFIXES = ("/api/achievements", "/api/leaderboard", "/api/health",
                      "/api/nprunner/", "/api/demo/shop")      # WATCHDEMO v1: тестовый товар
    needs_auth = (
        path.startswith("/api/") or path.startswith("/restart/")
    ) and not path.startswith(_OPEN_PREFIXES)
    if needs_auth:
        init_data = request.headers.get("X-Telegram-Init-Data", "")
        uid = _verify_init_data(init_data)
        # Фолбэк для <img src> и прямых ссылок (браузер не шлёт кастомные заголовки):
        # initData можно передать в query ?tgauth=... — подпись проверяется так же.
        if not _gate_uid_ok(uid):
            q = request.query_params.get("tgauth", "")
            if q:
                uid = _verify_init_data(q)
        if not _gate_uid_ok(uid):
            # Вторая дверь: VK Mini App присылает подписанные launch-параметры.
            _vk = (request.headers.get("X-VK-Params", "")
                   or request.query_params.get("vkauth", ""))
            if _vk and _verify_vk_sign(_vk) == _VK_ADMIN_ID:
                uid = _ADMIN_USER_ID
        if not _gate_uid_ok(uid):
            return JSONResponse(status_code=403,
                                content={"detail": "Доступ только администратору"})
        try:
            request.state.uid = int(uid)
        except Exception:
            request.state.uid = _ADMIN_USER_ID
        _REQ_UID.set(request.state.uid)
        if request.state.uid != _ADMIN_USER_ID and path.startswith(_OWNER_ONLY_PREFIXES):
            return JSONResponse(status_code=403, content={"detail": "Только для владельца"})
    return await call_next(request)

# ── WATCH v1: внешний сторож (GitHub Actions) ─────────────────────────────
# GET /api/health/watch?key=…  Открыт гейтом (префикс /api/health), защищён ключом
# из /root/.watch_key; без ключа — 404. Только чтение, секретов в ответе нет.
_WATCH_KEY_PATH = "/root/.watch_key"
_WATCH_CANARY_PATH = "/root/ai_ops/canary.json"


def _watch_collect() -> dict:
    import json as _wj
    import os as _wos
    import shutil as _wsh
    import sqlite3 as _wsq
    import subprocess as _wsp
    import time as _wt
    import urllib.request as _wur
    now = int(_wt.time())
    checks, fails = {}, []
    try:
        _op = _wur.build_opener(_wur.ProxyHandler({}))
        with _op.open("http://127.0.0.1:9102/healthz", timeout=4) as _r:
            checks["united_bot"] = "ok" if _r.status == 200 else f"http {_r.status}"
    except Exception as _e:
        checks["united_bot"] = "нет ответа (" + type(_e).__name__ + ")"
    for _svc in ("vk_bot", "tg_userbot", "adguardvpn", "nginx"):
        try:
            _st = _wsp.run(["systemctl", "is-active", _svc], capture_output=True,
                           text=True, timeout=5).stdout.strip() or "?"
        except Exception:
            _st = "?"
        checks[_svc] = "ok" if _st == "active" else _st
    for _svc in ("united_bot", "vk_bot", "tg_userbot", "adguardvpn", "nginx"):
        if checks[_svc] != "ok":
            fails.append(f"{_svc}: {checks[_svc]}")
    try:
        _age = now - int(_wos.path.getmtime(VK_HC))
        checks["vk_hc_age_s"] = _age
        if _age > 900:
            fails.append(f"vk_bot: healthcheck не обновлялся {_age // 60} мин")
    except Exception:
        checks["vk_hc_age_s"] = None
    try:
        _c = _wsq.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5)
        _rows = _c.execute(
            "SELECT id FROM reminders WHERE enabled = 1 AND kind != 'geo' "
            "AND next_run_utc_ts < ? AND COALESCE(not_before_local_hhmm, '') = '' "
            "AND COALESCE(not_after_local_hhmm, '') = '' ORDER BY next_run_utc_ts LIMIT 5",
            (now - 900,)).fetchall()
        _c.close()
        checks["overdue"] = [r[0] for r in _rows]
        if _rows:
            fails.append("напоминания не отправлены >15 мин: " + ", ".join(f"#{r[0]}" for r in _rows))
    except Exception as _e:
        checks["overdue"] = "ошибка " + type(_e).__name__
        fails.append("БД напоминаний не читается")
    try:
        with open(_WATCH_CANARY_PATH, encoding="utf-8") as _f:
            _cn = _wj.load(_f)
        _cage = now - int(_cn.get("ts", 0))
        checks["canary"] = {"ok": bool(_cn.get("ok")), "age_h": round(_cage / 3600, 1),
                            "detail": str(_cn.get("detail", ""))[:120]}
        if not _cn.get("ok"):
            fails.append("проверка напоминаний: " + str(_cn.get("detail", ""))[:120])
        elif _cage > 26 * 3600:
            fails.append(f"проверка напоминаний не запускалась {_cage // 3600} ч")
    except FileNotFoundError:
        checks["canary"] = None
        fails.append("проверка напоминаний ещё ни разу не запускалась")
    except Exception as _e:
        checks["canary"] = "ошибка " + type(_e).__name__
    # WATCH-BACKUP v1: итог backup_verify.py (реально ли восстанавливаются бэкапы)
    try:
        with open("/root/ai_ops/backup_status.json", encoding="utf-8") as _f:
            _bs = _wj.load(_f)
        _bage = now - int(_bs.get("ts", 0))
        checks["backups"] = {"ok": bool(_bs.get("ok")), "age_h": round(_bage / 3600, 1),
                             "detail": str(_bs.get("detail", ""))[:160]}
        if not _bs.get("ok"):
            fails.append("бэкапы: " + str(_bs.get("detail", ""))[:160])
        elif _bage > 30 * 3600:
            fails.append(f"проверка бэкапов не запускалась {_bage // 3600} ч")
    except FileNotFoundError:
        checks["backups"] = None
        fails.append("проверка бэкапов ещё ни разу не запускалась")
    except Exception as _e:
        checks["backups"] = "ошибка " + type(_e).__name__
    # WATCH-E2E v1: итог ночной проверки Mini App в браузере (e2e_nightly.py)
    try:
        with open("/root/ai_ops/e2e_status.json", encoding="utf-8") as _f:
            _es = _wj.load(_f)
        _eage = now - int(_es.get("ts", 0))
        checks["miniapp_e2e"] = {"ok": bool(_es.get("ok")), "age_h": round(_eage / 3600, 1),
                                 "detail": str(_es.get("detail", ""))[:160]}
        if not _es.get("ok"):
            fails.append("Mini App (ночная проверка): " + str(_es.get("detail", ""))[:160])
        elif _eage > 30 * 3600:
            fails.append(f"ночная проверка Mini App не запускалась {_eage // 3600} ч")
    except FileNotFoundError:
        checks["miniapp_e2e"] = None
        fails.append("ночная проверка Mini App ещё ни разу не запускалась")
    except Exception as _e:
        checks["miniapp_e2e"] = "ошибка " + type(_e).__name__
    try:
        _du = _wsh.disk_usage("/")
        _pct = round(_du.used * 100 / _du.total)
        checks["disk_pct"] = _pct
        if _pct >= 90:
            fails.append(f"диск заполнен на {_pct}%")
    except Exception:
        pass
    return {"ok": not fails, "ts": now, "fails": fails, "checks": checks}


@app.get("/api/health/watch")
async def api_health_watch(key: str = ""):
    from fastapi.responses import JSONResponse as _WJR
    try:
        with open(_WATCH_KEY_PATH, encoding="utf-8") as _f:
            _real = _f.read().strip()
    except Exception:
        _real = ""
    if not _real or not key or not hmac.compare_digest(key.encode(), _real.encode()):
        return _WJR(status_code=404, content={"detail": "Not Found"})
    return await asyncio.to_thread(_watch_collect)


@app.get("/api/health")
async def api_health():
    """Лёгкий пинг для индикатора соединения. Открыт (без initData)."""
    import time as _t
    return {"ok": True, "ts": _t.time()}


MSK = timezone(timedelta(hours=3))
DB_PATH = "/root/telegram_bot/Data/reminders.db"
TG_HC = "/root/telegram_bot/Data/healthcheck.txt"
VK_HC = "/root/vk_bot/healthcheck.txt"
SERVICES = ["united_bot", "vk_bot", "nginx", "fail2ban", "cross_monitor"]


# ── Аутентификация Telegram MiniApp ──────────────────────────────────────
import hashlib
import hmac
import json as _json
from urllib.parse import parse_qsl

_BOT_TOKEN_PATH = "/root/telegram_bot/Data/bot_token.txt"
_ADMIN_USER_ID = 507121583  # доступ к MiniApp только владельцу


def _bot_token() -> str:
    try:
        with open(_BOT_TOKEN_PATH, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


_VK_APP_ID = 54698496
_VK_SECRET_PATH = "/root/telegram_bot/Data/vk_app_secret.txt"
_VK_ADMIN_ID = 508804553  # id владельца во ВКонтакте


def _verify_vk_sign(query: str):
    """Проверяет подпись launch-параметров VK Mini App.

    Аналог initData у Telegram: берём все vk_*-поля, сортируем,
    считаем HMAC-SHA256 защищённым ключом приложения.
    """
    import base64
    from urllib.parse import parse_qsl, urlencode
    try:
        with open(_VK_SECRET_PATH, encoding="utf-8") as f:
            secret = f.read().strip()
    except Exception:
        return None
    if not secret or not query:
        return None
    try:
        pairs = dict(parse_qsl(query, keep_blank_values=True))
        sign = pairs.pop("sign", None)
        if not sign:
            return None
        vk_pairs = {k: v for k, v in pairs.items() if k.startswith("vk_")}
        if not vk_pairs:
            return None
        check = urlencode(sorted(vk_pairs.items()))
        digest = hmac.new(secret.encode(), check.encode(), hashlib.sha256).digest()
        calc = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        if not hmac.compare_digest(calc, sign):
            return None
        if str(vk_pairs.get("vk_app_id") or "") != str(_VK_APP_ID):
            return None
        return int(vk_pairs.get("vk_user_id") or 0)
    except Exception:
        return None


def _verify_init_data(init_data: str) -> int | None:
    """Проверяет подпись Telegram WebApp initData (HMAC-SHA256).
    Возвращает user_id при валидной подписи, иначе None.
    Подделать user_id нельзя: hash вычисляется из токена бота, которого
    у клиента нет."""
    if not init_data:
        return None
    # VK-fallback v1: подписанные launch-параметры VK Mini App (есть sign, нет hash).
    # TG initData всегда содержит hash -> сюда не попадает. VK-владелец -> владелец TG.
    try:
        _vkp = dict(parse_qsl(init_data, keep_blank_values=True))
        if "sign" in _vkp and "hash" not in _vkp:
            return _ADMIN_USER_ID if _verify_vk_sign(init_data) == _VK_ADMIN_ID else None
    except Exception:
        pass
    token = _bot_token()
    if not token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, strict_parsing=True))
        received_hash = pairs.pop("hash", None)
        if not received_hash:
            return None
        # строка для проверки: все поля кроме hash, отсортированы, k=v через \n
        check_string = "\n".join(
            f"{k}={pairs[k]}" for k in sorted(pairs.keys())
        )
        secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        calc_hash = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc_hash, received_hash):
            return None
        user_json = pairs.get("user")
        if not user_json:
            return None
        uid = _json.loads(user_json).get("id")
        return int(uid) if uid is not None else None
    except Exception:
        return None


def _require_admin(request) -> None:
    """Барьер: пускает только владельца. initData берётся из заголовка
    X-Telegram-Init-Data. Иначе HTTPException 403."""
    from fastapi import HTTPException
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    uid = _verify_init_data(init_data)
    if uid != _ADMIN_USER_ID:
        raise HTTPException(status_code=403, detail="🔒 Пароли только для владельца")


async def _run(cmd: str) -> str:
    proc = await asyncio.create_subprocess_shell(
        cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, _ = await proc.communicate()
    return out.decode().strip()


async def get_services() -> list[dict]:
    results = []
    try:
        with open("/proc/uptime") as _f:
            _up_us = float(_f.read().split()[0]) * 1_000_000
    except Exception:
        _up_us = 0.0
    for svc in SERVICES:
        raw = await _run(
            f"systemctl show {svc}.service -p ActiveState -p NRestarts "
            f"-p ActiveEnterTimestampMonotonic --no-pager"
        )
        state, restarts, since_us = "", 0, 0
        for line in (raw or "").splitlines():
            if line.startswith("ActiveState="):
                state = line.split("=", 1)[1].strip()
            elif line.startswith("NRestarts="):
                try:
                    restarts = int(line.split("=", 1)[1].strip())
                except ValueError:
                    restarts = 0
            elif line.startswith("ActiveEnterTimestampMonotonic="):
                try:
                    since_us = int(line.split("=", 1)[1].strip())
                except ValueError:
                    since_us = 0
        secs = int((_up_us - since_us) / 1_000_000) if (since_us and _up_us) else -1
        if secs < 0:
            up_h = ""
        elif secs < 3600:
            up_h = f"{secs // 60}м"
        elif secs < 86400:
            up_h = f"{secs // 3600}ч {(secs % 3600) // 60}м"
        else:
            up_h = f"{secs // 86400}д {(secs % 86400) // 3600}ч"
        results.append({
            "name": svc,
            "active": state == "active",
            "uptime": up_h,
            "restarts": restarts,
        })
    return results


async def get_system() -> dict:
    cpu = await _run(
        "awk '/^cpu /{u=$2+$4; t=$2+$4+$5} END{}' /proc/stat >/dev/null; "
        "S1=$(awk '/^cpu /{print $2+$4, $2+$4+$5}' /proc/stat); sleep 0.4; "
        "S2=$(awk '/^cpu /{print $2+$4, $2+$4+$5}' /proc/stat); "
        "echo $S1 $S2 | LC_ALL=C awk '{d=($3-$1); t=($4-$2); if (t>0) printf \"%.1f\", d*100/t; else printf \"0.0\"}'"
    )
    mem_raw = await _run("free -m | awk '/Mem:/{printf \"%s/%s\", $3, $2}'")
    disk_raw = await _run("df -h / | awk 'NR==2{printf \"%s/%s (%s)\", $3, $2, $5}'")
    uptime = await _run("uptime -p")
    load = await _run("cat /proc/loadavg | awk '{print $1, $2, $3}'")
    # короткий uptime: "up 8 weeks, 6 days, 15 hours, 50 minutes" -> "8н 6д 15ч"
    up_short = ""
    try:
        import re as _re
        _pairs = [("week", "н"), ("day", "д"), ("hour", "ч"), ("minute", "м")]
        _parts = []
        for _en, _ru in _pairs:
            _m = _re.search(r"(\d+)\s+" + _en, uptime or "")
            if _m:
                _parts.append(_m.group(1) + _ru)
        up_short = " ".join(_parts[:3])
    except Exception:
        up_short = ""
    # числовые проценты для индикации
    mem_pct = disk_pct = cpu_pct = None
    try:
        cpu_pct = float(str(cpu).strip())
    except Exception:
        pass
    try:
        _u, _t = str(mem_raw).split("/")
        mem_pct = round(int(_u) * 100 / int(_t))
    except Exception:
        pass
    try:
        import re as _re2
        _m = _re2.search(r"\((\d+)%\)", str(disk_raw))
        if _m:
            disk_pct = int(_m.group(1))
    except Exception:
        pass
    return {"cpu": cpu, "mem": mem_raw, "disk": disk_raw, "uptime": uptime,
            "uptime_short": up_short, "load": load,
            "cpu_pct": cpu_pct, "mem_pct": mem_pct, "disk_pct": disk_pct}


@app.post("/api/doctor/fix")
async def api_doctor_fix(request: Request = None):
    """Проксирует Doctor-проверку+починку боту (127.0.0.1:9102/doctor_fix).
    Логика Doctor живёт в боте (все импорты там); dashboard только показывает отчёт."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post("http://127.0.0.1:9102/doctor_fix")
        if r.status_code == 200:
            return r.json()
        return {"ok": False, "error": f"bot returned {r.status_code}"}
    except Exception as e:
        return {"ok": False, "error": f"bot unreachable: {str(e)[:200]}"}


def get_healthchecks() -> dict:
    now = int(time.time())
    result = {}
    for name, path in [("tg", TG_HC), ("vk", VK_HC)]:
        try:
            ts = int(Path(path).read_text().strip())
            age = now - ts
            result[name] = {"age": age, "ok": age < 300}
        except Exception:
            result[name] = {"age": -1, "ok": False}
    return result


def get_metrics() -> list[dict]:
    try:
        import json
        p = Path("/root/dashboard/metrics.json")
        if p.exists():
            return json.loads(p.read_text())
    except Exception:
        pass
    return []


_ERROR_NOISE = (
    "RemoteProtocolError", "Server disconnected",
    "NetworkError: httpx", "ReadTimeout", "ConnectTimeout",
    # vkbottle сам повторяет запрос: строка с retrying означает,
    # что сбой уже обработан и вмешательства не требует.
    "retrying...", "Unable to make request to BotPolling",
)


def _is_noise_error(line: str) -> bool:
    """Сетевые разрывы прокси — шум, бот переподключается сам."""
    return any(p in line for p in _ERROR_NOISE)


_ERR_ACK_PATH = "/root/telegram_bot/Data/errors_ack.txt"

def _err_ack_dt():
    from datetime import datetime as _dt
    try:
        with open(_ERR_ACK_PATH, encoding="utf-8") as _f:
            return _dt.strptime(_f.read().strip()[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None

def _err_ack_set() -> None:
    import os as _os, tempfile as _tf
    _dir = _os.path.dirname(_ERR_ACK_PATH)
    _os.makedirs(_dir, exist_ok=True)
    _fd, _tmp = _tf.mkstemp(dir=_dir)
    with _os.fdopen(_fd, "w", encoding="utf-8") as _f:
        _f.write(datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"))
    _os.replace(_tmp, _ERR_ACK_PATH)


def _is_fresh_error(line: str, hours: int = 3) -> bool:
    """True, \u0435\u0441\u043b\u0438 \u0441\u0442\u0440\u043e\u043a\u0430 \u043b\u043e\u0433\u0430 \u0441\u0432\u0435\u0436\u0435\u0435 N \u0447\u0430\u0441\u043e\u0432.

    \u0421\u0442\u0440\u043e\u043a\u0438 \u0441 \u0434\u0430\u0442\u043e\u0439 \u2014 \u043f\u043e \u043e\u043a\u043d\u0443. \u0421\u0442\u0440\u043e\u043a\u0438 \u0431\u0435\u0437 \u0434\u0430\u0442\u044b, \u043f\u043e\u0445\u043e\u0436\u0438\u0435 \u043d\u0430
    traceback-\u0445\u0432\u043e\u0441\u0442\u044b (\u043e\u0442\u0441\u0442\u0443\u043f, "File ...", "SomeError: ..."), \u041d\u0415
    \u0441\u0447\u0438\u0442\u0430\u044e\u0442\u0441\u044f \u0441\u0432\u0435\u0436\u0438\u043c\u0438 \u2014 \u0438\u043d\u0430\u0447\u0435 \u0441\u0442\u0430\u0440\u044b\u0439 traceback \u0437\u0430\u043b\u0438\u043f\u0430\u0435\u0442 \u043d\u0430\u0432\u0441\u0435\u0433\u0434\u0430.
    """
    import re as _re
    from datetime import datetime as _dt, timedelta as _td
    try:
        ts = _dt.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
        if ts < _dt.now() - _td(hours=hours):
            return False
        _ack = _err_ack_dt()
        if _ack is not None and ts <= _ack:
            return False
        return True
    except Exception:
        pass
    # \u0431\u0435\u0437 \u0434\u0430\u0442\u044b: \u043e\u0442\u0441\u0435\u0438\u0432\u0430\u0435\u043c traceback-\u043f\u0440\u043e\u0434\u043e\u043b\u0436\u0435\u043d\u0438\u044f
    if line[:1] in (" ", "\t"):
        return False
    if line.startswith(("File \"", "Traceback (")):
        return False
    # "module.SomeError: ..." / "SomeError: ..." \u0431\u0435\u0437 \u0434\u0430\u0442\u044b \u2014 \u0442\u043e\u0436\u0435 \u0445\u0432\u043e\u0441\u0442
    if _re.match(r"^[A-Za-z_][\w.]*(Error|Exception|Warning)\b", line):
        return False
    return True


def _mask_secrets(s: str) -> str:
    """Маскирует токены ботов и похожие секреты в тексте для UI."""
    import re as _re
    # Telegram bot token: 1234567890:AA...
    s = _re.sub(r"(\d{6,12}):[A-Za-z0-9_-]{20,}", r"\1:***", s)
    return s


async def get_errors(limit: int = 10) -> list[dict]:
    errors = []
    # TG bot errors from run.log
    try:
        # Только строки уровня ERROR/CRITICAL или сам класс исключения ("SomeError: ...").
        # Служебные строки трейсбека (File "...", self.gen.throw, Traceback...) и INFO — отбрасываем.
        cmd = (
            "grep -E '\\b(ERROR|CRITICAL)\\b|^[A-Za-z_.]+(Error|Exception):' "
            "/root/telegram_bot/run.log 2>/dev/null "
            "| grep -vE '\\b(INFO|DEBUG|WARNING)\\b' "
            "| tail -200"
        )
        lines = await _run(cmd)
        fresh = [l.strip() for l in lines.split("\n")
                 if l.strip() and _is_fresh_error(l.strip())
                 and not _is_noise_error(l.strip())]
        for line in fresh[-limit:]:
            errors.append({"src": "TG", "text": _mask_secrets(line)[:160]})
    except Exception:
        pass
    # VK bot errors from journalctl
    try:
        lines = await _run(
            "journalctl -u vk_bot --no-pager -n 200 2>/dev/null "
            "| grep -E '\\b(ERROR|CRITICAL)\\b|^[A-Za-z_.]+(Error|Exception):' "
            "| grep -vE '\\b(INFO|DEBUG|WARNING)\\b' "
            "| tail -" + str(limit)
        )
        for line in lines.split("\n"):
            line = line.strip()
            if line and not _is_noise_error(line) and _is_fresh_error(line):
                # Trim systemd prefix
                parts = line.split("|", 1)
                short = parts[-1].strip()[:120] if parts else line[:120]
                errors.append({"src": "VK", "text": _mask_secrets(short)})
    except Exception:
        pass
    return errors[-limit:]


def get_reminders(limit: int = 10) -> list[dict]:
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        now_ts = int(time.time())
        rows = conn.execute(
            "SELECT id, text, run_utc_ts, source "
            "FROM reminders WHERE status = 1 AND run_utc_ts >= ? "
            "ORDER BY run_utc_ts LIMIT ?",
            (now_ts, limit),
        ).fetchall()
        conn.close()
        result = []
        for r in rows:
            dt = datetime.fromtimestamp(r["run_utc_ts"], tz=MSK)
            result.append({
                "id": r["id"],
                "text": r["text"][:80],
                "time": dt.strftime("%d.%m %H:%M"),
                "source": r["source"] or "tg",
            })
        return result
    except Exception:
        return []


HTML = r"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>VPS Dashboard</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600;700&family=Outfit:wght@300;500;700&display=swap" rel="stylesheet">
<style>
  :root {
    --bg: #0a0e17;
    --surface: #111827;
    --border: #1e293b;
    --text: #e2e8f0;
    --text-dim: #64748b;
    --green: #10b981;
    --red: #ef4444;
    --amber: #f59e0b;
    --cyan: #06b6d4;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    background: var(--bg);
    color: var(--text);
    font-family: 'Outfit', sans-serif;
    min-height: 100vh;
    padding: 24px;
  }
  .header {
    display: flex; align-items: center; justify-content: space-between;
    margin-bottom: 28px; padding-bottom: 16px;
    border-bottom: 1px solid var(--border);
  }
  .header h1 {
    font-size: 22px; font-weight: 700; letter-spacing: -0.5px;
    color: var(--cyan); font-family: 'JetBrains Mono', monospace;
  }
  .header .ts {
    font-size: 13px; color: var(--text-dim);
    font-family: 'JetBrains Mono', monospace;
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
    gap: 20px;
  }
  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 20px; transition: border-color 0.2s;
  }
  .card:hover { border-color: var(--cyan); }
  .card-title {
    font-size: 11px; text-transform: uppercase; letter-spacing: 1.5px;
    color: var(--text-dim); margin-bottom: 14px;
    font-family: 'JetBrains Mono', monospace; font-weight: 600;
  }
  .svc-row {
    display: flex; align-items: center; justify-content: space-between;
    padding: 6px 0; border-bottom: 1px solid var(--border);
  }
  .svc-row:last-child { border-bottom: none; }
  .svc-name { font-family: 'JetBrains Mono', monospace; font-size: 14px; }
  .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
  .dot.on { background: var(--green); box-shadow: 0 0 8px var(--green); }
  .dot.off { background: var(--red); box-shadow: 0 0 8px var(--red); }
  .metric {
    display: flex; justify-content: space-between;
    padding: 8px 0; border-bottom: 1px solid var(--border);
  }
  .metric:last-child { border-bottom: none; }
  .metric-label { color: var(--text-dim); font-size: 13px; }
  .metric-val {
    font-family: 'JetBrains Mono', monospace; font-size: 14px;
    font-weight: 600; color: var(--cyan);
  }
  .hc-row {
    display: flex; align-items: center; gap: 10px;
    padding: 8px 0; border-bottom: 1px solid var(--border);
  }
  .hc-row:last-child { border-bottom: none; }
  .hc-label { font-size: 14px; font-weight: 500; min-width: 60px; }
  .hc-age { font-family: 'JetBrains Mono', monospace; font-size: 13px; color: var(--text-dim); }
  .rem-row {
    display: flex; align-items: baseline; gap: 10px;
    padding: 7px 0; border-bottom: 1px solid var(--border); font-size: 14px;
  }
  .rem-row:last-child { border-bottom: none; }
  .rem-time {
    font-family: 'JetBrains Mono', monospace; font-size: 12px;
    color: var(--amber); min-width: 90px; flex-shrink: 0;
  }
  .rem-src {
    font-size: 10px; padding: 2px 6px; border-radius: 4px;
    font-family: 'JetBrains Mono', monospace; font-weight: 600; flex-shrink: 0;
  }
  .rem-src.tg { background: #1d4ed8; color: #93c5fd; }
  .rem-src.vk { background: #4338ca; color: #a5b4fc; }
  .empty { color: var(--text-dim); font-style: italic; font-size: 14px; }
  .refresh-hint {
    text-align: center; margin-top: 24px; font-size: 12px;
    color: var(--text-dim); font-family: 'JetBrains Mono', monospace;
  }
  @media (max-width: 600px) {
    body { padding: 12px; }
    .grid { grid-template-columns: 1fr; gap: 14px; }
    .header h1 { font-size: 18px; }
  }
</style>
</head>
<body>
  <div class="header">
    <h1>⚡ VPS Dashboard</h1>
    <span class="ts">{{timestamp}}</span>
  </div>
  <div class="grid">
    <div class="card">
      <div class="card-title">Сервисы</div>
      {{services_html}}
    </div>
    <div class="card">
      <div class="card-title">Система</div>
      {{system_html}}
    </div>
    <div class="card">
      <div class="card-title">Состояние ботов</div>
      {{hc_html}}
    </div>
    <div class="card" style="grid-column: 1 / -1;">
      <div class="card-title">CPU / RAM (24ч)</div>
      <canvas id="chart" height="200"></canvas>
    </div>
    <div class="card" style="grid-column: 1 / -1;">
      <div class="card-title">Ближайшие напоминания</div>
      {{reminders_html}}
    </div>
    <div class="card" style="grid-column: 1 / -1;">
      <div class="card-title">Последние ошибки</div>
      {{errors_html}}
    </div>
  </div>
  <div class="refresh-hint"><button onclick="location.reload()" style="background:var(--cyan);color:var(--bg);border:none;padding:8px 24px;border-radius:8px;font-family:'JetBrains Mono',monospace;font-size:13px;font-weight:600;cursor:pointer;">Обновить</button></div>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js"></script>
<script>
let _chart = null;
async function loadPrometheus() {
  try {
    const r = await fetch('/api/prometheus');
    const d = await r.json();
    const cpu = d.cpu_history || [];
    const ram = d.ram_history || [];
    const labels = cpu.map(p => {
      const dt = new Date(p.ts * 1000);
      return dt.getHours().toString().padStart(2,'0') + ':' + dt.getMinutes().toString().padStart(2,'0');
    });
    if (_chart) _chart.destroy();
    _chart = new Chart(document.getElementById('chart'), {
      type: 'line',
      data: {
        labels,
        datasets: [
          {label: 'CPU %', data: cpu.map(p => p.val.toFixed(1)), borderColor: '#06b6d4', borderWidth: 2, pointRadius: 0, tension: 0.3, fill: false},
          {label: 'RAM %', data: ram.map(p => p.val.toFixed(1)), borderColor: '#f59e0b', borderWidth: 2, pointRadius: 0, tension: 0.3, fill: false}
        ]
      },
      options: {
        responsive: true,
        animation: false,
        scales: {
          y: {min: 0, max: 100, ticks: {color: '#64748b'}, grid: {color: '#1e293b'}},
          x: {ticks: {color: '#64748b', maxTicksLimit: 12}, grid: {color: '#1e293b'}}
        },
        plugins: {legend: {labels: {color: '#e2e8f0'}}}
      }
    });
    if (d.cpu_now !== null) document.title = `Dashboard | CPU ${d.cpu_now}% RAM ${d.ram_pct}%`;
  } catch(e) { console.warn('Prometheus fetch failed', e); }
}
loadPrometheus();
setInterval(loadPrometheus, 30000);
</script>
</body>
</html>"""


def _render_services(svcs):
    rows = []
    restartable = {"united_bot", "vk_bot"}
    for s in svcs:
        dot = "on" if s["active"] else "off"
        name = s["name"]
        btn = ""
        if name in restartable:
            btn = (' <button onclick="restart(''+name+'')"'
                   ' style="background:none;border:1px solid var(--amber);'
                   'color:var(--amber);padding:2px 8px;border-radius:4px;'
                   'font-size:11px;cursor:pointer;font-family:JetBrains Mono,monospace;"'
                   '>↻</button>')
        rows.append(f'<div class="svc-row"><span class="svc-name">{name}{btn}</span>'
                    f'<span class="dot {dot}"></span></div>')
    return "\n".join(rows)

def _render_system(sys):
    items = [("CPU", f'{sys["cpu"]}%'), ("RAM", sys["mem"] + " MB"),
             ("Диск", sys["disk"]), ("Load", sys["load"]),
             ("Uptime", sys["uptime"].replace("up ", ""))]
    return "\n".join(
        f'<div class="metric"><span class="metric-label">{k}</span>'
        f'<span class="metric-val">{v}</span></div>'
        for k, v in items
    )

def _render_hc(hc):
    rows = []
    for name, label in [("tg", "Telegram"), ("vk", "VKontakte")]:
        d = hc[name]
        dot = "on" if d["ok"] else "off"
        age = f'{d["age"]}s ago' if d["age"] >= 0 else "n/a"
        rows.append(f'<div class="hc-row"><span class="dot {dot}"></span>'
                     f'<span class="hc-label">{label}</span>'
                     f'<span class="hc-age">{age}</span></div>')
    return "\n".join(rows)

def _render_errors(errs):
    if not errs:
        return '<div class="empty">Ошибок нет</div>'
    return "\n".join(
        f'<div class="rem-row"><span class="rem-src {e["src"].lower()}">{e["src"]}</span>'
        f'<span class="rem-text" style="font-size:12px;font-family:JetBrains Mono,monospace;color:var(--red);word-break:break-all;">{e["text"]}</span></div>'
        for e in errs
    )


def _render_reminders(rems):
    if not rems:
        return '<div class="empty">Нет активных напоминаний</div>'
    return "\n".join(
        f'<div class="rem-row"><span class="rem-time">{r["time"]}</span>'
        f'<span class="rem-src {r["source"][:2]}">{r["source"][:2].upper()}</span>'
        f'<span class="rem-text">{r["text"]}</span></div>'
        for r in rems
    )



from fastapi import Request
from fastapi.responses import JSONResponse, FileResponse
import json as _mjson

_NOTES_PATH = "/root/telegram_bot/Data/notes.json"

def _note_owned(n, uid) -> bool:
    """Заметка принадлежит uid. Ничьи (user_id=None) — только owner."""
    if not isinstance(n, dict):
        return False
    ou = n.get("user_id")
    if ou == uid:
        return True
    if ou is None and uid == _ADMIN_USER_ID:
        return True
    return False
_HELP_PATH = "/root/telegram_bot/Data/help.json"
_TODOS_PATH = "/root/telegram_bot/Data/todos.json"
_METRICS_PATH = "/root/telegram_bot/Data/metrics.jsonl"


@app.get("/api/metrics")
async def api_metrics(hours: int = 24):
    """История метрик сервера из monitor.sh (JSONL). Последние N часов."""
    import time as _t
    cutoff = int(_t.time()) - int(hours) * 3600
    points = []
    try:
        with open(_METRICS_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = _mjson.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict) and rec.get("ts", 0) >= cutoff:
                    points.append(rec)
    except FileNotFoundError:
        return {"points": [], "note": "no data yet"}
    except Exception as e:
        return {"points": [], "error": str(e)}
    return {"points": points}

def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return _mjson.load(f)
    except Exception:
        return []

def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        _mjson.dump(data, f, ensure_ascii=False, indent=2)


@app.get("/api/notes")
async def api_notes(request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    notes = _read_json(_NOTES_PATH)
    if isinstance(notes, list):
        # Изоляция: каждый видит только свои заметки.
        mine = [n for n in notes if _note_owned(n, _uid)]
        return mine[-50:][::-1]
    return []


def _todos_container(data, uid=None):
    """Единый owner-keyed контейнер todo: {owner: {list: [...]}}.

    Легаси-плоские ключи в корне ({list: [...]}) мигрируются в owner-слой,
    иначе структура остаётся гибридной: часть задач в корне, часть у владельца,
    doctor ругается на todos_shape, а списки задваиваются.
    """
    owner = str(uid if uid is not None else _ADMIN_USER_ID)
    if not isinstance(data, dict):
        return {}

    cont = data.get(owner)
    if not isinstance(cont, dict):
        cont = {}
        data[owner] = cont

    # Миграция легаси-плоских ключей (значение — list) в owner-слой
    legacy = [k for k, v in data.items() if k != owner and isinstance(v, list)]
    for lname in legacy:
        target = cont.setdefault(lname, [])
        seen = {(i.get("text"), i.get("created_at")) for i in target if isinstance(i, dict)}
        for it in data[lname]:
            if isinstance(it, dict) and (it.get("text"), it.get("created_at")) not in seen:
                target.append(it)
        del data[lname]

    return cont


_QA_CACHE_PATH = "/root/telegram_bot/Data/qa_articles.json"
_GROQ_KEY_PATH = "/root/telegram_bot/Data/groq_key.txt"
_PROXYCHAINS_CONF = "/etc/proxychains4.conf"


def _groq_proxy_url():
    """Читает SOCKS-прокси из proxychains4.conf → socks5://user:pass@host:port."""
    try:
        for line in open(_PROXYCHAINS_CONF, encoding="utf-8"):
            line = line.strip()
            if line.startswith("socks5 ") and not line.startswith("#"):
                parts = line.split()
                if len(parts) >= 5:
                    _, host, port, user, pwd = parts[:5]
                    return f"socks5://{user}:{pwd}@{host}:{port}"
                elif len(parts) >= 3:
                    return f"socks5://{parts[1]}:{parts[2]}"
    except Exception:
        pass
    return None


_POS_TRUSTED_DOMAINS = [
    # вендоры POS-железа
    "castlestech.com", "urovo.com", "urovo.ru", "topwisesmartpay.com",
    "ingenico.com", "verifone.com", "pax.com.cn", "paxtechnology.com",
    "sunmi.com", "newpos.com", "nexgo.com", "bitel.com", "paytec.ch",
    "atol.ru", "evotor.ru", "shtrih-m.ru", "dreamkas.ru",
    # платёжные системы и стандарты
    "nspk.ru", "mironline.ru", "cbr.ru", "emvco.com",
    "pcisecuritystandards.org", "visa.com", "mastercard.com", "unionpayintl.com",
    # эквайеры РФ
    "sberbank.ru", "tbank.ru", "tinkoff.ru", "alfabank.ru",
    "vtb.ru", "psbank.ru", "raiffeisen.ru", "open.ru",
    # мануалы
    "manualslib.com", "manualzz.com",
]


def _pos_web_search(query: str, max_results: int = 5):
    """Ищет в DDG. Возвращает (results, trusted: bool).

    Сначала пробует только доверенные домены; если пусто — весь веб (trusted=False).
    """
    try:
        from ddgs import DDGS
    except Exception:
        return [], False

    proxy = _groq_proxy_url()

    def _run(q):
        try:
            with DDGS(proxy=proxy, timeout=25) as d:
                return list(d.text(q, max_results=max_results))
        except Exception:
            return []

    # 1) поиск по доверенным доменам (site: OR site: ...)
    #    DDG ограничивает длину запроса — берём домены пачками
    hits = []
    chunk = 8
    for i in range(0, len(_POS_TRUSTED_DOMAINS), chunk):
        part = _POS_TRUSTED_DOMAINS[i:i + chunk]
        sites = " OR ".join("site:" + d for d in part)
        hits.extend(_run(query + " (" + sites + ")"))
        if len(hits) >= max_results:
            break

    if hits:
        return hits[:max_results], True

    # 2) fallback: весь веб
    return _run(query)[:max_results], False


def _fmt_sources(results, trusted):
    """Форматирует результаты поиска в текст для промпта."""
    if not results:
        return ""
    tag = ("\u041f\u0420\u041e\u0412\u0415\u0420\u0415\u041d\u041d\u042b\u0415 \u0418\u0421\u0422\u041e\u0427\u041d\u0418\u041a\u0418"
           if trusted else
           "\u041d\u0415\u041f\u0420\u041e\u0412\u0415\u0420\u0415\u041d\u041d\u042b\u0415 \u0418\u0421\u0422\u041e\u0427\u041d\u0418\u041a\u0418 (\u043e\u0431\u0449\u0438\u0439 \u0432\u0435\u0431-\u043f\u043e\u0438\u0441\u043a)")
    lines = ["\n\n=== " + tag + " ==="]
    for r in results:
        title = (r.get("title") or "").strip()
        body = (r.get("body") or "").strip()
        href = (r.get("href") or "").strip()
        lines.append("- " + title + "\n  " + body[:400] + "\n  " + href)
    return "\n".join(lines)


def _qa_groq(topic: str, detail: bool, mode: str = "qa") -> str:
    """Генерирует QA-конспект через Groq (SOCKS-прокси, geo-обход)."""
    import httpx
    key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    proxy = _groq_proxy_url()
    if mode == "pos":
        _srch, _trusted = _pos_web_search(topic)
        _sources = _fmt_sources(_srch, _trusted)  # USE_SOURCES_MARK
        if _sources:
            _rule = ("\n\n\u0418\u041d\u0421\u0422\u0420\u0423\u041a\u0426\u0418\u042f: "
                     "\u041e\u043f\u0438\u0440\u0430\u0439\u0441\u044f \u041d\u0410 \u0418\u0421\u0422\u041e\u0427\u041d\u0418\u041a\u0418 \u0432\u044b\u0448\u0435. "
                     "\u0415\u0441\u043b\u0438 \u043e\u043d\u0438 \u043f\u043e\u043c\u0435\u0447\u0435\u043d\u044b \u043a\u0430\u043a \u041d\u0415\u041f\u0420\u041e\u0412\u0415\u0420\u0415\u041d\u041d\u042b\u0415 \u2014 "
                     "\u041e\u0411\u042f\u0417\u0410\u0422\u0415\u041b\u042c\u041d\u041e \u043d\u0430\u043f\u0438\u0448\u0438 \u0432 \u043d\u0430\u0447\u0430\u043b\u0435 "
                     "\u043f\u0440\u0435\u0434\u0443\u043f\u0440\u0435\u0436\u0434\u0435\u043d\u0438\u0435, \u0447\u0442\u043e \u0434\u0430\u043d\u043d\u044b\u0435 \u0438\u0437 \u043d\u0435\u043f\u0440\u043e\u0432\u0435\u0440\u0435\u043d\u043d\u044b\u0445 \u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u043e\u0432. "
                     "\u0412 \u043a\u043e\u043d\u0446\u0435 \u043e\u0442\u0432\u0435\u0442\u0430 \u0434\u0430\u0439 \u0441\u043f\u0438\u0441\u043e\u043a \u0441\u0441\u044b\u043b\u043e\u043a (## \u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u0438).")
            _sources = _sources + _rule
        _pos_ctx = (
            "\u041a\u043e\u043d\u0442\u0435\u043a\u0441\u0442: \u0442\u0435\u0441\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u0435 POS-\u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u043e\u0432 (\u043f\u043b\u0430\u0442\u0451\u0436\u043d\u044b\u0435 \u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u044b \u044d\u043a\u0432\u0430\u0439\u0440\u0438\u043d\u0433\u0430). "
            "\u041c\u043e\u0434\u0435\u043b\u0438: UPT-1000, UPT-1000F, Topwise, Urovo \u0438 \u0430\u043d\u0430\u043b\u043e\u0433\u0438. "
            "\u041e\u043f\u0435\u0440\u0430\u0446\u0438\u0438: \u043e\u043f\u043b\u0430\u0442\u0430 \u043f\u043e \u0447\u0438\u043f\u0443/CTLS/\u043c\u0430\u0433\u043d\u0438\u0442\u043d\u043e\u0439 \u043f\u043e\u043b\u043e\u0441\u0435, \u0421\u0411\u041f (QR), \u043e\u0442\u043c\u0435\u043d\u0430, \u0432\u043e\u0437\u0432\u0440\u0430\u0442, \u043f\u0440\u0435\u0430\u0432\u0442\u043e\u0440\u0438\u0437\u0430\u0446\u0438\u044f, reversal, \u0441\u0432\u0435\u0440\u043a\u0430 \u0438\u0442\u043e\u0433\u043e\u0432. "
            "\u041f\u043e\u043d\u044f\u0442\u0438\u044f: RRN, \u043a\u043e\u0434 \u043e\u0442\u0432\u0435\u0442\u0430, \u0441\u0435\u0440\u0442\u0438\u0444\u0438\u043a\u0430\u0442\u044b SE, \u0437\u0430\u0433\u0440\u0443\u0437\u043a\u0430 \u043a\u043b\u044e\u0447\u0435\u0439, TMS, \u044d\u043c\u0443\u043b\u044f\u0442\u043e\u0440 \u0431\u0430\u043d\u043a\u0430, \u0445\u043e\u0441\u0442. "
            "\u0412\u0410\u0416\u041d\u041e: \u0435\u0441\u043b\u0438 \u043a\u043e\u043d\u043a\u0440\u0435\u0442\u043d\u0430\u044f \u043c\u043e\u0434\u0435\u043b\u044c \u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u0430 \u0442\u0435\u0431\u0435 \u043d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u043d\u0430 \u2014 \u041d\u0415 \u0432\u044b\u0434\u0443\u043c\u044b\u0432\u0430\u0439 \u0435\u0451 \u0445\u0430\u0440\u0430\u043a\u0442\u0435\u0440\u0438\u0441\u0442\u0438\u043a\u0438. \u0427\u0435\u0441\u0442\u043d\u043e \u0441\u043a\u0430\u0436\u0438, \u0447\u0442\u043e \u0442\u043e\u0447\u043d\u044b\u0445 \u0434\u0430\u043d\u043d\u044b\u0445 \u043d\u0435\u0442, \u0438 \u0434\u0430\u0439 \u041e\u0411\u0429\u0418\u0419 \u043f\u043e\u0434\u0445\u043e\u0434 \u043a \u0442\u0435\u0441\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u044e \u043f\u043e \u0430\u043d\u0430\u043b\u043e\u0433\u0438\u0438 \u0441 \u0442\u0438\u043f\u043e\u0432\u044b\u043c\u0438 POS-\u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u0430\u043c\u0438 (\u043e\u043f\u0435\u0440\u0430\u0446\u0438\u0438, \u0441\u0446\u0435\u043d\u0430\u0440\u0438\u0438, \u0433\u0440\u0430\u043d\u0438\u0447\u043d\u044b\u0435 \u0441\u043b\u0443\u0447\u0430\u0438). "
        )
        if detail:
            sys_p = ("\u0422\u044b \u2014 \u0441\u0442\u0430\u0440\u0448\u0438\u0439 QA-\u0438\u043d\u0436\u0435\u043d\u0435\u0440 \u043f\u043e \u043f\u043b\u0430\u0442\u0451\u0436\u043d\u044b\u043c POS-\u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u0430\u043c. " + _pos_ctx +
                     "\u041d\u0430\u043f\u0438\u0448\u0438 \u041f\u041e\u0414\u0420\u041e\u0411\u041d\u0443\u044e \u0441\u0442\u0430\u0442\u044c\u044e-\u0433\u0430\u0439\u0434 \u043f\u043e \u0442\u0435\u043c\u0435. \u0421 \u0448\u0430\u0433\u0430\u043c\u0438 \u0432\u043e\u0441\u043f\u0440\u043e\u0438\u0437\u0432\u0435\u0434\u0435\u043d\u0438\u044f, \u043e\u0436\u0438\u0434\u0430\u0435\u043c\u044b\u043c \u0440\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442\u043e\u043c, \u0433\u0440\u0430\u043d\u0438\u0447\u043d\u044b\u043c\u0438 \u0441\u043b\u0443\u0447\u0430\u044f\u043c\u0438 \u0438 \u043d\u0430 \u0447\u0442\u043e \u043e\u0431\u0440\u0430\u0442\u0438\u0442\u044c \u0432\u043d\u0438\u043c\u0430\u043d\u0438\u0435. "
                     "Markdown: ## \u0437\u0430\u0433\u043e\u043b\u043e\u0432\u043a\u0438, \u0441\u043f\u0438\u0441\u043a\u0438, **\u0436\u0438\u0440\u043d\u044b\u0439**. \u0420\u0443\u0441\u0441\u043a\u0438\u0439.")
            max_t = 2000
            sys_p = sys_p + _sources
        else:
            sys_p = ("\u0422\u044b \u2014 \u0441\u0442\u0430\u0440\u0448\u0438\u0439 QA-\u0438\u043d\u0436\u0435\u043d\u0435\u0440 \u043f\u043e \u043f\u043b\u0430\u0442\u0451\u0436\u043d\u044b\u043c POS-\u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u0430\u043c. " + _pos_ctx +
                     "\u041d\u0430\u043f\u0438\u0448\u0438 \u041a\u0420\u0410\u0422\u041a\u0418\u0419, \u043f\u0440\u0430\u043a\u0442\u0438\u0447\u043d\u044b\u0439 \u043a\u043e\u043d\u0441\u043f\u0435\u043a\u0442 \u043f\u043e \u0442\u0435\u043c\u0435 \u0434\u043b\u044f \u0442\u0435\u0441\u0442\u0438\u0440\u043e\u0432\u0449\u0438\u043a\u0430. "
                     "\u0413\u0440\u0443\u043f\u043f\u0438\u0440\u0443\u0439 \u043f\u043e ## \u043f\u043e\u0434\u0437\u0430\u0433\u043e\u043b\u043e\u0432\u043a\u0430\u043c. Markdown: \u0441\u043f\u0438\u0441\u043a\u0438, **\u0436\u0438\u0440\u043d\u044b\u0439**. \u0420\u0443\u0441\u0441\u043a\u0438\u0439. \u0411\u0435\u0437 \u0432\u043e\u0434\u044b.")
            max_t = 800
            sys_p = sys_p + _sources
    elif mode in ("dev", "devint"):          # DEVTAB v1: конспекты по разработке (Python, 1С, Git, Linux…)
        _dev_term = ("Термины — устоявшиеся русские, английский можно в скобках. Примеры кода — короткие, "
                     "в `обратных кавычках` по строкам, без длинных листингов. Русский язык. Без воды и вступлений. ")
        if mode == "devint":
            _b = ("Ты — технический интервьюер, собеседуешь разработчиков (Python-бэкенд, 1С и общая инженерия). "
                  "По теме дай вопросы с реальных собеседований и эталонные ответы. "
                  "Формат строго: для каждого вопроса ### с текстом вопроса, под ним ответ. ")
            if detail:
                sys_p = _b + ("8-10 вопросов от базовых к сложным; к каждому — ответ, типичная ошибка кандидата "
                              "и уточняющий вопрос интервьюера. ") + _dev_term
                max_t = 2200
            else:
                sys_p = _b + "5 самых частых вопросов, ответ на каждый — 2-4 предложения. " + _dev_term
                max_t = 900
        elif detail:
            sys_p = ("Ты — опытный разработчик и ментор. Напиши ПОДРОБНЫЙ конспект по теме разработки: "
                     "как это устроено, когда применять, примеры, подводные камни, частые ошибки, практические советы. "
                     "Markdown: ## заголовки, списки, **жирный**. " + _dev_term)
            max_t = 2000
        else:
            sys_p = ("Ты — опытный разработчик и ментор. Напиши КРАТКИЙ конспект (главное по сути) по теме разработки: "
                     "определение, как работает, короткий пример, типичные ошибки. Раскрывай только заявленную тему. "
                     "Markdown: ## заголовок, списки, **жирный**. " + _dev_term)
            max_t = 800
    elif mode == "int":
        _int_base = ("Ты — технический интервьюер, который собеседует QA-инженеров. "
                     "По заданной теме дай типовые вопросы с реальных собеседований "
                     "и эталонные ответы на них. ")
        _int_fmt = ("Формат строго: для каждого вопроса ### с текстом вопроса, "
                    "под ним ответ. Русский язык. Без воды и без вступлений. ")
        if detail:
            sys_p = (_int_base + "Дай 8-10 вопросов: от базовых к сложным. "
                     "К каждому — развёрнутый ответ, типичные ошибки кандидатов "
                     "и уточняющий вопрос, который задаст интервьюер следом. " + _int_fmt)
            max_t = 2200
        else:
            sys_p = (_int_base + "Дай 5 самых частых вопросов по теме. "
                     "Ответ на каждый — 2-4 предложения, по делу. " + _int_fmt)
            max_t = 900
    elif detail:
        sys_p = ("\u0422\u044b \u2014 \u043e\u043f\u044b\u0442\u043d\u044b\u0439 QA-\u043c\u0435\u043d\u0442\u043e\u0440. \u041d\u0430\u043f\u0438\u0448\u0438 \u041f\u041e\u0414\u0420\u041e\u0411\u041d\u0443\u044e \u0441\u0442\u0430\u0442\u044c\u044e-\u043a\u043e\u043d\u0441\u043f\u0435\u043a\u0442 \u043f\u043e \u0442\u0435\u043c\u0435 \u0442\u0435\u0441\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u044f/QA. "
                "\u0421 \u043f\u0440\u0438\u043c\u0435\u0440\u0430\u043c\u0438, \u043f\u043e\u0434\u0440\u0430\u0437\u0434\u0435\u043b\u0430\u043c\u0438, \u043f\u0440\u0430\u043a\u0442\u0438\u043a\u043e\u0439. \u041a\u043b\u0430\u0441\u0441\u0438\u0444\u0438\u043a\u0430\u0446\u0438\u044e \u0433\u0440\u0443\u043f\u043f\u0438\u0440\u0443\u0439 \u043f\u043e \u043e\u0441\u044f\u043c (ISTQB). Markdown: ## \u0437\u0430\u0433\u043e\u043b\u043e\u0432\u043a\u0438, \u0441\u043f\u0438\u0441\u043a\u0438, **\u0436\u0438\u0440\u043d\u044b\u0439**. \u0420\u0443\u0441\u0441\u043a\u0438\u0439 \u044f\u0437\u044b\u043a. VAZHNO po terminologii: ispolzuy ustoyavshiesya russkie QA-terminy. Black/White/Grey Box = chyornyy/belyy/seryy YASHCHIK (NE 'yadro'!). Unit = modulnoe, Integration = integracionnoe, System = sistemnoe, Smoke = dymovoe, Regression = regressionnoe. Angloyazychnyy termin mozhno dat v skobkah, no NE perevodi doslovno tam, gde est russkiy termin.")
        max_t = 2000
    else:
        sys_p = ("\u0422\u044b \u2014 \u043e\u043f\u044b\u0442\u043d\u044b\u0439 QA-\u043c\u0435\u043d\u0442\u043e\u0440. \u041d\u0430\u043f\u0438\u0448\u0438 \u041a\u0420\u0410\u0422\u041a\u0418\u0419 \u043a\u043e\u043d\u0441\u043f\u0435\u043a\u0442 (\u0433\u043b\u0430\u0432\u043d\u043e\u0435 \u043f\u043e \u0441\u0443\u0442\u0438) \u043f\u043e \u0442\u0435\u043c\u0435 \u0442\u0435\u0441\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u044f/QA. "
                "\u0420\u0430\u0441\u043a\u0440\u044b\u0432\u0430\u0439 \u0422\u041e\u041b\u042c\u041a\u041e \u0437\u0430\u044f\u0432\u043b\u0435\u043d\u043d\u0443\u044e \u0442\u0435\u043c\u0443: \u043e\u043f\u0440\u0435\u0434\u0435\u043b\u0435\u043d\u0438\u0435, \u0441\u0443\u0442\u044c, \u0441\u0442\u0440\u0443\u043a\u0442\u0443\u0440\u0430/\u0430\u0442\u0440\u0438\u0431\u0443\u0442\u044b, \u043f\u0440\u0438\u043c\u0435\u0440\u044b, \u0442\u0438\u043f\u0438\u0447\u043d\u044b\u0435 \u043e\u0448\u0438\u0431\u043a\u0438. \u041d\u0415 \u043d\u0430\u0447\u0438\u043d\u0430\u0439 \u0441 \u043e\u0431\u0449\u0435\u0433\u043e \u0432\u0432\u0435\u0434\u0435\u043d\u0438\u044f \u0432 \u0442\u0435\u0441\u0442\u0438\u0440\u043e\u0432\u0430\u043d\u0438\u0435 \u0438 \u041d\u0415 \u043f\u0435\u0440\u0435\u0441\u043a\u0430\u0437\u044b\u0432\u0430\u0439 \u043a\u043b\u0430\u0441\u0441\u0438\u0444\u0438\u043a\u0430\u0446\u0438\u0438 (\u0432\u0438\u0434\u044b/\u0443\u0440\u043e\u0432\u043d\u0438/\u0434\u043e\u0441\u0442\u0443\u043f \u043a \u043a\u043e\u0434\u0443), \u0435\u0441\u043b\u0438 \u0442\u0435\u043c\u0430 \u043d\u0435 \u043e\u0431 \u044d\u0442\u043e\u043c. \u0415\u0441\u043b\u0438 \u0442\u0435\u043c\u0430 \u0438\u043c\u0435\u043d\u043d\u043e \u043e \u043a\u043b\u0430\u0441\u0441\u0438\u0444\u0438\u043a\u0430\u0446\u0438\u0438 \u2014 \u0433\u0440\u0443\u043f\u043f\u0438\u0440\u0443\u0439 \u043f\u043e \u043e\u0441\u044f\u043c \u0447\u0435\u0440\u0435\u0437 ## \u043f\u043e\u0434\u0437\u0430\u0433\u043e\u043b\u043e\u0432\u043a\u0438. ISTQB. Markdown: ## \u0437\u0430\u0433\u043e\u043b\u043e\u0432\u043e\u043a, \u0441\u043f\u0438\u0441\u043a\u0438, **\u0436\u0438\u0440\u043d\u044b\u0439**. \u0420\u0443\u0441\u0441\u043a\u0438\u0439. \u0411\u0435\u0437 \u0432\u043e\u0434\u044b. VAZHNO po terminologii: ispolzuy ustoyavshiesya russkie QA-terminy. Black/White/Grey Box = chyornyy/belyy/seryy YASHCHIK (NE 'yadro'!). Unit = modulnoe, Integration = integracionnoe, System = sistemnoe, Smoke = dymovoe, Regression = regressionnoe. Angloyazychnyy termin mozhno dat v skobkah, no NE perevodi doslovno tam, gde est russkiy termin.")
        max_t = 700
    try:
        with httpx.Client(proxy=proxy, timeout=45) as c:
            r = c.post("https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": "openai/gpt-oss-120b",
                      "messages": [{"role": "system", "content": sys_p},
                                   {"role": "user", "content": topic}],
                      "max_tokens": max_t, "temperature": 0.4})
        if r.status_code == 200:
            return r.json()["choices"][0]["message"]["content"]
        return f"\x00ERR:\u041e\u0448\u0438\u0431\u043a\u0430 Groq: {r.status_code}"
    except Exception as e:
        return f"\x00ERR:\u041e\u0448\u0438\u0431\u043a\u0430 \u0433\u0435\u043d\u0435\u0440\u0430\u0446\u0438\u0438: {e}"


def _bday_greeting_groq(name: str, age=None, style: str = "warm") -> str:
    """Поздравление с ДР через Groq. Маркер ошибки \x00ERR: (как _qa_groq)."""
    import httpx
    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    except Exception as e:
        return f"\x00ERR:\u041e\u0448\u0438\u0431\u043a\u0430 \u043a\u043b\u044e\u0447\u0430: {e}"
    proxy = _groq_proxy_url()
    _styles = {
        "warm": "\u0442\u0451\u043f\u043b\u043e\u0435, \u0438\u0441\u043a\u0440\u0435\u043d\u043d\u0435\u0435, \u0434\u0443\u0448\u0435\u0432\u043d\u043e\u0435",
        "funny": "\u0432\u0435\u0441\u0451\u043b\u043e\u0435, \u0441 \u044e\u043c\u043e\u0440\u043e\u043c, \u043d\u0435\u0437\u0430\u0442\u0435\u0439\u043b\u0438\u0432\u043e\u0435",
        "short": "\u043a\u043e\u0440\u043e\u0442\u043a\u043e\u0435 (1-2 \u043f\u0440\u0435\u0434\u043b\u043e\u0436\u0435\u043d\u0438\u044f), \u0434\u043b\u044f \u0421\u041c\u0421",
        "poem": "\u0432 \u0441\u0442\u0438\u0445\u0430\u0445 (4-8 \u0441\u0442\u0440\u043e\u043a)",
    }
    _st = _styles.get(style, _styles["warm"])
    _age_part = ""
    try:
        if age is not None and int(age) > 0:
            _age_part = f" \u0418\u043c\u0435\u043d\u0438\u043d\u043d\u0438\u043a\u0443 \u0438\u0441\u043f\u043e\u043b\u043d\u044f\u0435\u0442\u0441\u044f {int(age)}."
    except Exception:
        pass
    sys_p = (
        "\u0422\u044b \u043f\u0438\u0448\u0435\u0448\u044c \u043f\u043e\u0437\u0434\u0440\u0430\u0432\u043b\u0435\u043d\u0438\u0435 \u0441 \u0434\u043d\u0451\u043c \u0440\u043e\u0436\u0434\u0435\u043d\u0438\u044f \u043d\u0430 \u0440\u0443\u0441\u0441\u043a\u043e\u043c \u044f\u0437\u044b\u043a\u0435. "
        f"\u0421\u0442\u0438\u043b\u044c: {_st}.{_age_part} "
        "\u041e\u0431\u0440\u0430\u0449\u0430\u0439\u0441\u044f \u043f\u043e \u0438\u043c\u0435\u043d\u0438. \u0411\u0435\u0437 \u043f\u043e\u044f\u0441\u043d\u0435\u043d\u0438\u0439, \u0431\u0435\u0437 \u043a\u0430\u0432\u044b\u0447\u0435\u043a, \u0442\u043e\u043b\u044c\u043a\u043e \u0442\u0435\u043a\u0441\u0442 \u043f\u043e\u0437\u0434\u0440\u0430\u0432\u043b\u0435\u043d\u0438\u044f."
    )
    user_msg = "\u0418\u043c\u044f: " + (name or "\u0438\u043c\u0435\u043d\u0438\u043d\u043d\u0438\u043a")
    try:
        with httpx.Client(proxy=proxy, timeout=45) as c:
            r = c.post("https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": "openai/gpt-oss-120b",
                      "messages": [{"role": "system", "content": sys_p},
                                   {"role": "user", "content": user_msg}],
                      "max_tokens": 600, "temperature": 0.9})
        if r.status_code == 200:
            return r.json()["choices"][0]["message"]["content"]
        return f"\x00ERR:\u041e\u0448\u0438\u0431\u043a\u0430 Groq: {r.status_code}"
    except Exception as e:
        return f"\x00ERR:\u041e\u0448\u0438\u0431\u043a\u0430 \u0433\u0435\u043d\u0435\u0440\u0430\u0446\u0438\u0438: {e}"


@app.post("/api/bday/greeting")
async def api_bday_greeting(body: dict, request: Request = None):
    name = str(body.get("name", "")).strip()
    if not name:
        return {"ok": False, "error": "\u043f\u0443\u0441\u0442\u043e\u0435 \u0438\u043c\u044f"}
    style = str(body.get("style", "warm")).strip()
    age = body.get("age")
    text = await asyncio.to_thread(_bday_greeting_groq, name, age, style)
    if text.startswith("\x00ERR:"):
        return {"ok": False, "error": text[len("\x00ERR:"):]}
    return {"ok": True, "text": text}


@app.post("/api/gpt")
async def api_gpt(body: dict):
    """\u0427\u0438\u0441\u0442\u044b\u0439 \u0447\u0430\u0442 \u0441 AI. \u041f\u0440\u0438\u043d\u0438\u043c\u0430\u0435\u0442 messages (\u0438\u0441\u0442\u043e\u0440\u0438\u044f \u0434\u0438\u0430\u043b\u043e\u0433\u0430)."""
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return {"error": "\u043f\u0443\u0441\u0442\u043e\u0439 \u0437\u0430\u043f\u0440\u043e\u0441"}
    # \u043e\u0433\u0440\u0430\u043d\u0438\u0447\u0438\u0432\u0430\u0435\u043c \u0438\u0441\u0442\u043e\u0440\u0438\u044e (\u043f\u043e\u0441\u043b\u0435\u0434\u043d\u0438\u0435 20 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0439)
    clean = []
    for m in msgs[-20:]:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            clean.append({"role": role, "content": content[:8000]})
    if not clean:
        return {"error": "\u043f\u0443\u0441\u0442\u043e\u0439 \u0437\u0430\u043f\u0440\u043e\u0441"}
    model = str(body.get("model") or "").strip()
    import time as _t
    _t0 = _t.monotonic()
    res = await asyncio.to_thread(_gpt_call, clean, model)
    return {"content": res.get("content", ""),
            "model": res.get("model", ""),
            "elapsed": round(_t.monotonic() - _t0, 1)}


@app.post("/api/gpt/stream")
async def api_gpt_stream(body: dict):
    """Стриминг ответа через SSE."""
    from fastapi.responses import StreamingResponse
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return {"error": "пустой запрос"}
    clean = []
    for m in msgs[-20:]:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            clean.append({"role": role, "content": content[:8000]})
    if not clean:
        return {"error": "пустой запрос"}
    model = str(body.get("model") or "").strip()
    return StreamingResponse(
        _gpt_stream_gen(clean, model),
        media_type="text/event-stream",
        headers={
            # без этого nginx буферизует поток и стрима не видно
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-cache",
        },
    )


async def _gpt_stream_gen(messages: list, model: str = ""):
    import json as _json
    import time as _t
    import httpx

    def _pack(obj):
        return "data: " + _json.dumps(obj, ensure_ascii=False) + "\n\n"

    t0 = _t.monotonic()
    model = (model or "").strip()

    # OpenRouter гоним обычным запросом и отдаём целиком.
    if model == "openrouter":
        res = await asyncio.to_thread(_gpt_call, messages, model)
        yield _pack({"delta": res.get("content", "")})
        yield _pack({"done": True, "model": res.get("model", ""),
                     "elapsed": round(_t.monotonic() - t0, 1)})
        return

    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    except Exception:
        yield _pack({"error": "нет ключа Groq"})
        return

    sys_p = ("Ты — полезный AI-ассистент. "
             "Отвечай ясно и по делу на русском. "
             "Можешь использовать Markdown.")
    full = [{"role": "system", "content": sys_p}] + messages
    use = model or "openai/gpt-oss-120b"
    got = False
    try:
        async with httpx.AsyncClient(proxy=_groq_proxy_url(), timeout=90) as c:
            async with c.stream(
                "POST", "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": use, "messages": full, "max_tokens": 4000,
                      "temperature": 0.6, "stream": True},
            ) as r:
                if r.status_code != 200:
                    _body = ""
                    try:
                        _body = (await r.aread()).decode("utf-8", "replace")[:300]
                    except Exception:
                        pass
                    raise RuntimeError("groq %s: %s" % (r.status_code, _body))
                async for line in r.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if chunk == "[DONE]":
                        break
                    try:
                        d = _json.loads(chunk)
                        piece = d["choices"][0]["delta"].get("content") or ""
                    except Exception:
                        continue
                    if piece:
                        got = True
                        yield _pack({"delta": piece})
    except Exception as _e:
        import logging
        logging.getLogger("dashboard").warning(
            "gpt stream fail (model=%s): %r", use, _e)

    if not got:
        # Грок не отдал ничего — запасной провайдер.
        res = await asyncio.to_thread(_gpt_call, messages, "openrouter")
        yield _pack({"delta": res.get("content", "")})
        yield _pack({"done": True, "model": res.get("model", ""),
                     "elapsed": round(_t.monotonic() - t0, 1)})
        return

    yield _pack({"done": True, "model": use,
                 "elapsed": round(_t.monotonic() - t0, 1)})


def _gpt_call(messages: list, model: str = "") -> dict:
    """Вызов AI для чата. Возвращает {'content', 'model'}."""
    import httpx
    sys_p = ("Ты — полезный AI-ассистент. "
             "Отвечай ясно и по делу на русском. "
             "Можешь использовать Markdown.")
    full = [{"role": "system", "content": sys_p}] + messages
    model = (model or "").strip()
    if model == "openrouter":
        return {"content": _gpt_chat_openrouter(full),
                "model": "nemotron-3-super-120b"}
    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    except Exception:
        return {"content": "Ошибка: нет ключа Groq", "model": ""}
    use = model or "openai/gpt-oss-120b"
    try:
        with httpx.Client(proxy=_groq_proxy_url(), timeout=60) as c:
            r = c.post("https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": use,
                      "messages": full,
                      "max_tokens": 4000, "temperature": 0.6})
        if r.status_code == 200:
            return {"content": r.json()["choices"][0]["message"]["content"],
                    "model": use}
        # фоллбэк на OpenRouter при ошибке Groq
        return {"content": _gpt_chat_openrouter(full),
                "model": "nemotron-3-super-120b"}
    except Exception:
        return {"content": _gpt_chat_openrouter(full),
                "model": "nemotron-3-super-120b"}


def _gpt_chat(messages: list) -> str:
    """Совместимость: только текст ответа."""
    return _gpt_call(messages).get("content", "")


_GPT_MODELS_CACHE = {"ts": 0.0, "items": []}


@app.get("/api/gpt/models")
async def api_gpt_models():
    items = await asyncio.to_thread(_gpt_models_list)
    return {"items": items}


def _gpt_models_list() -> list:
    """Список моделей тянем из Groq API (кэш 1ч), чтобы не зашивать в код."""
    import time as _t
    import httpx
    now = _t.time()
    if _GPT_MODELS_CACHE["items"] and (now - _GPT_MODELS_CACHE["ts"]) < 3600:
        return _GPT_MODELS_CACHE["items"]
    items = []
    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
        with httpx.Client(proxy=_groq_proxy_url(), timeout=20) as c:
            r = c.get("https://api.groq.com/openai/v1/models",
                      headers={"Authorization": f"Bearer {key}"})
        if r.status_code == 200:
            # Не-чатовые: распознавание/синтез речи, модерация,
            # эмбеддинги, агентные системы с другим форматом ответа.
            skip = ("whisper", "tts", "guard", "embed", "orpheus",
                    "playai", "compound", "allam", "rerank", "moderation")
            for m in r.json().get("data", []):
                mid = str(m.get("id") or "")
                low = mid.lower()
                if not mid or any(s in low for s in skip):
                    continue
                items.append({"id": mid, "label": mid})
            items.sort(key=lambda x: x["id"])
            # Основная модель — первой в списке (она же дефолт).
            _pref = "openai/gpt-oss-120b"
            items.sort(key=lambda x: 0 if x["id"] == _pref else 1)
    except Exception:
        pass
    if not items:
        items = [{"id": "openai/gpt-oss-120b",
                  "label": "openai/gpt-oss-120b"}]
    items.append({"id": "openrouter", "label": "OpenRouter nemotron"})
    _GPT_MODELS_CACHE["items"] = items
    _GPT_MODELS_CACHE["ts"] = now
    return items


def _gpt_chat_openrouter(messages: list) -> str:
    """\u0417\u0430\u043f\u0430\u0441\u043d\u043e\u0439 \u043f\u0440\u043e\u0432\u0430\u0439\u0434\u0435\u0440 (OpenRouter, :free)."""
    import httpx
    try:
        key = open("/root/telegram_bot/Data/openrouter_key.txt", encoding="utf-8").read().strip()
    except Exception:
        return "\u041e\u0448\u0438\u0431\u043a\u0430: AI \u043d\u0435\u0434\u043e\u0441\u0442\u0443\u043f\u0435\u043d"
    proxy = _groq_proxy_url()
    try:
        with httpx.Client(proxy=proxy, timeout=60) as c:
            r = c.post("https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": "nvidia/nemotron-3-super-120b-a12b:free",
                      "messages": messages,
                      "max_tokens": 4000, "temperature": 0.6})
        if r.status_code == 200:
            return r.json()["choices"][0]["message"]["content"]
        return f"\u041e\u0448\u0438\u0431\u043a\u0430 AI: {r.status_code}"
    except Exception as e:
        return f"\u041e\u0448\u0438\u0431\u043a\u0430: {e}"


# ── GROQFALLBACK v1: Groq не ответил (403 — Groq не пускает IP VPN, 429, 5xx, обрыв) → тот же запрос в OpenRouter ──
# Одним местом для всех текстовых запросов к Groq (их ~10: конспекты, правописание, ✨, подарки, слова, GPT-чат…):
# перехватываем httpx на отправке. Ответ OpenRouter в том же формате OpenAI, вызывающий код ничего не замечает.
# Распознавание речи (audio/transcriptions) так не спасти — у OpenRouter его нет.
_OR_URL = "https://openrouter.ai/api/v1/chat/completions"
_OR_MODEL = "nvidia/nemotron-3-super-120b-a12b:free"
_OR_KEY_PATH = "/root/telegram_bot/Data/openrouter_key.txt"
_GROQ_FALLBACK_CODES = {403, 429, 500, 502, 503, 504}
_GROQ_FB_STATS = {"used": 0, "ok": 0, "last": ""}


def _groq_fb_body(request):
    """Тело для OpenRouter или None (запрос не к чату Groq)."""
    try:
        if request.url.host != "api.groq.com" or not request.url.path.endswith("/chat/completions"):
            return None
        body = _mjson.loads(request.content or b"{}")
    except Exception:
        return None
    for k in ("reasoning_effort", "reasoning_format", "service_tier", "include_reasoning"):
        body.pop(k, None)
    body["model"] = _OR_MODEL
    return body


def _groq_fb_requests(body):
    key = open(_OR_KEY_PATH, encoding="utf-8").read().strip()
    h = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    yield _mjson.dumps(body).encode(), h
    if "response_format" in body:                   # не всякая бесплатная модель умеет json_object
        b2 = dict(body)
        b2.pop("response_format")
        yield _mjson.dumps(b2).encode(), h


def _groq_fb_note(why, ok):
    _GROQ_FB_STATS["used"] += 1
    _GROQ_FB_STATS["ok"] += 1 if ok else 0
    _GROQ_FB_STATS["last"] = f"{datetime.now(MSK).strftime('%d.%m %H:%M')} {why} → OpenRouter {'ok' if ok else 'тоже не ответил'}"
    log.warning("groq %s → openrouter %s", why, "ok" if ok else "failed")


def _groq_fb_sync(body, why):
    import httpx
    for content, h in _groq_fb_requests(body):
        for proxy in (_groq_proxy_url(), None):
            try:
                with httpx.Client(proxy=proxy, timeout=90) as c:
                    r = c.post(_OR_URL, content=content, headers=h)
                    r.read()
                if r.status_code == 200:
                    _groq_fb_note(why, True)
                    return r
                break                               # ответил, но не 200 — прокси тут ни при чём
            except Exception:
                continue
    _groq_fb_note(why, False)
    return None


async def _groq_fb_async(body, why):
    import httpx
    for content, h in _groq_fb_requests(body):
        for proxy in (_groq_proxy_url(), None):
            try:
                async with httpx.AsyncClient(proxy=proxy, timeout=90) as c:
                    r = await c.post(_OR_URL, content=content, headers=h)
                    await r.aread()
                if r.status_code == 200:
                    _groq_fb_note(why, True)
                    return r
                break
            except Exception:
                continue
    _groq_fb_note(why, False)
    return None


def _groq_fb_install():
    import httpx
    if getattr(httpx.Client.send, "_groq_fb", False):
        return
    orig, aorig = httpx.Client.send, httpx.AsyncClient.send

    def send(self, request, *a, **kw):
        body = _groq_fb_body(request)
        if body is None:
            return orig(self, request, *a, **kw)
        try:
            resp = orig(self, request, *a, **kw)
        except httpx.TransportError as e:
            alt = _groq_fb_sync(body, type(e).__name__)
            if alt is None:
                raise
            return alt
        if resp.status_code in _GROQ_FALLBACK_CODES:
            alt = _groq_fb_sync(body, f"HTTP {resp.status_code}")
            if alt is not None:
                resp.close()
                return alt
        return resp

    async def asend(self, request, *a, **kw):
        body = _groq_fb_body(request)
        if body is None:
            return await aorig(self, request, *a, **kw)
        try:
            resp = await aorig(self, request, *a, **kw)
        except httpx.TransportError as e:
            alt = await _groq_fb_async(body, type(e).__name__)
            if alt is None:
                raise
            return alt
        if resp.status_code in _GROQ_FALLBACK_CODES:
            alt = await _groq_fb_async(body, f"HTTP {resp.status_code}")
            if alt is not None:
                await resp.aclose()
                return alt
        return resp

    send._groq_fb = asend._groq_fb = True
    httpx.Client.send, httpx.AsyncClient.send = send, asend


_groq_fb_install()


@app.post("/api/qa_learn")
async def api_qa_learn(body: dict):
    topic = (body.get("topic") or "").strip()
    detail = bool(body.get("detail"))
    mode = (body.get("mode") or "qa").strip()
    fresh = bool(body.get("fresh"))
    if not topic:
        return {"error": "\u043f\u0443\u0441\u0442\u0430\u044f \u0442\u0435\u043c\u0430"}
    if mode not in ("qa", "pos", "int", "dev", "devint"):
        mode = "qa"
    if mode == "pos":
        _pfx = "p"
    elif mode == "int":
        _pfx = "i"
    elif mode == "dev":
        _pfx = "vd" if detail else "v"
    elif mode == "devint":
        _pfx = "vi"
    else:
        _pfx = "d" if detail else "s"
    _deep = detail and mode in ("pos", "int", "devint")
    cache_key = _pfx + (":d:" if _deep else ":") + topic.lower()
    try:
        cache = _read_json(_QA_CACHE_PATH)
        if not isinstance(cache, dict):
            cache = {}
    except Exception:
        cache = {}
    if cache_key in cache and not fresh:
        return {"topic": topic, "detail": detail, "content": cache[cache_key], "cached": True}
    content = await asyncio.to_thread(_qa_groq, topic, detail, mode)
    _is_err = content.startswith("\x00ERR:")
    if _is_err:
        content = content[len("\x00ERR:"):]
    else:
        cache[cache_key] = content
        try:
            _write_json(_QA_CACHE_PATH, cache)
        except Exception:
            pass
    return {"topic": topic, "detail": detail, "content": content, "cached": False, "error": _is_err}


# ─────── DEVTAB v1: вкладка «🛠 Разработка» — выкатки, git, тесты (только владельцу, /api/dev/*) ───────
# Только чтение и фиксированные команды: ни имени файла, ни аргумента от клиента в shell не попадает.
import os
import re as _re_dev
import subprocess as _sp_dev

_DEV_LOG_DIR = "/tmp"
_DEV_REPOS = [("telegram_bot", "/root/telegram_bot"), ("dashboard", "/root/dashboard"),
              ("vk_bot", "/root/vk_bot"), ("vps-infra", "/root/vps-infra"), ("nprunner", "/var/www/nprunner")]
# тесты — отдельным процессом systemd (у dashboard MemoryMax=400M, тесты бота туда не влезут),
# с низким приоритетом, чтобы бот не тормозил
_DEV_TESTS = {
    "telegram_bot": ("/root/telegram_bot", "venv/bin/python -m pytest -q --tb=line -p no:cacheprovider"),
    "dashboard": ("/root/dashboard", "python3 -m pytest -q --tb=line -p no:cacheprovider"),
    "vk_bot": ("/root/vk_bot", "venv/bin/python -m pytest -q --tb=line -p no:cacheprovider"),
}
_DEV_NAME_RX = _re_dev.compile(r"deploy_[a-z0-9_]{1,40}")


def _dev_run(args, cwd=None, timeout=15):
    try:
        r = _sp_dev.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, errors="replace")
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return -1, f"{type(e).__name__}: {e}"


def _dev_procs():
    """Командные строки всех процессов (без pgrep — он находит сам себя в обёртках)."""
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as f:
                out.append(f.read().replace(b"\x00", b" ").decode("utf-8", "replace").strip())
        except Exception:
            pass
    return out


def _dev_deploy_state(name, procs=None):
    """running — идёт; waiting — обёртка ждёт другой деплой; None — не запущен."""
    procs = _dev_procs() if procs is None else procs
    py = f"{name}.py"
    for c in procs:
        parts = c.split()
        if len(parts) >= 2 and "python" in os.path.basename(parts[0]) and parts[1].endswith("/" + py):
            return "running"
    for c in procs:
        if py in c and ("sh -c" in c or c.startswith(("sh ", "/bin/sh "))):
            return "waiting"
    return None


def _dev_parse_log(text):
    """Итог выкатки по логу шаблона deploy_*.py."""
    lines = text.splitlines()
    ok = sum(1 for x in lines if x.startswith("  ✅"))
    bad = [x.strip()[2:].strip() for x in lines if x.startswith("  ❌")]
    m = None
    for x in lines:
        mm = _re_dev.match(r"== итог: (\d+)/(\d+)", x)
        if mm:
            m = mm
    tail = "\n".join(lines[-40:])
    if "✅ выкачено, проверено и запушено" in tail:
        st = "ok"
    elif "⚠️ выкачено и проверено, но gitpush" in tail:
        st = "warn"
    elif "↩️  ОТКАТ" in text or "ничего не запушено" in tail:
        st = "rollback"
    elif "не в ожидаемом состоянии" in text:
        st = "blocked"
    elif "gitpush.sh вернул" in tail:
        st = "fail"
    elif "всё проверено (без пуша)" in tail:
        st = "checked"
    elif not text.strip():
        st = "empty"
    else:
        st = "unknown"
    skipped = [x.strip() for x in lines if "ПРОПУЩЕН" in x or "пропущен из-за" in x]
    if st == "ok" and skipped:              # старый шаблон писал «запушено», даже когда gitpush пропустил репо
        st = "warn"
    return {"status": st, "ok_steps": ok, "failed_steps": bad[:10],
            "total": f"{m.group(1)}/{m.group(2)}" if m else "", "skipped": list(dict.fromkeys(skipped))[:5]}


def _dev_deploys(limit=15):
    out = []
    procs = _dev_procs()
    try:
        names = [f[:-4] for f in os.listdir(_DEV_LOG_DIR) if f.endswith(".log") and _DEV_NAME_RX.fullmatch(f[:-4])]
    except Exception:
        names = []
    for n in names:
        p = os.path.join(_DEV_LOG_DIR, n + ".log")
        try:
            st = os.stat(p)
            with open(p, "rb") as f:
                if st.st_size > 400_000:
                    f.seek(st.st_size - 400_000)
                text = f.read().decode("utf-8", "replace")
        except Exception:
            continue
        info = _dev_parse_log(text)
        run = _dev_deploy_state(n, procs)
        if run:
            info["status"] = run
        info.update({"name": n, "mtime": int(st.st_mtime), "size": st.st_size})
        out.append(info)
    out.sort(key=lambda x: -x["mtime"])
    return out[:limit]


def _dev_repo(name, path):
    r = {"name": name, "path": path, "ok": os.path.isdir(os.path.join(path, ".git"))}
    if not r["ok"]:
        return r
    _, br = _dev_run(["git", "-C", path, "rev-parse", "--abbrev-ref", "HEAD"])
    r["branch"] = br.strip()
    _, lg = _dev_run(["git", "-C", path, "log", "-6", "--format=%h%x1f%ct%x1f%s"])
    r["commits"] = [dict(zip(("hash", "ts", "subject"), x.split("\x1f", 2))) for x in lg.splitlines() if x.count("\x1f") == 2]
    for c in r["commits"]:
        c["ts"] = int(c["ts"]) if c["ts"].isdigit() else 0
    _, stt = _dev_run(["git", "-C", path, "status", "--porcelain"])
    dirty = [x for x in stt.splitlines() if x.strip()]
    r["dirty"] = [x[3:] if len(x) > 3 else x for x in dirty[:30]]
    r["dirty_count"] = len(dirty)
    rc, ab = _dev_run(["git", "-C", path, "rev-list", "--left-right", "--count", "origin/master...HEAD"])
    try:
        behind, ahead = (int(v) for v in ab.split())
    except Exception:
        behind = ahead = None
    r["ahead"], r["behind"] = ahead, behind
    try:
        r["fetched"] = int(os.path.getmtime(os.path.join(path, ".git", "FETCH_HEAD")))
    except Exception:
        r["fetched"] = 0
    return r


def _dev_tests_state(key):
    log = os.path.join(_DEV_LOG_DIR, f"dev_tests_{key}.log")
    st = {"key": key, "running": False, "summary": "", "failed": [], "rc": None, "ts": 0}
    rc, a = _dev_run(["systemctl", "is-active", f"dev-tests-{key.replace('_', '-')}"], timeout=5)
    st["running"] = a.strip() in ("active", "activating")
    try:
        st["ts"] = int(os.path.getmtime(log))
        text = open(log, encoding="utf-8", errors="replace").read()[-200_000:]
    except Exception:
        return st
    for x in text.splitlines():
        if _re_dev.search(r"\d+ (passed|failed|error)", x) and (" in " in x):
            st["summary"] = x.strip("= ").strip()
        if x.startswith(("FAILED ", "ERROR ")):
            st["failed"].append(x[:200])
        m = _re_dev.match(r"__RC=(-?\d+)", x)
        if m:
            st["rc"] = int(m.group(1))
    st["failed"] = st["failed"][:30]
    return st


def _dev_tests_start(key):
    cwd, cmd = _DEV_TESTS[key]
    unit = f"dev-tests-{key.replace('_', '-')}"
    log = os.path.join(_DEV_LOG_DIR, f"dev_tests_{key}.log")
    if _dev_tests_state(key)["running"]:
        return {"ok": False, "error": "Уже идут"}
    shell = f"echo __START=$(date +%s) > {log}; ( {cmd} ) >> {log} 2>&1; echo __RC=$? >> {log}"
    _dev_run(["systemctl", "reset-failed", unit], timeout=5)
    rc, out = _dev_run(["systemd-run", f"--unit={unit}", "--collect", "--quiet", "-p", "MemoryMax=1200M",
                        "-p", "CPUWeight=20", "-p", "Nice=10", f"--working-directory={cwd}",
                        "/bin/sh", "-c", shell], timeout=20)
    if rc != 0:
        return {"ok": False, "error": ("Не запустились: " + out.strip())[:300]}
    return {"ok": True}


@app.get("/api/dev/status")
async def api_dev_status():
    repos = await asyncio.gather(*[asyncio.to_thread(_dev_repo, n, p) for n, p in _DEV_REPOS])
    deploys = await asyncio.to_thread(_dev_deploys)
    tests = [await asyncio.to_thread(_dev_tests_state, k) for k in _DEV_TESTS]
    return {"ok": True, "repos": list(repos), "deploys": deploys, "tests": tests, "now": int(time.time()),
            "ai_fallback": dict(globals().get("_GROQ_FB_STATS") or {})}


@app.get("/api/dev/log")
async def api_dev_log(name: str = "", after: int = -1):
    """Лог выкатки/тестов. DEVLIVE v1: after=N — только то, что дописалось после N байт (живой лог);
    running — идёт ли ещё (пока да, MiniApp дочитывает)."""
    m = _re_dev.fullmatch(r"dev_tests_(telegram_bot|dashboard|vk_bot)", name)
    if not (_DEV_NAME_RX.fullmatch(name) or m):
        return {"ok": False, "error": "bad name"}
    p = os.path.join(_DEV_LOG_DIR, name + ".log")
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            reset = after < 0 or after > size              # первый раз или лог начат заново
            start = max(0, size - 120_000) if reset else max(after, size - 200_000)
            f.seek(start)
            raw = f.read(size - start)
    except FileNotFoundError:
        return {"ok": False, "error": "лога нет"}
    text = raw.decode("utf-8", "replace")
    if m:
        running = (await asyncio.to_thread(_dev_tests_state, m.group(1)))["running"]
    else:
        running = (await asyncio.to_thread(_dev_deploy_state, name)) is not None
    return {"ok": True, "name": name, "text": text, "size": size, "reset": reset,
            "cut": reset and start > 0, "running": running}


@app.post("/api/dev/forget")
async def api_dev_forget(body: dict):
    """DEVHIDE v1: убрать выкатку из списка (удаляется её лог в /tmp). {name} — одну, {all: true} — все завершённые.
    Идущую или ждущую не трогаем."""
    procs = await asyncio.to_thread(_dev_procs)
    if body.get("all"):
        names = [f[:-4] for f in os.listdir(_DEV_LOG_DIR) if f.endswith(".log") and _DEV_NAME_RX.fullmatch(f[:-4])]
    else:
        n = str(body.get("name") or "")
        if not _DEV_NAME_RX.fullmatch(n):
            return {"ok": False, "error": "bad name"}
        names = [n]
    removed, busy = [], []
    for n in names:
        if _dev_deploy_state(n, procs):
            busy.append(n)
            continue
        try:
            os.remove(os.path.join(_DEV_LOG_DIR, n + ".log"))
            removed.append(n)
        except FileNotFoundError:
            pass
    if not body.get("all") and busy:
        return {"ok": False, "error": "Выкатка ещё идёт — убрать можно после окончания", "busy": busy}
    return {"ok": True, "removed": removed, "busy": busy}


@app.post("/api/dev/fetch")
async def api_dev_fetch():
    """Сверить с GitHub: git fetch по всем репозиториям (только обновляет сведения, файлы не трогает)."""
    async def one(n, p):
        if not os.path.isdir(os.path.join(p, ".git")):
            return n, "skip"
        rc, out = await asyncio.to_thread(_dev_run, ["git", "-C", p, "fetch", "-q", "origin"], None, 30)
        return n, "ok" if rc == 0 else (out.strip().splitlines() or ["ошибка"])[-1][:160]
    res = await asyncio.gather(*[one(n, p) for n, p in _DEV_REPOS])
    return {"ok": True, "result": dict(res)}


@app.post("/api/dev/tests")
async def api_dev_tests(body: dict):
    key = str(body.get("repo") or "")
    if key not in _DEV_TESTS:
        return {"ok": False, "error": "bad repo"}
    return await asyncio.to_thread(_dev_tests_start, key)


@app.get("/api/help")
async def api_help():
    """Страницы справки /help (дамп из bot_commands, обновляется в gitpush)."""
    try:
        pages = _read_json(_HELP_PATH)
        if not isinstance(pages, list):
            pages = []
    except Exception:
        pages = []
    return {"pages": pages}


@app.get("/api/todos")
async def api_todos(request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_json(_TODOS_PATH)
    result = []
    if isinstance(data, dict):
        # Новая структура: {user_key: {list_name: [items]}}.
        # Берём секцию текущего пользователя; fallback на старый формат.
        owner = str(_uid)
        user_data = data.get(owner)
        if not isinstance(user_data, dict):
            user_data = data
        for list_name, items in user_data.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    item["list"] = list_name
                    result.append(item)
        return result
    return data if isinstance(data, list) else []


_NOTE_SEQ_PATH = "/root/telegram_bot/Data/notes_seq.txt"


def _next_note_id(notes) -> int:
    """Монотонный id: не переиспользуется после удаления заметок.

    Иначе после удаления #47 следующая новая тоже получит #47 — и undo,
    восстановив старую, создаст дубль id (а UI удалит «не ту» карточку).
    """
    cur_max = max((n.get("id", 0) for n in notes if isinstance(n, dict)), default=0)
    try:
        saved = int(open(_NOTE_SEQ_PATH, encoding="utf-8").read().strip())
    except Exception:
        saved = 0
    nxt = max(cur_max, saved) + 1
    try:
        with open(_NOTE_SEQ_PATH, "w", encoding="utf-8") as f:
            f.write(str(nxt))
    except Exception:
        pass
    return nxt


@app.post("/api/notes")
async def api_notes_create(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    text = (body.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    tags = body.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]

    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        notes = []

    next_id = _next_note_id(notes)
    item = {
        "id": next_id,
        "text": text,
        "tags": tags,
        "pinned": False,
        "user_id": _uid,
        "created_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
    }
    notes.append(item)
    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "id": next_id}


@app.post("/api/notes/{note_id}/duplicate")
async def api_note_duplicate(note_id: int, request: Request = None):
    """Копия заметки: текст + теги + вложения (файлы физически копируются)."""
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "no notes"}
    src_note = next((n for n in notes if isinstance(n, dict) and n.get("id") == note_id and _note_owned(n, _uid)), None)
    if src_note is None:
        return {"ok": False, "error": "note not found"}
    new_id = _next_note_id(notes)
    new_atts = []
    src_atts = src_note.get("attachments") or []
    if src_atts:
        try:
            src_dir = _attach_note_dir(note_id)
            dst_dir = _attach_note_dir(new_id)
            os.makedirs(dst_dir, exist_ok=True)
            for a in src_atts:
                if not isinstance(a, dict):
                    continue
                old_aid = a.get("id", "")
                name = a.get("name", "file")
                old_path = os.path.join(src_dir, str(old_aid) + "_" + name)
                if not os.path.exists(old_path):
                    continue
                new_aid = _uuid.uuid4().hex[:12]
                new_path = os.path.join(dst_dir, new_aid + "_" + name)
                shutil.copy2(old_path, new_path)
                meta = dict(a)
                meta["id"] = new_aid
                new_atts.append(meta)
        except Exception:
            new_atts = []
    item = {
        "id": new_id,
        "text": src_note.get("text", ""),
        "tags": list(src_note.get("tags") or []),
        "pinned": False,
        "user_id": _uid,
        "created_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
    }
    if new_atts:
        item["attachments"] = new_atts
    notes.append(item)
    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "id": new_id}


import os
import tempfile
import uuid as _uuid
from fastapi import UploadFile, File, HTTPException

_ATTACH_DIR = "/root/telegram_bot/Data/attachments"
_ATTACH_MAX_BYTES = 20 * 1024 * 1024  # 20 MB


def _attach_note_dir(note_id: int) -> str:
    return os.path.join(_ATTACH_DIR, str(int(note_id)))


def _safe_filename(name: str) -> str:
    """Убирает путь и опасные символы, оставляет имя + расширение."""
    name = os.path.basename(name or "file")
    name = name.replace("\\", "_").replace("/", "_").strip()
    if not name or name in (".", ".."):
        name = "file"
    return name[:120]


# \u2500\u2500 \u0412\u043b\u043e\u0436\u0435\u043d\u0438\u044f \u043a \u0437\u0430\u0434\u0430\u0447\u0430\u043c \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
_ADMIN_TODO_UID = "507121583"

def _attach_todo_dir(todo_id: int) -> str:
    return os.path.join(_ATTACH_DIR, "todo_" + str(int(todo_id)))

def _find_todo(todos: dict, todo_id: int):
    """\u0418\u0449\u0435\u0442 \u0437\u0430\u0434\u0430\u0447\u0443 \u043f\u043e id \u0432\u043e \u0432\u0441\u0435\u0445 \u0441\u043f\u0438\u0441\u043a\u0430\u0445 \u0430\u0434\u043c\u0438\u043d\u0430."""
    user = todos.get(str(_cur_uid()))
    if not isinstance(user, dict):
        return None
    for lst in user.values():
        if isinstance(lst, list):
            for t in lst:
                if isinstance(t, dict) and t.get("id") == todo_id:
                    return t
    return None

# \u2500\u2500 \u0412\u043b\u043e\u0436\u0435\u043d\u0438\u044f \u043a \u043d\u0430\u043f\u043e\u043c\u0438\u043d\u0430\u043d\u0438\u044f\u043c \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
def _attach_rem_dir(rem_id: int) -> str:
    return os.path.join(_ATTACH_DIR, "rem_" + str(int(rem_id)))

def _rem_atts_read(rem_id: int):
    """\u0421\u043f\u0438\u0441\u043e\u043a \u0432\u043b\u043e\u0436\u0435\u043d\u0438\u0439 \u043d\u0430\u043f\u043e\u043c\u0438\u043d\u0430\u043d\u0438\u044f \u0438\u0437 \u043a\u043e\u043b\u043e\u043d\u043a\u0438 attachments (JSON)."""
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT attachments FROM reminders WHERE id=? AND user_id=?",
            (rem_id, _cur_uid())).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    if not row[0]:
        return []
    try:
        return _json.loads(row[0])
    except Exception:
        return []

def _rem_atts_write(rem_id: int, atts: list) -> None:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("UPDATE reminders SET attachments=? WHERE id=? AND user_id=?",
                     (_json.dumps(atts, ensure_ascii=False), rem_id, _cur_uid()))
        conn.commit()
    finally:
        conn.close()

@app.post("/api/reminders/{rem_id}/attach")
async def api_rem_attach(rem_id: int, file: UploadFile = File(...)):
    atts = _rem_atts_read(rem_id)
    if atts is None:
        return {"ok": False, "error": "reminder not found"}
    raw = await file.read()
    if not raw:
        return {"ok": False, "error": "empty file"}
    if len(raw) > _ATTACH_MAX_BYTES:
        return {"ok": False, "error": "file too large (max 20MB)"}
    orig = _safe_filename(file.filename)
    for a in atts:
        if a.get("name") == orig and a.get("size") == len(raw):
            return {"ok": False, "error": "duplicate", "duplicate": True,
                    "message": "\u0424\u0430\u0439\u043b \u0443\u0436\u0435 \u043f\u0440\u0438\u043a\u0440\u0435\u043f\u043b\u0451\u043d"}
    att_id = _uuid.uuid4().hex[:12]
    d = _attach_rem_dir(rem_id)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, att_id + "_" + orig)
    with open(path, "wb") as f:
        f.write(raw)
    meta = {
        "id": att_id, "name": orig, "size": len(raw),
        "mime": file.content_type or "application/octet-stream",
        "uploaded_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
    }
    atts.append(meta)
    _rem_atts_write(rem_id, atts)
    return {"ok": True, "attachment": meta}

@app.get("/api/reminders/{rem_id}/attach/{att_id}")
async def api_rem_attach_get(rem_id: int, att_id: str):
    atts = _rem_atts_read(rem_id)
    if atts is None:
        return JSONResponse({"error": "reminder not found"}, status_code=404)
    meta = next((a for a in atts if a.get("id") == att_id), None)
    if meta is None:
        return JSONResponse({"error": "attachment not found"}, status_code=404)
    path = os.path.join(_attach_rem_dir(rem_id),
                        att_id + "_" + _safe_filename(meta.get("name", "file")))
    if not os.path.exists(path):
        return JSONResponse({"error": "file missing"}, status_code=404)
    return FileResponse(path, media_type=meta.get("mime", "application/octet-stream"),
                        filename=meta.get("name", "file"))

@app.delete("/api/reminders/{rem_id}/attach/{att_id}")
async def api_rem_attach_del(rem_id: int, att_id: str):
    atts = _rem_atts_read(rem_id)
    if atts is None:
        return {"ok": False, "error": "reminder not found"}
    meta = next((a for a in atts if a.get("id") == att_id), None)
    if meta is None:
        return {"ok": False, "error": "not found"}
    path = os.path.join(_attach_rem_dir(rem_id),
                        att_id + "_" + _safe_filename(meta.get("name", "file")))
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
    _rem_atts_write(rem_id, [a for a in atts if a.get("id") != att_id])
    return {"ok": True}

@app.post("/api/todos/{todo_id}/attach")
async def api_todo_attach(todo_id: int, file: UploadFile = File(...)):
    """\u0417\u0430\u0433\u0440\u0443\u0437\u043a\u0430 \u0432\u043b\u043e\u0436\u0435\u043d\u0438\u044f \u043a \u0437\u0430\u0434\u0430\u0447\u0435."""
    todos = _read_json(_TODOS_PATH)
    if not isinstance(todos, dict):
        return {"ok": False, "error": "no todos"}
    todo = _find_todo(todos, todo_id)
    if todo is None:
        return {"ok": False, "error": "todo not found"}
    raw = await file.read()
    if not raw:
        return {"ok": False, "error": "empty file"}
    if len(raw) > _ATTACH_MAX_BYTES:
        return {"ok": False, "error": "file too large (max 20MB)"}
    orig = _safe_filename(file.filename)
    existing = todo.get("attachments") or []
    for a in existing:
        if a.get("name") == orig and a.get("size") == len(raw):
            return {"ok": False, "error": "duplicate", "duplicate": True,
                    "message": "\u0424\u0430\u0439\u043b \u0443\u0436\u0435 \u043f\u0440\u0438\u043a\u0440\u0435\u043f\u043b\u0451\u043d"}
    att_id = _uuid.uuid4().hex[:12]
    d = _attach_todo_dir(todo_id)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, att_id + "_" + orig)
    with open(path, "wb") as f:
        f.write(raw)
    meta = {
        "id": att_id, "name": orig, "size": len(raw),
        "mime": file.content_type or "application/octet-stream",
        "uploaded_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
    }
    atts = todo.get("attachments")
    if not isinstance(atts, list):
        atts = []
    atts.append(meta)
    todo["attachments"] = atts
    _write_json(_TODOS_PATH, todos)
    return {"ok": True, "attachment": meta}

@app.get("/api/todos/{todo_id}/attach/{att_id}")
async def api_todo_attach_get(todo_id: int, att_id: str):
    todos = _read_json(_TODOS_PATH)
    todo = _find_todo(todos, todo_id) if isinstance(todos, dict) else None
    if todo is None:
        return JSONResponse({"error": "todo not found"}, status_code=404)
    meta = next((a for a in (todo.get("attachments") or [])
                 if a.get("id") == att_id), None)
    if meta is None:
        return JSONResponse({"error": "attachment not found"}, status_code=404)
    path = os.path.join(_attach_todo_dir(todo_id),
                        att_id + "_" + _safe_filename(meta.get("name", "file")))
    if not os.path.exists(path):
        return JSONResponse({"error": "file missing"}, status_code=404)
    return FileResponse(path, media_type=meta.get("mime", "application/octet-stream"),
                        filename=meta.get("name", "file"))

@app.delete("/api/todos/{todo_id}/attach/{att_id}")
async def api_todo_attach_del(todo_id: int, att_id: str):
    todos = _read_json(_TODOS_PATH)
    if not isinstance(todos, dict):
        return {"ok": False, "error": "no todos"}
    todo = _find_todo(todos, todo_id)
    if todo is None:
        return {"ok": False, "error": "todo not found"}
    atts = todo.get("attachments") or []
    meta = next((a for a in atts if a.get("id") == att_id), None)
    if meta is None:
        return {"ok": False, "error": "not found"}
    path = os.path.join(_attach_todo_dir(todo_id),
                        att_id + "_" + _safe_filename(meta.get("name", "file")))
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
    todo["attachments"] = [a for a in atts if a.get("id") != att_id]
    _write_json(_TODOS_PATH, todos)
    return {"ok": True}

@app.post("/api/notes/{note_id}/attach")
async def api_note_attach(note_id: int, file: UploadFile = File(...)):
    """Загрузка вложения к заметке."""
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "no notes"}
    note = next((n for n in notes if isinstance(n, dict) and n.get("id") == note_id
                 and _note_owned(n, _cur_uid())), None)
    if note is None:
        return {"ok": False, "error": "note not found"}

    raw = await file.read()
    if not raw:
        return {"ok": False, "error": "empty file"}
    if len(raw) > _ATTACH_MAX_BYTES:
        return {"ok": False, "error": "file too large (max 20MB)"}

    orig = _safe_filename(file.filename)
    # Защита от дубля: тот же файл (имя + размер) уже прикреплён к заметке
    existing = note.get("attachments") or []
    for a in existing:
        if a.get("name") == orig and a.get("size") == len(raw):
            return {"ok": False, "error": "duplicate", "duplicate": True,
                    "message": "\u0424\u0430\u0439\u043b \u0443\u0436\u0435 \u043f\u0440\u0438\u043a\u0440\u0435\u043f\u043b\u0451\u043d"}

    att_id = _uuid.uuid4().hex[:12]
    d = _attach_note_dir(note_id)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, att_id + "_" + orig)
    with open(path, "wb") as f:
        f.write(raw)

    meta = {
        "id": att_id,
        "name": orig,
        "size": len(raw),
        "mime": file.content_type or "application/octet-stream",
        "uploaded_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
    }
    atts = note.get("attachments")
    if not isinstance(atts, list):
        atts = []
    atts.append(meta)
    note["attachments"] = atts
    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "attachment": meta}


def _fix_audio_duration(raw: bytes, ext: str = "webm") -> tuple[bytes, str, str]:
    """Пересобирает аудио через ffmpeg → ogg/opus с корректной длительностью.

    MediaRecorder пишет потоковый WebM без duration в заголовке, из-за чего
    плееры показывают неверное время. Возвращает (bytes, ext, mime).
    При любой ошибке — исходные данные без изменений.
    """
    import subprocess
    src = dst = None
    try:
        fd, src = tempfile.mkstemp(suffix="." + ext)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        fd, dst = tempfile.mkstemp(suffix=".ogg")
        os.close(fd)

        r = subprocess.run(
            ["ffmpeg", "-y", "-i", src, "-c:a", "libopus", "-b:a", "32k", dst],
            capture_output=True, timeout=60,
        )
        if r.returncode == 0 and os.path.getsize(dst) > 0:
            with open(dst, "rb") as f:
                out = f.read()
            return out, "ogg", "audio/ogg"
    except Exception:
        pass
    finally:
        for pth in (src, dst):
            if pth:
                try:
                    os.unlink(pth)
                except OSError:
                    pass
    return raw, ext, "audio/webm"


def _whisper_transcribe(raw: bytes, filename: str) -> str:
    """Транскрибирует аудио через Groq Whisper (httpx + SOCKS-прокси)."""
    import httpx
    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    except Exception:
        return ""
    proxy = _groq_proxy_url()
    try:
        with httpx.Client(proxy=proxy, timeout=90) as c:
            r = c.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {key}"},
                files={"file": (filename, raw, "application/octet-stream")},
                data={"model": "whisper-large-v3", "language": "ru",
                      "response_format": "text"},
            )
        if r.status_code == 200:
            return (r.text or "").strip()
        return ""
    except Exception:
        return ""


@app.post("/api/notes/{note_id}/voice")
async def api_note_voice(note_id: int, file: UploadFile = File(...)):
    """Голосовая заметка: сохраняет аудио как вложение + транскрибирует в текст."""
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "no notes"}
    note = next((n for n in notes if isinstance(n, dict) and n.get("id") == note_id
                 and _note_owned(n, _cur_uid())), None)
    if note is None:
        return {"ok": False, "error": "note not found"}

    raw = await file.read()
    if not raw:
        return {"ok": False, "error": "empty audio"}
    if len(raw) > _ATTACH_MAX_BYTES:
        return {"ok": False, "error": "audio too large"}

    # 1) пересобираем контейнер (корректная длительность) и сохраняем
    src_name = _safe_filename(file.filename or "voice.webm")
    src_ext = (src_name.rsplit(".", 1)[-1] or "webm").lower()
    audio, ext, mime = await asyncio.to_thread(_fix_audio_duration, raw, src_ext)

    att_id = _uuid.uuid4().hex[:12]
    ts = datetime.now(MSK).strftime("%Y%m%d_%H%M%S")
    orig = "voice_" + ts + "." + ext
    d = _attach_note_dir(note_id)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, att_id + "_" + orig)
    with open(path, "wb") as f:
        f.write(audio)

    meta = {
        "id": att_id,
        "name": orig,
        "size": len(audio),
        "mime": mime,
        "uploaded_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
        "voice": True,
    }
    atts = note.get("attachments")
    if not isinstance(atts, list):
        atts = []
    atts.append(meta)
    note["attachments"] = atts

    # 2) транскрибируем
    text = await asyncio.to_thread(_whisper_transcribe, audio, orig)

    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "attachment": meta, "text": text}


@app.get("/api/notes/{note_id}/attach/{att_id}")
async def api_note_attach_get(note_id: int, att_id: str):
    """Скачивание вложения."""
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        raise HTTPException(status_code=404, detail="not found")
    note = next((n for n in notes if isinstance(n, dict) and n.get("id") == note_id
                 and _note_owned(n, _cur_uid())), None)
    if note is None:
        raise HTTPException(status_code=404, detail="not found")
    meta = next((a for a in (note.get("attachments") or []) if a.get("id") == att_id), None)
    if meta is None:
        raise HTTPException(status_code=404, detail="not found")
    path = os.path.join(_attach_note_dir(note_id), att_id + "_" + _safe_filename(meta.get("name", "file")))
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="file missing")
    return FileResponse(path, media_type=meta.get("mime") or "application/octet-stream",
                        filename=meta.get("name") or "file")


@app.delete("/api/notes/{note_id}/attach/{att_id}")
async def api_note_attach_delete(note_id: int, att_id: str):
    """Удаление вложения."""
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "no notes"}
    note = next((n for n in notes if isinstance(n, dict) and n.get("id") == note_id
                 and _note_owned(n, _cur_uid())), None)
    if note is None:
        return {"ok": False, "error": "note not found"}
    atts = note.get("attachments") or []
    meta = next((a for a in atts if a.get("id") == att_id), None)
    if meta is None:
        return {"ok": False, "error": "attachment not found"}

    path = os.path.join(_attach_note_dir(note_id), att_id + "_" + _safe_filename(meta.get("name", "file")))
    try:
        if os.path.exists(path):
            os.unlink(path)
    except OSError:
        pass

    note["attachments"] = [a for a in atts if a.get("id") != att_id]
    _write_json(_NOTES_PATH, notes)
    return {"ok": True}


# ── Undo: отмена последнего действия в Mini App ───────────────────────────
# Своё хранилище (в памяти процесса dashboard), т.к. undo_addon бота держит
# историю в своей памяти — межпроцессно не разделить.
_UNDO_TTL = 300  # 5 минут
_undo_by_uid = {}   # uid → {"kind","data","ts","desc"}; раньше одна на всех — можно было отменить чужое


def _undo_slot(uid=None):
    return _undo_by_uid.setdefault(int(uid if uid is not None else _cur_uid()),
                                   {"kind": None, "data": None, "ts": 0.0, "desc": ""})


def _undo_pending_note_ids():
    """id заметок, которые ещё можно вернуть (у всех пользователей) — их вложения не трогаем."""
    out = set()
    for slot in _undo_by_uid.values():
        if slot.get("kind") == "note_delete" and (time.time() - slot.get("ts", 0)) <= _UNDO_TTL:
            nid = ((slot.get("data") or {}).get("note") or {}).get("id")
            if nid is not None:
                out.add(str(nid))
    return out


def _undo_record(kind: str, data: dict, desc: str = "") -> None:
    _undo_slot().update({"kind": kind, "data": data, "ts": time.time(), "desc": desc})


def _undo_pop():
    slot = _undo_slot()
    if not slot.get("kind"):
        return None
    if (time.time() - slot.get("ts", 0)) > _UNDO_TTL:
        slot.update({"kind": None, "data": None, "ts": 0.0, "desc": ""})
        return None
    action = dict(slot)
    slot.update({"kind": None, "data": None, "ts": 0.0, "desc": ""})
    return action


def _groq_parse_when(text: str) -> dict:
    """Извлекает дату/время из фразы через Groq. Возвращает {'dt': 'YYYY-MM-DD HH:MM', 'text': '...'}.

    Локальный парсер бота (bot_parsers) переиспользовать нельзя — он тянет PTB,
    которого нет в системном python дашборда.
    """
    import httpx
    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    except Exception:
        return {}
    now = datetime.now(MSK)
    prompt = (
        "Ты парсер напоминаний. Сейчас: " + now.strftime("%Y-%m-%d %H:%M") + " (Europe/Moscow, "
        + ["понедельник","вторник","среда","четверг","пятница","суббота","воскресенье"][now.weekday()] + ").\n"
        "Из фразы пользователя извлеки дату/время напоминания и текст.\n"
        "Отвечай ТОЛЬКО JSON без пояснений: {\"dt\": \"YYYY-MM-DD HH:MM\", \"text\": \"суть напоминания\"}\n"
        "Правила:\n"
        "- Если время не указано — ставь 09:00.\n"
        "- Дата всегда в будущем.\n"
        "- В text — только суть, без слов «напомни», «напоминание».\n"
        "- Если дату определить невозможно — верни {\"dt\": null, \"text\": \"вся фраза\"}.\n\n"
        "Фраза: " + text
    )
    try:
        with httpx.Client(proxy=_groq_proxy_url(), timeout=30) as c:
            r = c.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": "openai/gpt-oss-120b",
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                },
            )
        if r.status_code != 200:
            return {}
        content = r.json()["choices"][0]["message"]["content"]
        try:
            return _json.loads(content)
        except Exception:
            # gpt-oss (reasoning): JSON может быть обёрнут в текст/```json
            import re as _re
            _cands = _re.findall(r"\{[^{}]*\}", content)
            for _c in reversed(_cands):
                try:
                    return _json.loads(_c)
                except Exception:
                    continue
            return {}
    except Exception:
        return {}


@app.post("/api/voice_create")
async def api_voice_create(kind: str, file: UploadFile = File(...), request: Request = None):
    """Голосом создать заметку / задачу / напоминание.

    kind: note | todo | reminder. Аудио → Whisper → (для reminder ещё и Groq-парсер даты).
    """
    if kind not in ("note", "todo", "reminder"):
        return {"ok": False, "error": "unknown kind"}

    raw = await file.read()
    if not raw:
        return {"ok": False, "error": "empty audio"}
    if len(raw) > _ATTACH_MAX_BYTES:
        return {"ok": False, "error": "audio too large"}

    src_name = _safe_filename(file.filename or "voice.webm")
    src_ext = (src_name.rsplit(".", 1)[-1] or "webm").lower()
    audio, ext, _mime = await asyncio.to_thread(_fix_audio_duration, raw, src_ext)

    text = await asyncio.to_thread(_whisper_transcribe, audio, "voice." + ext)
    if not text:
        return {"ok": False, "error": "не удалось распознать речь"}

    if kind == "note":
        r = await api_notes_create({"text": text, "tags": []}, request)
        return {"ok": bool(r.get("ok")), "kind": "note", "text": text, "id": r.get("id")}

    if kind == "todo":
        r = await api_todos_create({"text": text, "list": "default"}, request)
        return {"ok": bool(r.get("ok")), "kind": "todo", "text": text, "id": r.get("id")}

    # reminder: нужна дата — просим Groq распарсить
    parsed = await asyncio.to_thread(_groq_parse_when, text)
    dt_s = parsed.get("dt")
    body_text = (parsed.get("text") or text).strip()
    if not dt_s:
        return {"ok": False, "error": "не понял, когда напомнить", "text": text}

    try:
        dt = datetime.strptime(dt_s, "%Y-%m-%d %H:%M").replace(tzinfo=MSK)
    except Exception:
        return {"ok": False, "error": "плохая дата от AI: " + str(dt_s), "text": text}

    r = await api_reminders_create(_RemCreateBody(
        text=body_text,
        datetime=dt.strftime("%Y-%m-%dT%H:%M"),
        kind="once",
    ), request)
    return {"ok": bool(r.get("ok")), "kind": "reminder", "text": body_text,
            "datetime_local": dt.strftime("%Y-%m-%d %H:%M"), "id": r.get("id")}


# ── POS-инструменты: EMV-теги, коды ответа, TLV, RRN ──────────────────────
_EMV_TAGS = {
    "4F": "AID (Application Identifier)",
    "50": "Application Label",
    "57": "Track 2 Equivalent Data",
    "5A": "PAN (номер карты)",
    "5F20": "Cardholder Name",
    "5F24": "Application Expiration Date (YYMMDD)",
    "5F25": "Application Effective Date",
    "5F28": "Issuer Country Code",
    "5F2A": "Transaction Currency Code",
    "5F2D": "Language Preference",
    "5F34": "PAN Sequence Number",
    "82": "AIP (Application Interchange Profile)",
    "84": "DF Name",
    "8A": "Authorisation Response Code",
    "8E": "CVM List",
    "95": "TVR (Terminal Verification Results)",
    "9A": "Transaction Date (YYMMDD)",
    "9B": "TSI (Transaction Status Information)",
    "9C": "Transaction Type",
    "9F02": "Amount, Authorised",
    "9F03": "Amount, Other",
    "9F06": "AID терминала",
    "9F07": "Application Usage Control",
    "9F08": "Application Version Number",
    "9F09": "Application Version Number (Terminal)",
    "9F0D": "IAC — Default",
    "9F0E": "IAC — Denial",
    "9F0F": "IAC — Online",
    "9F10": "Issuer Application Data (IAD)",
    "9F12": "Application Preferred Name",
    "9F1A": "Terminal Country Code",
    "9F1E": "IFD Serial Number",
    "9F21": "Transaction Time (HHMMSS)",
    "9F26": "ARQC / Application Cryptogram",
    "9F27": "CID (Cryptogram Information Data)",
    "9F33": "Terminal Capabilities",
    "9F34": "CVM Results",
    "9F35": "Terminal Type",
    "9F36": "ATC (Application Transaction Counter)",
    "9F37": "Unpredictable Number",
    "9F39": "POS Entry Mode",
    "9F40": "Additional Terminal Capabilities",
    "9F41": "Transaction Sequence Counter",
    "9F53": "Transaction Category Code",
    "9F6E": "Form Factor Indicator",
    "9F7C": "Customer Exclusive Data",
}

_RESP_CODES = {
    "00": ("Одобрено", "ok"),
    "01": ("Обратитесь к эмитенту", "decline"),
    "03": ("Недействительный мерчант", "decline"),
    "04": ("Изъять карту", "decline"),
    "05": ("Отказ (без объяснения)", "decline"),
    "12": ("Недопустимая транзакция", "decline"),
    "13": ("Недопустимая сумма", "decline"),
    "14": ("Недействительный номер карты", "decline"),
    "19": ("Повторите транзакцию", "retry"),
    "30": ("Ошибка формата сообщения", "error"),
    "33": ("Срок действия карты истёк", "decline"),
    "34": ("Подозрение в мошенничестве", "decline"),
    "38": ("Превышено число попыток ввода PIN", "decline"),
    "41": ("Утерянная карта", "decline"),
    "43": ("Украденная карта", "decline"),
    "51": ("Недостаточно средств", "decline"),
    "54": ("Срок действия карты истёк", "decline"),
    "55": ("Неверный PIN", "decline"),
    "57": ("Транзакция не разрешена для карты", "decline"),
    "58": ("Транзакция не разрешена для терминала", "decline"),
    "61": ("Превышен лимит суммы", "decline"),
    "62": ("Ограниченная карта", "decline"),
    "65": ("Превышен лимит числа операций", "decline"),
    "75": ("Превышено число попыток ввода PIN", "decline"),
    "82": ("Ошибка CVV", "decline"),
    "89": ("Ошибка аутентификации", "decline"),
    "91": ("Эмитент недоступен", "retry"),
    "92": ("Невозможно маршрутизировать", "error"),
    "96": ("Системная ошибка", "error"),
    "Z1": ("Офлайн-отказ", "decline"),
    "Z3": ("Офлайн-одобрение", "ok"),
}


def _parse_tlv(hex_str: str) -> list:
    """Разбирает BER-TLV дамп в список {tag, len, value, name}. Поддерживает вложенность."""
    data = "".join(c for c in hex_str.upper() if c in "0123456789ABCDEF")
    if len(data) % 2:
        data = data[:-1]
    out = []
    i = 0
    n = len(data)
    while i + 4 <= n:
        # тег: 1 или 2 байта (если младшие 5 бит первого = 11111)
        t1 = data[i:i + 2]
        try:
            b1 = int(t1, 16)
        except ValueError:
            break
        tag = t1
        i += 2
        if (b1 & 0x1F) == 0x1F:          # многобайтовый тег
            while i + 2 <= n:
                nb = data[i:i + 2]
                tag += nb
                i += 2
                if not (int(nb, 16) & 0x80):
                    break
        if i + 2 > n:
            break
        # длина: короткая или длинная форма (81/82)
        l1 = int(data[i:i + 2], 16)
        i += 2
        if l1 & 0x80:
            nbytes = l1 & 0x7F
            if nbytes == 0 or i + nbytes * 2 > n:
                break
            length = int(data[i:i + nbytes * 2], 16)
            i += nbytes * 2
        else:
            length = l1
        value = data[i:i + length * 2]
        i += length * 2

        constructed = bool(b1 & 0x20)
        item = {
            "tag": tag,
            "len": length,
            "value": value,
            "name": _EMV_TAGS.get(tag, ""),
        }
        if constructed and value:
            item["children"] = _parse_tlv(value)
        out.append(item)
        if length and not value:
            break
    return out


def _decode_rrn(rrn: str) -> dict:
    """Разбор RRN (12 символов).

    ВАЖНО: формат RRN не стандартизирован ISO — каждый эквайер волен нарезать
    12 символов по-своему. Поэтому показываем наиболее распространённую
    трактовку (YDDDHHNNNNNN) и честно помечаем сомнительные значения.
    """
    r = rrn.strip().upper()
    if len(r) != 12:
        return {"ok": False, "error": f"RRN = 12 символов (введено {len(r)})"}
    if not r.isalnum():
        return {"ok": False, "error": "RRN: только буквы и цифры"}

    y, ddd, hh, seq = r[0], r[1:4], r[4:6], r[6:]
    parts = []
    warn = []

    # год
    year_txt = "—"
    if y.isdigit():
        now = datetime.now(MSK)
        decade = (now.year // 10) * 10
        year = decade + int(y)
        if year > now.year:
            year -= 10
        year_txt = str(year)
    else:
        warn.append("первый символ не цифра — год не определить")

    # день года
    date_txt = "—"
    if ddd.isdigit() and 1 <= int(ddd) <= 366 and year_txt != "—":
        dt = datetime(int(year_txt), 1, 1) + timedelta(days=int(ddd) - 1)
        date_txt = dt.strftime("%d.%m.%Y")
    else:
        warn.append(f"день года «{ddd}» вне диапазона 001–366")

    # час
    hour_txt = hh
    if hh.isdigit() and 0 <= int(hh) <= 23:
        hour_txt = f"{int(hh):02d}:xx"
    else:
        hour_txt = f"{hh} (не похоже на час)"
        warn.append(f"позиции 5–6 = «{hh}» — не час; у этого эквайера другая нарезка")

    return {
        "ok": True,
        "rrn": r,
        "date": date_txt,
        "hour": hour_txt,
        "seq": seq,
        "layout": [
            {"pos": "1", "raw": y, "means": "год (последняя цифра)", "value": year_txt},
            {"pos": "2–4", "raw": ddd, "means": "день года", "value": date_txt},
            {"pos": "5–6", "raw": hh, "means": "час", "value": hour_txt},
            {"pos": "7–12", "raw": seq, "means": "счётчик/терминал", "value": seq},
        ],
        "warnings": warn,
        "note": "Формат RRN не закреплён стандартом. Разбивка YDDDHHNNNNNN — самая частая, "
                "но у отдельных эквайеров структура другая (сверяйтесь с их спецификацией).",
    }


# ── Список покупок ────────────────────────────────────────────────────────
_SHOP_PATH = "/root/telegram_bot/Data/shopping.json"


def _shop_load() -> list:
    d = _read_json(_SHOP_PATH)
    return d if isinstance(d, list) else []


def _shop_owned(i, uid) -> bool:
    """Пункт свой (==uid) ИЛИ ничей (None) для owner."""
    if not isinstance(i, dict):
        return False
    ou = i.get("user_id")
    if ou == uid:
        return True
    if ou is None and uid == ADMIN_USER_ID_FOR_REMINDERS:
        return True
    return False

def _shop_next_id(items) -> int:
    return max((i.get("id", 0) for i in items if isinstance(i, dict)), default=0) + 1


_BDAY_GUESTS_PATH = "/root/telegram_bot/Data/bday_guests.txt"

# Тот же набор, что ставит бот в cmd_add_guest.
_GUEST_MENU = [
    {"command": "birthdays", "description": "Дни рождения"},
    {"command": "id", "description": "Мой Telegram ID"},
    {"command": "help", "description": "Помощь"},
]


def _guests_read() -> list:
    """id по строке, '#' — комментарий. Сбой чтения = пустой список."""
    try:
        out = []
        with open(_BDAY_GUESTS_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    try:
                        out.append(int(line))
                    except ValueError:
                        pass
        return sorted(set(out))
    except Exception:
        return []


def _guests_write(ids) -> None:
    """Формат обязан совпадать с birthday_addon._bday_guests_write."""
    lines = ["# гости с доступом к дням рождения (один user_id на строку)"]
    lines += [str(i) for i in sorted(set(ids))]
    with open(_BDAY_GUESTS_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _guest_menu_apply(gid: int, add: bool) -> bool:
    """Ставит/снимает персональное меню гостя. Ошибка НЕ блокирует
    изменение файла — как в боте, где вызов обёрнут в try/except."""
    token = _bot_token()
    if not token:
        return False
    base = "https://api.telegram.org/bot%s/" % token
    scope = {"type": "chat", "chat_id": gid}
    try:
        with httpx.Client(proxy=_groq_proxy_url(), timeout=15) as c:
            if add:
                r = c.post(base + "setMyCommands",
                           json={"commands": _GUEST_MENU, "scope": scope})
            else:
                r = c.post(base + "deleteMyCommands", json={"scope": scope})
        if r.status_code != 200:
            log.warning("guest menu %s for %s -> %s %s",
                        "set" if add else "del", gid, r.status_code, r.text[:200])
            return False
        return True
    except Exception as e:
        log.warning("guest menu %s for %s failed: %r", "set" if add else "del", gid, e)
        return False


@app.get("/api/guests")
async def api_guests_list():
    return {"ok": True, "items": _guests_read()}


@app.post("/api/guests")
async def api_guests_add(body: dict):
    raw = str(body.get("id") or "").strip()
    try:
        gid = int(raw)
    except ValueError:
        return {"ok": False, "error": "id должен быть числом"}
    ids = _guests_read()
    if gid in ids:
        return {"ok": False, "error": "уже в списке"}
    ids.append(gid)
    _guests_write(ids)
    menu = _guest_menu_apply(gid, True)
    return {"ok": True, "items": _guests_read(), "menu": menu}


@app.delete("/api/guests/{gid}")
async def api_guests_del(gid: int):
    ids = _guests_read()
    if gid not in ids:
        return {"ok": False, "error": "не найден"}
    ids = [i for i in ids if i != gid]
    _guests_write(ids)
    menu = _guest_menu_apply(gid, False)
    return {"ok": True, "items": _guests_read(), "menu": menu}


# ── Реестр пользователей (мультипользователь, Этап 1b) ──────────────────────
_USERS_JSON_PATH = "/root/telegram_bot/Data/users.json"
_USERS_OWNER_ID = 507121583
_USERS_LEGACY_GUEST = 993665110
# Должно совпадать с users_registry._ISOLATION_READY в боте.
# Пока False — новые пользователи регистрируются, но НЕ активны (нет изоляции).
_USERS_ISOLATION_READY = True

def _users_read() -> dict:
    try:
        d = _json.loads(open(_USERS_JSON_PATH, encoding="utf-8").read())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def _users_write(d: dict) -> None:
    _dir = os.path.dirname(_USERS_JSON_PATH)
    fd, tmp = tempfile.mkstemp(dir=_dir, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        _json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _USERS_JSON_PATH)

def _user_active(uid: int, info: dict) -> bool:
    """Активен ли пользователь СЕЙЧАС (с учётом предохранителя изоляции)."""
    if uid == _USERS_OWNER_ID:
        return True
    if not _USERS_ISOLATION_READY:
        return uid == _USERS_LEGACY_GUEST
    return True

def _users_list() -> list:
    d = _users_read()
    out = []
    for k, v in d.items():
        try:
            uid = int(k)
        except Exception:
            continue
        out.append({
            "id": uid,
            "name": v.get("name", ""),
            "role": v.get("role", "admin"),
            "active": _user_active(uid, v),
        })
    out.sort(key=lambda x: (x["role"] != "owner", x["id"]))
    return out


@app.get("/api/users")
async def api_users_list():
    return {"ok": True, "items": _users_list(), "isolation_ready": _USERS_ISOLATION_READY}


@app.post("/api/users")
async def api_users_add(body: dict):
    raw = str(body.get("id") or "").strip()
    name = str(body.get("name") or "").strip()
    try:
        uid = int(raw)
    except ValueError:
        return {"ok": False, "error": "id должен быть числом"}
    d = _users_read()
    key = str(uid)
    if key in d:
        return {"ok": False, "error": "уже в списке"}
    import time as _t
    d[key] = {
        "role": "admin",
        "chat_id": None,
        "name": name,
        "added_by": _USERS_OWNER_ID,
        "added_at": _t.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _users_write(d)
    return {"ok": True, "items": _users_list(), "isolation_ready": _USERS_ISOLATION_READY}


@app.delete("/api/users/{uid}")
async def api_users_del(uid: int):
    if uid == _USERS_OWNER_ID:
        return {"ok": False, "error": "владельца нельзя удалить"}
    d = _users_read()
    key = str(uid)
    if key not in d:
        return {"ok": False, "error": "не найден"}
    del d[key]
    _users_write(d)
    return {"ok": True, "items": _users_list(), "isolation_ready": _USERS_ISOLATION_READY}


_RADIO_CACHE = {}
_RADIO_GENRES = {
    "metal": "metal",
    "heavy": "heavy metal",
    "hardrock": "hard rock",
    "punk": "punk",
    "hardcore": "hardcore",
    "industrial": "industrial",
    "rock": "rock",
    "alternative": "alternative",
    "dnb": "drum and bass",
    "dubstep": "dubstep",
    "phonk": "phonk",
    "electronic": "electronic",
    "techno": "techno",
    "house": "house",
    "hardstyle": "hardstyle",
    "edm": "edm",
    "bigroom": "big room",
    "trap": "trap",
    "rap": "rap",
}


@app.get("/api/radio")
async def api_radio(genre: str = "workout"):
    """Станции с radio-browser. Только https — http-поток браузер
    заблокирует как mixed content (Mini App открыт по https)."""
    import time as _t
    tag = _RADIO_GENRES.get(genre, "workout")
    cached = _RADIO_CACHE.get(tag)
    if cached and (_t.time() - cached["ts"]) < 86400:
        return {"ok": True, "genre": genre, "items": cached["items"]}
    try:
        import httpx
        url = ("https://de1.api.radio-browser.info/json/stations/bytag/"
               + tag + "?limit=40&hidebroken=true&order=clickcount&reverse=true")
        def _call():
            with httpx.Client(timeout=20,
                              headers={"User-Agent": "npostnov-bot/1.0"}) as c:
                return c.get(url).json()
        try:
            js = await asyncio.to_thread(_call)
        except Exception:
            def _call_proxy():
                with httpx.Client(proxy=_groq_proxy_url(), timeout=25,
                                  headers={"User-Agent": "npostnov-bot/1.0"}) as c:
                    return c.get(url).json()
            js = await asyncio.to_thread(_call_proxy)
        items = []
        for st in (js or []):
            u = st.get("url_resolved") or st.get("url") or ""
            if not u.startswith("https://"):
                continue
            items.append({
                "name": (st.get("name") or "").strip()[:60],
                "url": u,
                "codec": st.get("codec"),
                "bitrate": st.get("bitrate"),
            })
            if len(items) >= 12:
                break
        if items:
            _RADIO_CACHE[tag] = {"ts": int(_t.time()), "items": items}
        return {"ok": True, "genre": genre, "items": items}
    except Exception as e:
        log.warning("radio fetch failed: %r", e)
        old = _RADIO_CACHE.get(tag)
        return {"ok": bool(old), "genre": genre,
                "items": old["items"] if old else [], "error": str(e)[:120]}


@app.get("/api/counts")
async def api_counts(request: Request = None):
    """Сводка для бейджей вкладок."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    res = {"reminders": 0, "notes": 0, "todos": 0,
           "checks": 0, "birthdays": 0, "shop": 0}
    # Напоминания: как на вкладке — БЕЗ дней рождения (торт 🎂 в тексте).
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT text FROM reminders WHERE user_id = ? AND enabled IN (?, ?)",
            (_cur_uid(), ENABLED_ACTIVE, ENABLED_PAUSED),
        ).fetchall()
        conn.close()
        res["reminders"] = sum(1 for r in rows
                               if "\U0001f382" not in (r["text"] or ""))
    except Exception:
        pass
    try:
        notes = _read_json(_NOTES_PATH)
        if isinstance(notes, list):
            res["notes"] = sum(1 for n in notes if _note_owned(n, _uid))
    except Exception:
        pass
    try:
        todos = _read_json(_TODOS_PATH)
        if isinstance(todos, dict):
            owner = todos.get(str(_uid))
            lists = owner if isinstance(owner, dict) else {}
            n = 0
            for v in lists.values():
                if isinstance(v, list):
                    n += len(v)
            res["todos"] = n
    except Exception:
        pass
    try:
        _, u = _read_checks(_uid)
        res["checks"] = sum(1 for v in u.values() if isinstance(v, list))
    except Exception:
        pass
    # birthdays.json общий с гостями — считаем ТОЛЬКО владельца.
    try:
        b = _read_json("/root/telegram_bot/Data/birthdays.json")
        if isinstance(b, list):
            res["birthdays"] = sum(
                1 for x in b if isinstance(x, dict)
                and x.get("user_id") == _uid)
    except Exception:
        pass
    try:
        res["shop"] = sum(1 for i in _shop_load() if not i.get("done") and _shop_owned(i, _uid))
    except Exception:
        pass
    try:
        res["subs"] = sum(1 for _s in _subs().db_list(_uid) if _s["status"] == "active")
    except Exception:
        pass
    try:
        _sh = _shared().lists_for(_uid)
        res["shared"] = sum(l["open"] for l in _sh["lists"]) + len(_sh["invites"])
    except Exception:
        pass
    return res


@app.get("/api/shop")
async def api_shop_list(request: Request = None):
    """Список покупок."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    items = [i for i in _shop_load() if _shop_owned(i, _uid)]
    active = [i for i in items if not i.get("done")]
    done = [i for i in items if i.get("done")]
    return {"ok": True, "items": active + done,
            "active": len(active), "done": len(done)}


@app.post("/api/shop")
async def api_shop_create(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    text = (body.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    items = _shop_load()
    item = {
        "id": _shop_next_id(items),
        "text": text,
        "done": False,
        "user_id": _uid,
        "created_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
    }
    items.append(item)
    _write_json(_SHOP_PATH, items)
    return {"ok": True, "id": item["id"]}


@app.patch("/api/shop/{item_id}")
async def api_shop_toggle(item_id: int, request: Request = None):
    """Отметить купленным."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    items = _shop_load()
    for i in items:
        if isinstance(i, dict) and i.get("id") == item_id and _shop_owned(i, _uid):
            i["done"] = not i.get("done", False)
            if i["done"]:
                i["done_at"] = datetime.now(MSK).strftime("%Y-%m-%d %H:%M")
            else:
                i.pop("done_at", None)
            _write_json(_SHOP_PATH, items)
            return {"ok": True, "done": i["done"]}
    return {"ok": False, "error": "not found"}


@app.delete("/api/shop/{item_id}")
async def api_shop_delete(item_id: int, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    items = _shop_load()
    victim = next((i for i in items if isinstance(i, dict) and i.get("id") == item_id and _shop_owned(i, _uid)), None)
    if not victim:
        return {"ok": False, "error": "not found"}
    items = [i for i in items if not (isinstance(i, dict) and i.get("id") == item_id and _shop_owned(i, _uid))]
    _write_json(_SHOP_PATH, items)
    _undo_record("shop_delete", {"item": victim},
                 "покупка «" + str(victim.get("text", ""))[:40] + "»")
    return {"ok": True}


@app.post("/api/shop/clear_done")
async def api_shop_clear_done(request: Request = None):
    """Убрать свои купленные."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    items = _shop_load()
    done = [i for i in items if isinstance(i, dict) and i.get("done") and _shop_owned(i, _uid)]
    if not done:
        return {"ok": False, "error": "нечего убирать"}
    left = [i for i in items if not (isinstance(i, dict) and i.get("done") and _shop_owned(i, _uid))]
    _write_json(_SHOP_PATH, left)
    _undo_record("shop_clear", {"items": done}, "куплено: " + str(len(done)))
    return {"ok": True, "count": len(done)}


# ── SUBS v1: подписки и регулярные платежи (вкладка MiniApp «💳 Подписки») ──────
# Логика общая с ботом: /root/telegram_bot/subs_core.py (только stdlib, PTB не тянет).
# Грузим по пути файла, не через sys.path, чтобы не зацепить код бота.
# uid — строго из гейта (request.state.uid), без фолбэка на владельца.
_SUBS_CORE_PATH = "/root/telegram_bot/subs_core.py"
_subs_mod = None
_SUBS_PERIODS = ("month", "year", "week")


def _subs():
    global _subs_mod
    if _subs_mod is None:
        import importlib.util as _ilu
        try:
            _spec = _ilu.spec_from_file_location("subs_core_dash", _SUBS_CORE_PATH)
            _m = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_m)
            _m.DB_PATH = Path(DB_PATH)
            _m.init_db()
        except Exception as _e:
            raise HTTPException(status_code=503,
                                detail="subs_core недоступен: " + type(_e).__name__)
        _subs_mod = _m
    return _subs_mod


def _subs_uid(request) -> int:
    uid = getattr(getattr(request, "state", None), "uid", None)
    if uid is None:
        raise HTTPException(status_code=403, detail="Нет пользователя")
    return int(uid)


def _subs_clean(body: dict) -> tuple[dict | None, str]:
    """Валидация полей из MiniApp. Возвращает (данные, ошибка)."""
    S = _subs()
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 80:
        return None, "Название: от 1 до 80 символов"
    try:
        amount = round(float(str(body.get("amount")).replace(",", ".")), 2)
    except Exception:
        return None, "Сумма не число"
    if not 0 < amount < 10_000_000:
        return None, "Сумма вне диапазона"
    currency = str(body.get("currency") or "RUB").upper()
    if currency not in S.CUR_SIGN:
        return None, "Валюта: RUB, USD или EUR"
    period = str(body.get("period") or "month")
    if period.startswith("days:"):
        try:
            n = int(period[5:])
        except Exception:
            return None, "Период не распознан"
        if not 1 <= n <= 365:
            return None, "Интервал: от 1 до 365 дней"
        period = "days:%d" % n
    elif period not in _SUBS_PERIODS:
        return None, "Период не распознан"

    def _int_or_none(v, lo, hi):
        if v in (None, "", 0, "0"):
            return None
        v = int(v)
        if not lo <= v <= hi:
            raise ValueError
        return v

    try:
        anchor_day = _int_or_none(body.get("anchor_day"), 1, 31)
        anchor_month = _int_or_none(body.get("anchor_month"), 1, 12) if period == "year" else None
        rb = body.get("remind_before", S.DEFAULT_REMIND_BEFORE)
        remind_before = int(S.DEFAULT_REMIND_BEFORE if rb in (None, "") else rb)
    except Exception:
        return None, "День, месяц или напоминание вне диапазона"
    if not 0 <= remind_before <= 30:
        return None, "Напоминание: от 0 до 30 дней"
    next_charge = None
    nc = str(body.get("next_charge") or "").strip()
    if nc:
        from datetime import date as _sd
        try:
            next_charge = _sd.fromisoformat(nc[:10]).isoformat()
        except Exception:
            return None, "Дата «оплачено до» не распознана"
    return {"name": name, "amount": amount, "currency": currency, "period": period,
            "anchor_day": anchor_day, "anchor_month": anchor_month,
            "remind_before": remind_before, "next_charge": next_charge}, ""


def _subs_date_ok(iso, today):
    """«Оплачено до»: не в прошлом и не дальше 15 лет."""
    from datetime import date as _sd
    if not iso:
        return True
    d = _sd.fromisoformat(iso)
    return today <= d <= today.replace(year=today.year + 15)


def _subs_payload(S, uid: int) -> dict:
    today = S.today_for(uid)
    rows = S.db_list(uid)
    items = [S.to_public(s, today) for s in rows]
    up = S.upcoming(rows, today)
    nxt = None
    if up["next"]:
        from datetime import date as _sd
        n = up["next"]
        nxt = {"id": n["id"], "name": n["name"],
               "amount_label": S.fmt_money(n["amount"], n["currency"]),
               "next_label": S.fmt_date(_sd.fromisoformat(n["next_charge"]), today)}
    return {"ok": True, "items": items,
            "active": sum(1 for s in rows if s["status"] == "active"),
            "next": nxt,
            "upcoming_days": S.UPCOMING_DAYS,
            "upcoming": {k: round(v, 2) for k, v in up["total"].items()},
            "upcoming_label": S.fmt_totals(up["total"]),
            "upcoming_count": up["count"]}


@app.get("/api/subs")
async def api_subs_list(request: Request = None):
    uid = _subs_uid(request)
    S = _subs()
    return await asyncio.to_thread(_subs_payload, S, uid)


@app.post("/api/subs/parse")
async def api_subs_parse(body: dict, request: Request = None):
    """Свободный текст → поля формы (без сохранения)."""
    uid = _subs_uid(request)
    S = _subs()
    today = await asyncio.to_thread(S.today_for, uid)
    d = S.parse_sub_text(str(body.get("text") or "")[:300], today)
    if not d:
        return {"ok": False, "error": "Не понял сумму или название"}
    nxt = S.planned_first(d, today)
    return {"ok": True, "item": d, "next_label": S.fmt_date(nxt, today)}


@app.post("/api/subs")
async def api_subs_create(body: dict, request: Request = None):
    uid = _subs_uid(request)
    S = _subs()
    d, err = _subs_clean(body)
    if not d:
        return {"ok": False, "error": err}
    today = await asyncio.to_thread(S.today_for, uid)
    if not _subs_date_ok(d["next_charge"], today):
        return {"ok": False, "error": "«Оплачено до»: дата от сегодня до +15 лет"}
    try:
        sid = await asyncio.to_thread(S.db_add, uid, d, today)
    except ValueError:
        return {"ok": False, "error": "Лимит %d подписок" % S.MAX_SUBS_PER_USER}
    return {"ok": True, "id": sid}


@app.patch("/api/subs/{sub_id}")
async def api_subs_edit(sub_id: int, body: dict, request: Request = None):
    """Правка: название, сумма, за сколько дней напоминать, «оплачено до»."""
    uid = _subs_uid(request)
    S = _subs()
    cur = await asyncio.to_thread(S.db_get, uid, sub_id)
    if not cur:
        return {"ok": False, "error": "not found"}
    merged = {**cur, **{k: v for k, v in body.items()
                        if k in ("name", "amount", "remind_before", "next_charge")}}
    d, err = _subs_clean(merged)
    if not d:
        return {"ok": False, "error": err}
    fields = dict(name=d["name"], amount=d["amount"], remind_before=d["remind_before"],
                  remind_state="")
    if d["next_charge"] and d["next_charge"] != cur["next_charge"]:
        today = await asyncio.to_thread(S.today_for, uid)
        if not _subs_date_ok(d["next_charge"], today):
            return {"ok": False, "error": "«Оплачено до»: дата от сегодня до +15 лет"}
        fields["next_charge"] = d["next_charge"]
    await asyncio.to_thread(S.db_update, uid, sub_id, **fields)
    return {"ok": True}


@app.post("/api/subs/{sub_id}/action")
async def api_subs_action(sub_id: int, body: dict, request: Request = None):
    """paid | pause | resume | cancel."""
    uid = _subs_uid(request)
    S = _subs()
    act = str(body.get("action") or "")
    s = await asyncio.to_thread(S.db_get, uid, sub_id)
    if not s:
        return {"ok": False, "error": "not found"}
    today = await asyncio.to_thread(S.today_for, uid)
    if act == "paid":
        nxt = await asyncio.to_thread(S.mark_paid, uid, sub_id, today)
        return {"ok": True, "next_label": S.fmt_date(nxt, today)}
    if act == "pause":
        await asyncio.to_thread(S.db_update, uid, sub_id, status="paused")
    elif act == "resume":
        from datetime import date as _sd
        nxt = S.roll_forward(_sd.fromisoformat(s["next_charge"]), today, s["period"],
                             s["anchor_day"], s["anchor_month"])
        await asyncio.to_thread(S.db_update, uid, sub_id, status="active",
                                next_charge=nxt.isoformat(), remind_state="")
    elif act == "cancel":
        await asyncio.to_thread(S.db_update, uid, sub_id, status="cancelled")
    else:
        return {"ok": False, "error": "unknown action"}
    return {"ok": True}


@app.delete("/api/subs/{sub_id}")
async def api_subs_delete(sub_id: int, request: Request = None):
    uid = _subs_uid(request)
    S = _subs()
    ok = await asyncio.to_thread(S.db_delete, uid, sub_id)
    return {"ok": True} if ok else {"ok": False, "error": "not found"}



# ── SHARED v1: общие списки (вкладка MiniApp «👥 Общие») ─────────────────────
# Логика общая с ботом: /root/telegram_bot/shared_core.py (только stdlib).
# Доступ к любому списку/пункту проверяет ядро (require_member) — роут только
# передаёт uid из гейта. Нет членства → 403.
_SHARED_CORE_PATH = "/root/telegram_bot/shared_core.py"
_shared_mod = None


def _shared():
    global _shared_mod
    if _shared_mod is None:
        import importlib.util as _ilu
        try:
            _spec = _ilu.spec_from_file_location("shared_core_dash", _SHARED_CORE_PATH)
            _m = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_m)
            _m.DB_PATH = Path(DB_PATH)
            _m.USERS_PATH = Path("/root/telegram_bot/Data/users.json")
            _m.init_db()
        except Exception as _e:
            raise HTTPException(status_code=503,
                                detail="shared_core недоступен: " + type(_e).__name__)
        _shared_mod = _m
    return _shared_mod


def _shared_uid(request) -> int:
    uid = getattr(getattr(request, "state", None), "uid", None)
    if uid is None:
        raise HTTPException(status_code=403, detail="Нет пользователя")
    return int(uid)


async def _shared_call(fn, *args):
    """Вызов ядра в потоке + единая обработка ошибок."""
    S = _shared()
    try:
        return True, await asyncio.to_thread(fn, *args)
    except S.AccessDenied as e:
        raise HTTPException(status_code=403, detail=str(e))
    except S.Conflict as e:
        return False, {"ok": False, "conflict": True, "error": str(e)}
    except (S.NotFound, ValueError) as e:
        return False, {"ok": False, "error": str(e)}


# роуты пунктов ДО /api/shared/{list_id}: иначе «items» уйдёт в list_id → 422
@app.patch("/api/shared/items/{item_id}")
async def api_shared_item(item_id: int, body: dict, request: Request = None):
    """{"done": true|false} — явная отметка; {"text": "...", "version": N} — правка."""
    uid = _shared_uid(request)
    S = _shared()
    if "done" in body:
        ok, r = await _shared_call(S.set_done, item_id, uid, bool(body.get("done")))
        return {"ok": True, **r} if ok else r
    if "text" in body:
        v = body.get("version")
        ok, r = await _shared_call(S.edit_item, item_id, uid, str(body.get("text") or ""),
                                   int(v) if v not in (None, "") else None)
        return {"ok": True, "version": r} if ok else r
    return {"ok": False, "error": "нечего менять"}


@app.delete("/api/shared/items/{item_id}")
async def api_shared_item_delete(item_id: int, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().delete_item, item_id, uid)
    return {"ok": True} if ok else r


@app.get("/api/shared")
async def api_shared_lists(request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().lists_for, uid)
    return {"ok": True, **r} if ok else r


@app.post("/api/shared")
async def api_shared_create(body: dict, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().create_list, uid, str(body.get("title") or ""),
                               str(body.get("kind") or "shop"))
    return {"ok": True, "id": r} if ok else r


@app.get("/api/shared/{list_id}")
async def api_shared_detail(list_id: int, rev: int = -1, request: Request = None):
    """?rev=N — если список не менялся, отвечаем коротко (для опроса раз в 15 с)."""
    uid = _shared_uid(request)
    S = _shared()
    ok, cur = await _shared_call(S.list_rev, list_id, uid)
    if not ok:
        return cur
    if rev == cur:
        return {"ok": True, "unchanged": True, "rev": cur}
    ok, r = await _shared_call(S.list_detail, list_id, uid)
    return {"ok": True, **r} if ok else r


@app.patch("/api/shared/{list_id}")
async def api_shared_update(list_id: int, body: dict, request: Request = None):
    """title (владелец) и/или muted (свои уведомления)."""
    uid = _shared_uid(request)
    S = _shared()
    if "title" in body:
        ok, r = await _shared_call(S.rename_list, list_id, uid, str(body.get("title") or ""))
        if not ok:
            return r
    if "muted" in body:
        ok, r = await _shared_call(S.set_muted, list_id, uid, bool(body.get("muted")))
        if not ok:
            return r
    return {"ok": True}


@app.delete("/api/shared/{list_id}")
async def api_shared_archive(list_id: int, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().archive_list, list_id, uid)
    return {"ok": True} if ok else r


@app.post("/api/shared/{list_id}/items")
async def api_shared_add(list_id: int, body: dict, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().add_items, list_id, uid, [str(body.get("text") or "")])
    return {"ok": True, "ids": r} if ok else r


@app.post("/api/shared/{list_id}/clear_done")
async def api_shared_clear(list_id: int, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().clear_done, list_id, uid)
    return {"ok": True, "count": r} if ok else r


@app.get("/api/shared/{list_id}/invitable")
async def api_shared_invitable(list_id: int, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().invitable, list_id, uid)
    return {"ok": True, "items": r} if ok else r


@app.post("/api/shared/{list_id}/invite")
async def api_shared_invite(list_id: int, body: dict, request: Request = None):
    uid = _shared_uid(request)
    try:
        target = int(body.get("uid"))
    except Exception:
        return {"ok": False, "error": "кого приглашать?"}
    ok, r = await _shared_call(_shared().invite, list_id, uid, target)
    return {"ok": True} if ok else r


@app.post("/api/shared/{list_id}/respond")
async def api_shared_respond(list_id: int, body: dict, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().respond_invite, list_id, uid, bool(body.get("accept")))
    return {"ok": True} if ok else r


@app.post("/api/shared/{list_id}/leave")
async def api_shared_leave(list_id: int, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().leave, list_id, uid)
    return {"ok": True} if ok else r


@app.delete("/api/shared/{list_id}/members/{target}")
async def api_shared_kick(list_id: int, target: int, request: Request = None):
    uid = _shared_uid(request)
    ok, r = await _shared_call(_shared().remove_member, list_id, uid, target)
    return {"ok": True} if ok else r



# ── PAGEWATCH v1: слежение за страницей/ценой (вкладка MiniApp «👁 Слежение») ─────
# Логика и безопасное скачивание (SSRF) — /root/telegram_bot/watch_core.py (stdlib).
# Проверки по расписанию и рассылку делает бот; здесь — создание, «проверить сейчас»,
# пауза/интервал/удаление. Всё строго по uid из гейта.
_WATCH_CORE_PATH = "/root/telegram_bot/watch_core.py"
_watch_mod = None


def _watch():
    global _watch_mod
    if _watch_mod is None:
        import importlib.util as _ilu
        try:
            _spec = _ilu.spec_from_file_location("watch_core_dash", _WATCH_CORE_PATH)
            _m = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_m)
            _m.DB_PATH = Path(DB_PATH)
            _m.init_db()
        except Exception as _e:
            raise HTTPException(status_code=503,
                                detail="watch_core недоступен: " + type(_e).__name__)
        _watch_mod = _m
    return _watch_mod


def _watch_uid(request) -> int:
    uid = getattr(getattr(request, "state", None), "uid", None)
    if uid is None:
        raise HTTPException(status_code=403, detail="Нет пользователя")
    return int(uid)


def _watch_pub(W, w: dict) -> dict:
    from urllib.parse import urlsplit as _us
    return {**{k: w.get(k) for k in ("id", "url", "title", "mode", "selector", "op", "threshold",
                                     "interval_min", "currency", "last_value", "last_num",
                                     "last_error", "fail_count", "status", "history")},
            "host": _us(w["url"]).hostname or "",
            "checked": W.ago(w.get("last_check")),
            "changed": W.ago(w.get("last_change")) if w.get("last_change") else "",
            "interval_label": W.interval_label(w["interval_min"]),
            "threshold_label": W._fmt_num(w["threshold"]) if w.get("threshold") is not None else ""}


# ── WATCHDEMO v1: тестовый товар для проверки «👁 Слежения» ──────────────────────────
# GET /api/demo/shop?item=… — открытая страница (сторож скачивает её без initData) с ценой в JSON-LD,
# как у настоящего магазина. Цена меняется при каждом открытии по кругу — так видно все ветки
# условия «ниже 5000»: выше порога — тишина, упала ниже — 📉, ещё ниже — 📉, подросла, но ниже — тишина.
# Никаких данных пользователя, только счётчик открытий в памяти.
_DEMO_PRICES = (5400, 5200, 4900, 4700, 4800, 4500, 5300)
_DEMO_STEP: dict = {}


@app.get("/api/demo/shop", response_class=HTMLResponse)
async def api_demo_shop(item: str = "1"):
    import html as _dh
    import json as _dj
    import re as _dre
    key = _dre.sub(r"[^\w-]", "", str(item or "1"))[:24] or "1"
    if key not in _DEMO_STEP and len(_DEMO_STEP) >= 200:
        _DEMO_STEP.clear()
    i = _DEMO_STEP.get(key, 0)
    _DEMO_STEP[key] = i + 1
    n = len(_DEMO_PRICES)
    price = _DEMO_PRICES[i % n]
    fmt = lambda v: f"{v:,}".replace(",", " ")
    seq = " → ".join(("<b>" + fmt(v) + "</b>") if j == i % n else fmt(v) for j, v in enumerate(_DEMO_PRICES))
    name = f"Тестовый товар №{key}"
    ld = {"@context": "https://schema.org", "@type": "Product", "name": name,
          "offers": {"@type": "Offer", "price": price, "priceCurrency": "RUB",
                     "availability": "https://schema.org/InStock"}}
    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_dh.escape(name)}</title>
<script type="application/ld+json">{_dj.dumps(ld, ensure_ascii=False)}</script>
<style>body{{font-family:system-ui,sans-serif;max-width:520px;margin:40px auto;padding:0 16px;color:#222}}
.p{{font-size:40px;font-weight:700;margin:12px 0}}.s{{color:#777;font-size:14px;line-height:1.6}}</style></head>
<body><h1>{_dh.escape(name)}</h1><div class="p">{fmt(price)} ₽</div>
<div class="s">Тестовая страница для «👁 Слежения». Цена меняется при каждом открытии, по кругу:<br>{seq} ₽<br>
Открытие №{i + 1}.</div></body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@app.get("/api/watch")
async def api_watch_list(request: Request = None):
    uid = _watch_uid(request)
    W = _watch()
    rows = await asyncio.to_thread(W.list_for, uid)
    return {"ok": True, "items": [_watch_pub(W, w) for w in rows],
            "intervals": [{"value": m, "label": W.interval_label(m)} for m in W.INTERVALS],
            "default_interval": W.DEFAULT_INTERVAL}


@app.post("/api/watch")
async def api_watch_create(body: dict, request: Request = None):
    """{url, cond?: "ниже 5000", interval?: мин, selector?: css} — открыть страницу и начать следить."""
    uid = _watch_uid(request)
    W = _watch()
    url = str(body.get("url") or "").strip()
    selector = str(body.get("selector") or "").strip()[:200]
    try:
        op, thr = W.parse_condition(str(body.get("cond") or ""))
        interval = int(body.get("interval") or W.DEFAULT_INTERVAL)
        mode = "selector" if selector and not op else "auto"
        snap = await asyncio.to_thread(W.snapshot, url, mode, selector)
        if op and snap["mode"] != "price":
            return {"ok": False, "error": "условие «ниже/выше» работает только с ценой, а цену на странице не нашёл"}
        wid = await asyncio.to_thread(W.create, uid, url, snap, op, thr, interval, selector)
    except (W.FetchError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    w = await asyncio.to_thread(W.get, uid, wid)
    w["history"] = []
    return {"ok": True, "id": wid, "item": _watch_pub(W, w),
            "note": "" if snap["mode"] == "price" else "Цены нет — слежу за текстом."}


@app.post("/api/watch/{wid}/check")
async def api_watch_check(wid: int, request: Request = None):
    uid = _watch_uid(request)
    W = _watch()
    if not await asyncio.to_thread(W.get, uid, wid):
        return {"ok": False, "error": "not found"}
    r = await asyncio.to_thread(W.check, wid)
    return {"ok": True, **r}


@app.patch("/api/watch/{wid}")
async def api_watch_update(wid: int, body: dict, request: Request = None):
    """status (active/paused), interval (мин), cond («ниже 5000» или пусто — снять условие)."""
    uid = _watch_uid(request)
    W = _watch()
    cur = await asyncio.to_thread(W.get, uid, wid)
    if not cur:
        return {"ok": False, "error": "not found"}
    f = {}
    try:
        if "status" in body:
            f["status"] = str(body["status"])
        if "interval" in body:
            f["interval_min"] = int(body["interval"])
        if "cond" in body:
            op, thr = W.parse_condition(str(body.get("cond") or ""))
            if op and cur["mode"] != "price":
                return {"ok": False, "error": "условие — только для цены"}
            f["op"], f["threshold"] = op, thr
        await asyncio.to_thread(W.update, uid, wid, **f)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True}


@app.delete("/api/watch/{wid}")
async def api_watch_delete(wid: int, request: Request = None):
    uid = _watch_uid(request)
    ok = await asyncio.to_thread(_watch().delete, uid, wid)
    return {"ok": True} if ok else {"ok": False, "error": "not found"}



# ── RECALL v1: «🧠 Спроси свои заметки» ──────────────────────────────────────
# Поиск и модель живут в боте (recall_addon, модель уже в его памяти) —
# dashboard только пересылает вопрос на 127.0.0.1:9102/recall с uid из гейта
# и ключом HMAC от токена бота (чужой процесс на сервере без ключа не спросит).
_RECALL_URL = "http://127.0.0.1:9102/recall"


def _recall_key() -> str:
    tok = _bot_token()
    return hmac.new(tok.encode(), b"recall-v1", hashlib.sha256).hexdigest() if tok else ""


@app.post("/api/recall")
async def api_recall(body: dict, request: Request = None):
    import httpx
    uid = getattr(getattr(request, "state", None), "uid", None)
    if uid is None:
        raise HTTPException(status_code=403, detail="Нет пользователя")
    q = " ".join(str(body.get("q") or "").split())[:500]
    if not q:
        return {"ok": False, "error": "Задай вопрос"}
    try:
        async with httpx.AsyncClient(timeout=70, trust_env=False) as c:
            r = await c.post(_RECALL_URL, json={"uid": int(uid), "q": q},
                             headers={"X-Recall-Key": _recall_key()})
        if r.status_code == 200:
            return r.json()
        return {"ok": False, "error": f"бот ответил {r.status_code}"}
    except Exception as e:
        return {"ok": False, "error": "бот недоступен: " + type(e).__name__}



# ── AI-Ops: очистка журнала (UXPACK v1) ──────────────────────────────────────
@app.post("/api/aiops/clear")
async def api_aiops_clear(request: Request = None):
    """Журнал в «Системе» — с нуля. Старый файл сохраняется как reports.cleared.jsonl."""
    if getattr(getattr(request, "state", None), "uid", None) != _ADMIN_USER_ID:
        raise HTTPException(status_code=403, detail="Только для владельца")
    try:
        _f = _AIOPS_DIR / "reports.jsonl"
        if _f.exists():
            _f.replace(_AIOPS_DIR / "reports.cleared.jsonl")
        return {"ok": True}
    except Exception as _e:
        return {"ok": False, "error": str(_e)[:200]}


# ── WORDS v1: «📚 Словарь» в MiniApp (тот же words.json, что /word в боте) ─────
# words.json — общий плоский список без владельца, поэтому вкладка только для owner.
_WORDS_PATH = "/root/telegram_bot/Data/words.json"


def _words_owner(request):
    if getattr(getattr(request, "state", None), "uid", None) != _ADMIN_USER_ID:
        raise HTTPException(status_code=403, detail="Словарь только для владельца")


def _words_load() -> list:
    d = _read_json(_WORDS_PATH)
    return [w for w in d if isinstance(w, dict) and str(w.get("word") or "").strip()] if isinstance(d, list) else []


def _words_save(words: list) -> None:
    import os as _wo
    import tempfile as _wt
    fd, tmp = _wt.mkstemp(dir=_wo.path.dirname(_WORDS_PATH), suffix=".tmp")
    with _wo.fdopen(fd, "w", encoding="utf-8") as f:
        _mjson.dump(words, f, ensure_ascii=False, indent=2)
    _wo.replace(tmp, _WORDS_PATH)


def _words_find(words, word):
    w = word.strip().lower()
    return next((x for x in words if str(x.get("word", "")).strip().lower() == w), None)


def _word_explain_ai(word: str) -> dict:
    """Запасной путь, если слова нет в Викисловаре: ИИ со строгим промптом. ValueError — понятная ошибка
    (в т.ч. «такого слова нет — может, «…»?»)."""
    import httpx
    import re as _wre
    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    except Exception:
        raise ValueError("нет ключа Groq")
    prompt = (f"Слово или выражение: «{word}».\n"
              "Ты — составитель толкового словаря русского языка (как Ожегов, Ефремова). "
              "Если такого слова в русском языке нет или оно написано с ошибкой — ответь "
              '{"exists": false, "suggest": "правильное написание или пустая строка"}. '
              "Иначе дай точное словарное толкование: все основные значения, нумеруя «1) … 2) …», с пометами "
              "(разг., книжн., устар., перен., спец.), без выдумок; не расширяй и не сужай значение. "
              "Пример — короткое естественное предложение. Синонимы — только точные. Формат строго JSON без markdown:\n"
              '{"exists": true, "definition": "…", "example": "…", "synonyms": ["…"]}')
    try:
        with httpx.Client(proxy=_groq_proxy_url(), timeout=45) as c:
            r = c.post("https://api.groq.com/openai/v1/chat/completions",
                       headers={"Authorization": f"Bearer {key}"},
                       json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": prompt}],
                             "max_tokens": 900, "temperature": 0})
    except Exception as e:
        raise ValueError("Groq недоступен: " + type(e).__name__)
    if r.status_code != 200:
        raise ValueError(f"Groq ответил {r.status_code}")
    raw = (r.json()["choices"][0]["message"]["content"] or "").replace("```json", "").replace("```", "")
    for cand in reversed(_wre.findall(r"\{.*\}", raw, _wre.S)):
        try:
            j = _mjson.loads(cand)
        except Exception:
            continue
        if j.get("exists") is False:
            sug = str(j.get("suggest") or "").strip()
            raise ValueError("такого слова нет" + (f" — может, «{sug}»?" if sug else ""))
        syn = j.get("synonyms") or []
        return {"definition": str(j.get("definition") or "").strip(),
                "example": str(j.get("example") or "").strip(),
                "synonyms": [str(x).strip() for x in syn if str(x).strip()][:8] if isinstance(syn, list) else []}
    raise ValueError("не понял ответ ИИ")


# RUDICT v1: значения — из Викисловаря (модуль бота ru_dict.py), ИИ — только если в словаре нет
_RU_DICT_PATH = "/root/telegram_bot/ru_dict.py"
_WORD_FIELDS = ("definition", "example", "example_src", "synonyms", "senses", "source", "url", "ai")


def _ru_dict():
    import importlib.util
    import sys as _s
    m = _s.modules.get("ru_dict")
    if m is not None and getattr(m, "__file__", "") == _RU_DICT_PATH:
        return m
    spec = importlib.util.spec_from_file_location("ru_dict", _RU_DICT_PATH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    _s.modules["ru_dict"] = m
    return m


def _word_lookup(word: str) -> dict:
    """Викисловарь; при недоступности — {"found": False}. Отдельно, чтобы тесты подменяли."""
    try:
        return _ru_dict().lookup(word, proxy=_groq_proxy_url())
    except Exception as e:
        log.warning("ru_dict: %r", e)
        return {"found": False, "suggestions": [], "error": type(e).__name__}


def _word_explain(word: str) -> dict:
    """Значение слова → поля записи + word (как в словаре) + corrected_from. ValueError — понятная ошибка."""
    res = _word_lookup(word)
    if res.get("found"):
        f = _ru_dict().entry_fields(res)
        f.update({"ai": False, "word": res["word"], "corrected_from": res["query"] if res.get("corrected") else ""})
        return f
    sugg = res.get("suggestions") or []
    w2 = sugg[0] if sugg else word
    f = _word_explain_ai(w2)
    f.update({"ai": True, "source": "", "url": "", "senses": [], "example_src": "", "word": w2,
              "corrected_from": word if sugg and w2.lower() != word.lower() else ""})
    return f


def _word_apply(item: dict, info: dict) -> dict:
    for k in _WORD_FIELDS:
        item.pop(k, None)
    item.update({k: info[k] for k in _WORD_FIELDS if k in info})
    item.pop("own", None)
    return item


# ── SPELLTAB v1: вкладка «✍️ Правописание» — ИИ + Яндекс.Спеллер, мат тоже проверяется ──
_SPELL_CACHE = {}
_SPELL_CACHE_MAX = 500
import re as _re_spell


def _spell_yandex(text: str):
    """Яндекс.Спеллер: [{"word": "превет", "s": ["привет"]}]. None — сервис не ответил.
    Ходим напрямую (сервер в РФ); не знает многих нецензурных и редких слов."""
    import httpx
    try:
        with httpx.Client(timeout=6) as c:
            r = c.get("https://speller.yandex.net/services/spellservice.json/checkText",
                      params={"text": text, "lang": "ru,en", "options": 0})
        if r.status_code != 200:
            return None
        return [{"word": str(e.get("word", "")), "s": [str(x) for x in (e.get("s") or [])][:5]}
                for e in (r.json() or []) if isinstance(e, dict)]
    except Exception:
        return None


def _spell_prompt(text: str, hint) -> str:
    if hint is None:
        h = "недоступна"
    elif not hint:
        h = "ошибок не нашёл"
    else:
        h = "; ".join(f"«{e['word']}» → {', '.join(e['s']) or 'нет вариантов'}" for e in hint)
    # SPELLMEAN v4: спорные места из выверенного списка — называем ИИ прямо, иначе он их пропускает
    # («он пришол во время» → исправлял только «пришол», а нужно и «вовремя»)
    spots = _spell_pair_hints(text)
    sp = ("Спорные места в тексте — проверь каждое ПО СМЫСЛУ фразы и исправь, если написание не подходит: "
          + "; ".join(spots) + ".\n\n") if spots else ""
    return (
        f"Ты — корректор русской орфографии. Проверь написание: «{text}».\n\n" + sp +
        "Это может быть ЛЮБОЕ слово русского языка, в том числе нецензурное (обсценная лексика, мат), "
        "грубое, жаргонное, сленговое или просторечное. Это нормальная часть языка: проверяй такие слова "
        "так же строго, как обычные, пиши их полностью — без звёздочек, сокращений и замен на мягкие "
        "синонимы, не отказывайся и не делай замечаний о лексике. У мата есть нормативное написание "
        "(например: «пиздец», «ёбаный», «охуеть», «блядь», «хуйня», «заебись») — сверяйся с ним.\n\n"
        f"Подсказка Яндекс.Спеллера: {h}. Он не знает многих нецензурных и редких слов — "
        "не доверяй ему слепо.\n\n"
        "Правила ответа:\n"
        "1. Написано верно → correct=true, variants=[].\n"
        "2. ЗАВИСИТ ОТ ЗНАЧЕНИЯ. Если слово или сочетание звучит одинаково (или почти), а пишется по-разному "
        "в разных значениях — заполни meanings: КАЖДОЕ написание отдельно (что бы / чтобы, а не «не то, чтобы» / "
        "«чтобы»), с объяснением, когда так пишут, и коротким живым примером-предложением. В meanings — "
        "только сами спорные слова (2–3 слова), не вся фраза. Сюда относятся: предлоги и сочетания "
        "(в течение дня / в течении реки, вследствие дождя / в следствии по делу, ввиду опасности / "
        "иметь в виду, насчёт встречи / на счёт в банке, в продолжение разговора / в продолжении романа), "
        "слитно/раздельно (также/так же, тоже/то же, чтобы/что бы, зато/за то, итак/и так, оттого/от того, "
        "причём/при чём), не/ни, -тся/-ться, паронимы (компания/кампания, надеть/одеть, представить/предоставить, "
        "абонент/абонемент), созвучные слова (прибывать/пребывать, развевается/развивается, придел/предел, "
        "полоскать/поласкать). Проверяемое написание при этом может быть верным "
        "(correct=true) — meanings всё равно заполни. Если двух вариантов нет — meanings=[].\n"
        "3. Есть ошибка → correct=false; variants — правильные варианты, самый вероятный первым, у каждого "
        "короткое пояснение note (значение, если вариантов несколько). Если проверяется фраза — "
        "в variants РОВНО ОДИН вариант: исправленная фраза целиком (не отдельные слова, не другие формы).\n"
        "4. comment — одно-два предложения: какое правило нарушено (пре-/при-, -тся/-ться, ъ/ь, "
        "безударная гласная, н/нн и т.п.) или пусто.\n"
        "5. obscene=true, если слово (или его исправленный вариант) нецензурное.\n"
        "6. Пунктуация во фразе — строго по Розенталю, ничего не выдумывай. Внутри составных союзов и "
        "сочетаний запятая НЕ ставится: «не то чтобы», «не то что», «потому что» (если не расчленён), "
        "«так как», «как будто», «так что», «прежде чем», «как только», «несмотря на то что» (если не "
        "расчленён), «во что бы то ни стало», «как ни в чём не бывало». Не уверен, нужна ли запятая, — "
        "оставь как есть. Исправляй только то, в чём уверен.\n"
        "7. Буква «ё» необязательна: «е» вместо «ё» (все-таки, пришел, еще) — НЕ ошибка, из-за неё correct=false "
        "не ставь и в comment это не упоминай. В своих вариантах и примерах пиши с «ё».\n"
        "8. Исправляй МИНИМАЛЬНО: меняй только то, что нарушает правило (буквы, слитно/раздельно, дефис, "
        "запятые). Не переписывай фразу, не заменяй допустимые слова и конструкции на «более литературные» "
        "(«во время того как», «после того как» — допустимы). Стилистический совет — только в comment "
        "словами «лучше: …», и из-за него correct=false не ставь.\n"
        "9. Прежде чем ответить, перепроверь каждый вариант, каждое объяснение и каждый пример: "
        "пример сам должен быть написан без ошибок.\n\n"
        "Пример для «в течении»: correct=true, meanings=[{\"word\": \"в течение\", \"when\": \"предлог времени — "
        "«на протяжении», на конце е\", \"example\": \"Отвечу в течение дня.\"}, {\"word\": \"в течении\", "
        "\"when\": \"существительное «течение» с предлогом — о движении воды, ходе событий\", "
        "\"example\": \"В течении реки есть пороги.\"}].\n\n"
        'Ответь СТРОГО одним JSON: {"correct": true|false, "variants": [{"word": "...", "note": "..."}], '
        '"meanings": [{"word": "...", "when": "...", "example": "..."}], "comment": "...", "obscene": true|false}'
    )


def _spell_llm(text: str, hint):
    """→ dict от ИИ. ValueError — понятная ошибка. Отдельная функция: тесты её подменяют."""
    import httpx
    try:
        key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    except Exception:
        raise ValueError("нет ключа Groq")
    # SPELLMEAN v2: модель рассуждает подробно (high) — на запятых и слитно/раздельно ошибается
    # заметно реже; рассуждение входит в max_tokens, поэтому запас. Не принят параметр — повтор без него.
    payload = {"model": "openai/gpt-oss-120b", "temperature": 0.1, "max_tokens": 6000,
               "reasoning_effort": "high", "response_format": {"type": "json_object"},
               "messages": [{"role": "user", "content": _spell_prompt(text, hint)}]}
    try:
        with httpx.Client(proxy=_groq_proxy_url(), timeout=60) as c:
            r = c.post("https://api.groq.com/openai/v1/chat/completions",
                       headers={"Authorization": f"Bearer {key}"}, json=payload)
            if r.status_code == 400 and "reasoning" in r.text.lower():
                payload.pop("reasoning_effort")
                r = c.post("https://api.groq.com/openai/v1/chat/completions",
                           headers={"Authorization": f"Bearer {key}"}, json=payload)
    except Exception as e:
        raise ValueError("Groq недоступен: " + type(e).__name__)
    if r.status_code != 200:
        raise ValueError(f"Groq ответил {r.status_code}")
    try:
        return _quick_json(r.json()["choices"][0]["message"]["content"] or "")
    except Exception:
        raise ValueError("не понял ответ ИИ")


def _spell_clean_variants(raw, text):
    out, seen = [], set()
    for v in raw or []:
        if isinstance(v, str):
            v = {"word": v, "note": ""}
        if not isinstance(v, dict):
            continue
        w = " ".join(str(v.get("word") or "").split())[:120]
        if not w or w.lower() in seen or w.lower() == text.lower():
            continue
        seen.add(w.lower())
        out.append({"word": w, "note": " ".join(str(v.get("note") or "").split())[:200]})
    return out[:6]


def _spell_clean_meanings(raw):
    """SPELLMEAN v1: разные написания в разных значениях — [{word, when, example}], не больше 5."""
    out, seen = [], set()
    for m in raw or []:
        if not isinstance(m, dict):
            continue
        w = " ".join(str(m.get("word") or "").split())[:80]
        when = " ".join(str(m.get("when") or "").split())[:240]
        ex = " ".join(str(m.get("example") or "").split())[:240]
        if not w or w.lower() in seen or not (when or ex):
            continue
        seen.add(w.lower())
        out.append({"word": w, "when": when, "example": ex})
    return out[:5] if len(out) >= 2 else []         # одно написание — сравнивать не с чем


# SPELLMEAN v3: частые пары «пишется по-разному в зависимости от значения» — объяснения и примеры
# написаны заранее и выверены (ИИ на них путается: лишние запятые, примеры с ошибками).
# (regex по тексту без «ё», [(написание, когда, пример), ...])
_SPELL_PAIRS = [
    (r"\bчто\s+бы\b|\bчтобы?\b", [
        ("чтобы", "союз: цель («для того чтобы») или в сочетании «не то чтобы»; «бы» не убрать и не переставить",
         "Я пришёл, чтобы помочь. Я не то чтобы против."),
        ("что бы", "местоимение «что» + частица «бы»: «бы» можно убрать или переставить",
         "Что бы ты ни выбрал, я помогу.")]),
    (r"\bв\s*течени[еи]\b", [
        ("в течение", "предлог времени — «на протяжении», на конце «е»", "Отвечу в течение дня."),
        ("в течении", "существительное «течение» с предлогом — о движении воды, ходе событий",
         "В течении реки есть пороги.")]),
    (r"\bв\s*продолжени[еи]\b", [
        ("в продолжение", "предлог времени — «в течение»", "В продолжение урока шёл дождь."),
        ("в продолжении", "существительное «продолжение» — о следующей части, сиквеле",
         "В продолжении фильма герой вернётся.")]),
    (r"\bвследствие\b|\bв\s+следствии\b", [
        ("вследствие", "предлог — «из-за, по причине»", "Рейс отменили вследствие тумана."),
        ("в следствии", "существительное «следствие» — о расследовании", "В следствии по делу появились новые факты.")]),
    (r"\bввиду\b|\bв\s+виду\b", [
        ("ввиду", "предлог — «из-за, учитывая»", "Ввиду плохой погоды матч перенесли."),
        ("в виду", "в выражениях «иметь в виду», «в виду берега» — «в поле зрения»", "Имей в виду: завтра выходной.")]),
    (r"\bнасчет\b|\bна\s+счет\b", [
        ("насчёт", "предлог — «о, по поводу»", "Давай договоримся насчёт встречи."),
        ("на счёт", "предлог + существительное «счёт» — банковский счёт, счёт в игре", "Деньги пришли на счёт.")]),
    (r"\bтакже\b|\bтак\s+же\b", [
        ("также", "союз — «тоже, и»; можно заменить на «и»", "Я также приду на встречу."),
        ("так же", "наречие «так» + частица «же»; часто «так же, как»", "Сделай так же, как я.")]),
    (r"\bтоже\b|\bто\s+же\b", [
        ("тоже", "наречие — «также»", "Я тоже рад тебя видеть."),
        ("то же", "местоимение «то» + частица «же»; часто «то же самое»", "Он сказал то же самое.")]),
    (r"\bзато\b|\bза\s+то\b", [
        ("зато", "союз — «но, однако»", "Дорого, зато надёжно."),
        ("за то", "предлог «за» + местоимение «то»", "Спасибо за то, что помог.")]),
    (r"\bитак\b|\bи\s+так\b", [
        ("итак", "вводное слово — «таким образом»", "Итак, начнём."),
        ("и так", "союз «и» + наречие «так»", "Он и так всё знает.")]),
    (r"\bоттого\b|\bот\s+того\b", [
        ("оттого", "наречие или союз — «поэтому, потому»", "Он устал, оттого и молчит."),
        ("от того", "предлог «от» + местоимение «тот»", "Отойди от того дерева.")]),
    (r"\bпричем\b|\bпри\s+чем\b", [
        ("причём", "союз — «и к тому же»", "Он пришёл, причём вовремя."),
        ("при чём", "предлог + местоимение — «какое отношение»", "А я тут при чём?")]),
    (r"\bк[ао]мпани", [
        ("компания", "фирма или группа людей", "Весёлая компания друзей."),
        ("кампания", "мероприятие, поход: рекламная, избирательная, военная", "Рекламная кампания стартовала в мае.")]),
    (r"\b(?:на|о)де(?:ть|л|ла|ли|ло|нь|ньте|ну|нет|нешь|вать)\b", [
        ("надеть", "что-то на себя или на что-то: надеть шапку, кольцо", "Надень шапку — холодно."),
        ("одеть", "кого-то: одеть ребёнка, куклу", "Одень ребёнка потеплее.")]),
    # ── слитно / раздельно ──
    (r"\bпотому\b|\bпо\s+тому\b", [
        ("потому", "наречие или часть союза «потому что» — «по этой причине»", "Он опоздал, потому что проспал."),
        ("по тому", "предлог «по» + местоимение «тот»; можно вставить слово: «по тому самому»", "Иди по тому мосту.")]),
    (r"\bпоэтому\b|\bпо\s+этому\b", [
        ("поэтому", "наречие — «по этой причине»", "Шёл дождь, поэтому мы остались дома."),
        ("по этому", "предлог «по» + местоимение «этот»", "Пойдём по этому пути.")]),
    (r"\bзачем\b|\bза\s+чем\b", [
        ("зачем", "наречие — «с какой целью»", "Зачем ты пришёл?"),
        ("за чем", "предлог + местоимение — «за каким предметом»", "За чем ты ходил в магазин? — За хлебом.")]),
    (r"\bотчего\b|\bот\s+чего\b", [
        ("отчего", "наречие — «почему»", "Отчего ты грустишь?"),
        ("от чего", "предлог + местоимение — «от какого предмета»", "От чего зависит результат?")]),
    (r"\bзатем\b|\bза\s+тем\b", [
        ("затем", "наречие — «потом, после этого»", "Сначала поедим, затем пойдём гулять."),
        ("за тем", "предлог + местоимение «тот»", "Спрячься за тем деревом.")]),
    (r"\bпритом\b|\bпри\s+том\b", [
        ("притом", "союз — «к тому же»", "Он умён, притом добр."),
        ("при том", "предлог + местоимение «тот»", "При том доме есть сад.")]),
    (r"\bнавстречу\b|\bна\s+встречу\b", [
        ("навстречу", "наречие или предлог — «в сторону приближающегося»", "Он вышел навстречу гостям."),
        ("на встречу", "предлог + существительное «встреча»", "Я опаздываю на встречу.")]),
    (r"\bвслед\b|\bв\s+след\b", [
        ("вслед", "наречие или предлог — «следом, за кем-то»", "Он долго смотрел вслед поезду."),
        ("в след", "предлог + существительное «след» — отпечаток", "Собака уткнулась носом в след зайца.")]),
    (r"\bвместо\b|\bв\s+место\b", [
        ("вместо", "предлог — «взамен»", "Возьми чай вместо кофе."),
        ("в место", "предлог + существительное «место»", "Вернись в место встречи.")]),
    (r"\bвместе\b|\bв\s+месте\b", [
        ("вместе", "наречие — «сообща, рядом»", "Пойдём вместе."),
        ("в месте", "предлог + существительное «место»", "Встретимся в месте, где познакомились.")]),
    (r"\bвначале\b|\bв\s+начале\b", [
        ("вначале", "наречие — «сначала, сперва»", "Вначале было трудно."),
        ("в начале", "предлог + существительное «начало» — в начале чего-то", "В начале фильма герой спит.")]),
    (r"\bсначала\b|\bс\s+начала\b", [
        ("сначала", "наречие — «сперва, вначале»", "Сначала подумай, потом говори."),
        ("с начала", "предлог + существительное «начало» — с начала чего-то", "Прочитай с начала главы.")]),
    (r"\bвовремя\b|\bво\s+время\b", [
        ("вовремя", "наречие — «в срок, когда нужно»", "Он пришёл вовремя."),
        ("во время", "предлог — «в период чего-то»", "Во время урока нельзя шуметь.")]),
    (r"\bнаконец\b|\bна\s+конец\b", [
        ("наконец", "наречие — «в итоге, после ожидания»", "Наконец ты пришёл!"),
        ("на конец", "предлог + существительное «конец»", "Надень колпачок на конец ручки.")]),
    (r"\bнесмотря\b|\bне\s+смотря\b", [
        ("несмотря", "предлог «несмотря на» — «вопреки»", "Несмотря на дождь, мы пошли гулять."),
        ("не смотря", "деепричастие с «не» — «не глядя»", "Он шёл, не смотря под ноги.")]),
    # ── паронимы: похоже звучат, значат разное ──
    (r"\bпредо?став(?:ить|ил|ила|или|ь|ьте|лю|ишь|ит|ят|ляю|лять|ляет|ляют)\b", [
        ("представить", "показать, познакомить, вообразить", "Представь себе море."),
        ("предоставить", "дать в распоряжение", "Предоставь мне отчёт к пятнице.")]),
    (r"\bабоне(?:ме)?нт", [
        ("абонент", "тот, кто пользуется связью, телефоном", "Абонент временно недоступен."),
        ("абонемент", "право пользоваться чем-то на срок; билет", "Я купил абонемент в бассейн.")]),
    (r"\bадресан?т", [
        ("адресат", "получатель письма", "Письмо дошло до адресата."),
        ("адресант", "отправитель письма", "Адресант указал обратный адрес.")]),
    (r"\bэффект(?:ивн|н)\w*", [
        ("эффектный", "производящий впечатление, яркий", "На ней было эффектное платье."),
        ("эффективный", "дающий результат", "Это эффективное лекарство.")]),
    (r"\bэкономи(?:чн|ческ)\w*|\bэкономн\w*", [
        ("экономный", "бережливый — о человеке", "Экономная хозяйка не выбрасывает хлеб."),
        ("экономичный", "требующий мало затрат — о вещи", "У машины экономичный двигатель."),
        ("экономический", "связанный с экономикой", "В стране экономический кризис.")]),
    (r"\b(?:по|про)ступ(?:ок|ка|ки|ку|ком|ков|кам|ках)\b", [
        ("поступок", "любое действие человека", "Это был смелый поступок."),
        ("проступок", "мелкое нарушение", "Опоздание — мелкий проступок.")]),
    (r"\bгаранти(?:йн|рованн)\w*", [
        ("гарантийный", "относящийся к гарантии", "Телефон приняли в гарантийный ремонт."),
        ("гарантированный", "обеспеченный, надёжный", "Это гарантированный доход.")]),
    (r"\bдипломан?т(?:|а|у|ом|е|ы|ов|ам|ами|ах)\b", [
        ("дипломат", "работник дипломатической службы", "Дипломат вёл переговоры."),
        ("дипломант", "награждённый дипломом конкурса", "Дипломант конкурса получил награду.")]),
    (r"\bневежд?(?:а|ы|е|у|ой|ам)\b", [
        ("невежа", "невоспитанный, грубый человек", "Невежа даже не поздоровался."),
        ("невежда", "необразованный, несведущий человек", "Я полный невежда в физике.")]),
    (r"\bискусн\w*|\bискусственн\w*", [
        ("искусный", "умелый, мастерский", "Он искусный мастер."),
        ("искусственный", "ненатуральный, сделанный человеком", "Шуба из искусственного меха.")]),
    (r"\bпрактич(?:н|еск)\w*", [
        ("практический", "связанный с практикой", "Завтра практическое занятие по химии."),
        ("практичный", "удобный, расчётливый", "Это практичная куртка — не мнётся.")]),
    (r"\b(?:о|за)плат(?:ить|ил|ила|или|и|ите|ишь|им|ят)\b", [
        ("оплатить", "что? — без «за»", "Я оплатил проезд."),
        ("заплатить", "за что? — с «за»", "Я заплатил за проезд.")]),
    (r"\bпр[еи]быва\w*", [
        ("прибывать", "приезжать; увеличиваться", "Поезд прибывает в шесть. Вода прибывает."),
        ("пребывать", "находиться где-то или в каком-то состоянии", "Он пребывает в отпуске.")]),
    (r"\bпр[еи]да(?:ть|л|ла|ли|м|шь|ст|дут|ёт|ет)\b", [
        ("придать", "добавить, сообщить свойство", "Специи придадут блюду вкус."),
        ("предать", "изменить, выдать", "Нельзя предать друга.")]),
    (r"\bпр[еи]емник\w*", [
        ("приёмник", "устройство для приёма сигнала", "Включи приёмник погромче."),
        ("преемник", "тот, кто продолжает дело, занимает должность", "Директор назначил преемника.")]),
    (r"\bпр[еи]зира\w*", [
        ("презирать", "относиться с презрением", "Он презирает трусость."),
        ("призирать", "устар. — давать приют, заботиться", "Монастырь призирал сирот.")]),
    (r"\bпр[еи]дел(?:|а|у|ом|е|ы|ов)\b", [
        ("предел", "граница, конец", "Всему есть предел."),
        ("придел", "пристройка к храму", "Придел храма освятили.")]),
    (r"\bпр[еи]ступ(?:ить|ил|ила|или|ать|ает|аю|ают)\b", [
        ("приступить", "начать", "Пора приступить к работе."),
        ("преступить", "нарушить", "Он не мог преступить закон.")]),
    (r"\bпр[еи]твор(?:ить|ил|ила|или|ять|яет|ю|и)\b", [
        ("притворить", "прикрыть", "Притвори дверь."),
        ("претворить", "осуществить", "Претворить мечту в жизнь.")]),
    (r"\bразв[еи]ва(?:ется|ются|лся|лась|лись|ться|ть|ющийся|ющиеся)\b", [
        ("развевается", "колышется на ветру", "Флаг развевается на ветру."),
        ("развивается", "растёт, совершенствуется", "Ребёнок быстро развивается.")]),
    (r"\bпол[оа]ска(?:ть|л|ла|ли|ю)\b|\bполощ\w*", [
        ("полоскать", "промывать в воде", "Полоскать бельё в реке."),
        ("поласкать", "приласкать", "Поласкать котёнка.")]),
    (r"\b(?:под|рос)пис(?:ь|и|ью|ей|ям)\b", [
        ("подпись", "собственноручно написанная фамилия", "Поставь подпись внизу."),
        ("роспись", "живопись на стенах, сводах; запись о браке", "Роспись храма восстановили.")]),
    (r"\bв?ведени(?:е|я|ю|ем|и)\b", [
        ("ведение", "от «вести» — руководство, проведение", "Он отвечает за ведение бухгалтерии."),
        ("введение", "от «ввести» — вступление, начало; внедрение", "Прочитай введение к книге.")]),
    (r"\b[оу]сво(?:ить|ил|ила|или|ю|ишь|ен|ено)\b", [
        ("освоить", "научиться делать, овладеть", "Он быстро освоил профессию."),
        ("усвоить", "понять и запомнить", "Надеюсь, ты усвоил урок.")]),
]


def _spell_pairs_for(text: str, fixed=(), switched_only=False):
    """Карточки для пар, найденных в тексте: не больше двух пар. Сначала те, где исправление что-то
    поменяло (написания из текста нет в исправленной фразе), дальше — по месту в тексте."""
    t = text.lower().replace("ё", "е")
    fx = [" " + " ".join(f.lower().replace("ё", "е").split()) + " " for f in fixed]
    hits = []
    for rx, items in _SPELL_PAIRS:
        m = _re_spell.search(rx, t)
        if m:
            changed = any((" " + m.group(0) + " ") not in f and m.group(0) not in f for f in fx)
            if switched_only:
                # SPELLCTX v2: «во время того как» → «в то время, как» — пара тут ни при чём;
                # «что бы» → «чтобы» — при чём: в исправлении другое написание той же пары
                orig = " ".join(m.group(0).split())
                others = [" ".join(w.lower().replace("ё", "е").split()) for w, _, _ in items]
                others = [o for o in others if o != orig]
                if not any(_re_spell.search(r"(?<!\w)" + _re_spell.escape(o) + r"(?!\w)", f) for o in others for f in fx):
                    continue
            hits.append((0 if changed else 1, m.start(), items))
    hits.sort(key=lambda h: (h[0], h[1]))
    out = []
    for g, (_, _, items) in enumerate(hits[:2]):
        out += [{"word": w, "when": wh, "example": ex, "g": g} for w, wh, ex in items]
    return out


def _spell_pair_hints(text: str):
    """«во время» → «„во время“ или „вовремя“: …» — для всех пар из списка, найденных в тексте (до 4)."""
    t = text.lower().replace("ё", "е")
    out = []
    for rx, items in _SPELL_PAIRS:
        m = _re_spell.search(rx, t)
        if m:
            out.append(f"«{m.group(0)}» — " + " или ".join(f"«{w}» ({wh})" for w, wh, _ in items))
        if len(out) >= 4:
            break
    return out


def _spell_lev(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _spell_fit_phrase(text: str, word: str):
    """ИИ вернул одно исправленное слово вместо фразы — подставить его на место ошибки.
    Ищем 1–3 слова фразы, которые без пробелов/дефисов совпадают с исправлением или отличаются на 1–2 буквы.
    None — уверенно место не нашлось."""
    tw, vw = text.split(), word.split()
    if len(tw) < 2 or len(vw) >= len(tw):
        return None
    norm = lambda x: _re_spell.sub(r"[\s\-.,!?;:«»\"']", "", x.lower().replace("ё", "е"))
    nv = norm(word)
    if not nv:
        return None
    best = None
    for L in (1, 2, 3):
        for i in range(0, len(tw) - L + 1):
            span = norm(" ".join(tw[i:i + L]))
            d = _spell_lev(span, nv)
            lim = 0 if len(nv) <= 3 else (1 if len(nv) <= 6 else 2)
            if d <= lim and (best is None or d < best[0]):
                best = (d, i, L)
    if best is None or (best[0] == 0 and " ".join(tw[best[1]:best[1] + best[2]]).lower() == word.lower()):
        return None
    d, i, L = best
    orig = " ".join(tw[i:i + L])
    rep_w = word[:1].upper() + word[1:] if orig[:1].isupper() else word
    tail = _re_spell.search(r"[.,!?;:»]+$", orig)
    if tail and not rep_w.endswith(tail.group(0)):
        rep_w += tail.group(0)
    return " ".join(tw[:i] + [rep_w] + tw[i + L:])


def _spell_post(res: dict, text: str, ya=None) -> dict:
    """SPELLMEAN v3: фраза целиком в вариантах + выверенные карточки для частых пар.
    SPELLYO v1: отличие только «е ↔ ё» — не ошибка (буква «ё» необязательна)."""
    yo = lambda x: " ".join(x.lower().replace("ё", "е").split())
    yo_only = [v["word"] for v in res.get("variants") or [] if yo(v["word"]) == yo(text) and v["word"] != text]
    res["variants"] = [v for v in res.get("variants") or [] if yo(v["word"]) != yo(text)]
    if not res.get("correct") and not res["variants"] and yo_only:
        res["correct"] = True
        res["comment"] = f"Буква «ё» необязательна — можно писать и так: «{yo_only[0]}»."
    fixed = []
    for v in res.get("variants") or []:
        full = _spell_fit_phrase(text, v["word"])
        fixed.append(dict(v, word=full) if full else v)
    res["variants"] = _spell_clean_variants(fixed, text)
    nw = len(text.split())
    if nw >= 3:                         # фраза: один вариант — исправленная фраза целиком
        whole = [v for v in res["variants"] if len(v["word"].split()) >= nw - 1]
        res["variants"] = whole[:1]
    # SPELLRULE v2: составной союз в середине фразы без запятой («ты пришёл во время того как чайник
    # вскипел») — ИИ то ставит запятую, то нет. Запятая перед «как»/«чтобы» верна всегда (и после
    # «только», «лишь»), её и предлагаем.
    if len(text.split()) >= 4:
        rx2 = (r"(?<=\w)(\s+(?:после|до|во\s+время|перед|с\s+тех|вместо|для|ради|прежде)\s+"
               r"(?:того|тем|пор)?)(\s+)(как|чтобы)(?=\s+\w)")
        m2 = _re_spell.search(rx2, text, _re_spell.I)
        if m2 and "," not in text[max(0, m2.start() - 2):m2.start() + 1]:
            base = res["variants"][0]["word"] if not res.get("correct") and res.get("variants") else text
            conj = " ".join(m2.group(1).lower().split()) + " " + m2.group(3).lower()
            if conj.replace(",", "") not in " ".join(base.lower().replace(",", " ").split()):
                base = text                 # ИИ переписал союз («в то время, как») — правим только запятую в исходной
            if _re_spell.search(rx2, base, _re_spell.I) and not _re_spell.search(r",\s*(как|чтобы)\b", base):
                base = _re_spell.sub(rx2, lambda m: m.group(1).rstrip() + ", " + m.group(3), base, count=1, flags=_re_spell.I)
            if base != text:
                res["correct"] = False
                res["variants"] = [{"word": base, "note": "составной союз — запятая перед «" + m2.group(3).lower() + "»"}]
                rule = (f"Составной союз «{' '.join(m2.group(1).split())} {m2.group(3).lower()}» отделяется запятой: "
                        f"перед всем союзом или перед «{m2.group(3).lower()}».")
                if rule not in (res.get("comment") or ""):
                    res["comment"] = ((res.get("comment") or "") + " " + rule).strip()
    # SPELLRULE v1: «во время» в конце фразы без продолжения («во время чего?») — всегда «вовремя».
    # ИИ это пропускает даже с подсказкой («он пришол во время» → «он пришел во время»).
    if len(text.split()) >= 3:
        m = _re_spell.search(r"\b([Вв])о\s+время(\s*[.!?…]*)$", text)
        if m:
            base = (res["variants"][0]["word"] if not res.get("correct") and res.get("variants") else text)
            if base == text:                # ИИ ничего не исправил — опечатки по Яндекс.Спеллеру
                for e in ya or []:
                    if e.get("s") and e.get("word"):
                        base = _re_spell.sub(r"(?<!\w)" + _re_spell.escape(e["word"]) + r"(?!\w)", e["s"][0], base)
            mb = _re_spell.search(r"\b([Вв])о\s+время(\s*[.!?…]*)$", base)
            if mb:
                base = base[:mb.start()] + mb.group(1) + "овремя" + mb.group(2)
            res["correct"] = False
            res["variants"] = [{"word": base, "note": "«вовремя» — наречие «в срок»"}]
            rule = "«Во время» в конце фразы без продолжения («во время чего?») — здесь нужно наречие «вовремя»."
            res["comment"] = (res.get("comment") + " " + rule).strip() if res.get("comment") else rule
    _fx = [v["word"] for v in res["variants"]] if not res.get("correct") else []
    _strict = bool(_fx) and len(text.split()) >= 3
    pairs = _spell_pairs_for(text, _fx, switched_only=_strict)
    if pairs:
        res["meanings"] = pairs
    elif _strict and res.get("meanings"):
        # карточки от ИИ — по тому же правилу: только если исправление сменило написание
        # (одно из написаний есть в исправлении и нет в исходной фразе)
        n = lambda x: " " + " ".join(_re_spell.sub(r"[^\w\s-]", " ", x.lower().replace("ё", "е")).split()) + " "
        src, fx = n(text), [n(f) for f in _fx]
        if not any((" " + n(m["word"]).strip() + " ") not in src and any((" " + n(m["word"]).strip() + " ") in f for f in fx)
                   for m in res["meanings"]):
            res["meanings"] = []
    # SPELLCTX v1: верная фраза (3+ слова) — смысл ясен из контекста («он пришёл во время грозы»),
    # карточки «зависит от значения» там лишние. Нужны при ошибке или когда проверяют само слово.
    if res.get("correct") and len(text.split()) >= 3:
        res["meanings"] = []
    if res.get("meanings"):             # вариант уже есть карточкой с примером — не повторяем
        mw = {m["word"].lower() for m in res["meanings"]}
        res["variants"] = [v for v in res["variants"] if v["word"].lower() not in mw]
    return res


def _spell_check(text: str) -> dict:
    key = text.lower()
    if key in _SPELL_CACHE:
        return dict(_SPELL_CACHE[key], cached=True)
    ya = _spell_yandex(text)
    ya_sugg = [x for e in (ya or []) for x in e["s"]]
    try:
        j = _spell_llm(text, ya)
        if not isinstance(j, dict) or not isinstance(j.get("correct"), bool):
            raise ValueError("не понял ответ ИИ")
        res = {"ok": True, "text": text, "correct": j["correct"],
               "variants": [] if j["correct"] else _spell_clean_variants(j.get("variants"), text),
               "comment": " ".join(str(j.get("comment") or "").split())[:400],
               "meanings": _spell_clean_meanings(j.get("meanings")),
               "obscene": bool(j.get("obscene")),
               "speller": ya_sugg[:5] if ya else [],
               "source": "ИИ + Яндекс.Спеллер" if ya is not None else "ИИ"}
        if not res["correct"] and not res["variants"] and ya_sugg:
            res["variants"] = [{"word": w, "note": ""} for w in ya_sugg[:5]]
        res = _spell_post(res, text, ya)
    except ValueError as e:
        if ya is None:
            return {"ok": False, "error": f"Проверка сейчас недоступна ({e})"}
        log.warning("spell: ИИ недоступен (%s), отвечает только Спеллер", e)
        res = {"ok": True, "text": text, "correct": not ya,
               "variants": [{"word": w, "note": ""} for w in ya_sugg[:5]],
               "comment": "ИИ сейчас недоступен — проверил только Яндекс.Спеллер. Он не знает многих "
                          "нецензурных и редких слов, такие он может считать ошибкой.",
               "meanings": [], "obscene": False, "speller": ya_sugg[:5], "source": "Яндекс.Спеллер", "partial": True}
        return _spell_post(res, text, ya)   # неполный ответ не кэшируем
    if len(_SPELL_CACHE) >= _SPELL_CACHE_MAX:
        _SPELL_CACHE.pop(next(iter(_SPELL_CACHE)))
    _SPELL_CACHE[key] = res
    return res


@app.post("/api/spell")
async def api_spell(body: dict):
    text = " ".join(str((body or {}).get("text") or "").split())
    if not text:
        return {"ok": False, "error": "Введи слово"}
    if len(text) > 100:
        return {"ok": False, "error": "Слишком длинно — до 100 символов (слово или короткая фраза)"}
    import re as _sr
    if not _sr.search(r"[A-Za-zА-Яа-яЁё]", text):
        return {"ok": False, "error": "Нужны буквы"}
    return await asyncio.to_thread(_spell_check, text)


def _word_own_fields(body) -> dict:
    """Своё определение (написано или надиктовано). ValueError — понятная ошибка."""
    b = body or {}
    d = " ".join(str(b.get("definition") or "").split())
    if not d:
        raise ValueError("нужно определение")
    if len(d) > 1000:
        raise ValueError("определение длиннее 1000 символов")
    ex = " ".join(str(b.get("example") or "").split())[:500]
    syn = b.get("synonyms") or []
    if isinstance(syn, str):
        syn = syn.replace(";", ",").split(",")
    syn = [" ".join(str(x).split())[:40] for x in syn if str(x).strip()][:8]
    return {"definition": d, "example": ex, "synonyms": syn}


def _word_clean(body) -> str:
    w = " ".join(str((body or {}).get("word") or "").split())
    if not w or len(w) > 60:
        raise ValueError("слово: от 1 до 60 символов")
    return w


@app.get("/api/words")
async def api_words(request: Request = None):
    _words_owner(request)
    items = sorted(_words_load(), key=lambda x: str(x.get("word", "")).lower())
    return {"ok": True, "items": items}


@app.post("/api/words")
async def api_words_add(body: dict, request: Request = None):
    _words_owner(request)
    try:
        w = _word_clean(body)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    own = bool(str((body or {}).get("definition") or "").strip())
    if own:                                               # своё определение — без ИИ
        try:
            info = _word_own_fields(body)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        words = _words_load()
        ex = _words_find(words, w)
        if ex:
            return {"ok": False, "exists": True, "item": ex, "error": "такое слово уже есть — измени его через ✏️"}
        item = {"word": w, **info, "added": datetime.now(MSK).strftime("%Y-%m-%d"), "own": True}
        words.append(item)
        _words_save(words)
        return {"ok": True, "item": item}
    ex = _words_find(_words_load(), w)
    if ex:
        return {"ok": True, "exists": True, "item": ex}
    try:
        info = await asyncio.to_thread(_word_explain, w)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    w2, fixed = info.pop("word", w), info.pop("corrected_from", "")
    words = _words_load()
    ex = _words_find(words, w2)
    if ex:
        return {"ok": True, "exists": True, "item": ex, "corrected_from": fixed}
    item = _word_apply({"word": w2}, info)
    item["added"] = datetime.now(MSK).strftime("%Y-%m-%d")
    words.append(item)
    _words_save(words)
    return {"ok": True, "item": item, "corrected_from": fixed}


@app.post("/api/words/refresh")
async def api_words_refresh(body: dict, request: Request = None):
    _words_owner(request)
    try:
        w = _word_clean(body)
        if not _words_find(_words_load(), w):
            return {"ok": False, "error": "нет такого слова"}
        info = await asyncio.to_thread(_word_explain, w)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    words = _words_load()
    ex = _words_find(words, w)
    if not ex:
        return {"ok": False, "error": "нет такого слова"}
    fixed = _word_refresh_one(words, ex, info)
    _words_save(words)
    return {"ok": True, "item": ex, "corrected_from": fixed}


def _word_refresh_one(words, ex, info) -> str:
    """Применить новое значение; опечатку в самом слове исправить, если такого слова ещё нет."""
    w2, fixed = info.pop("word", ex["word"]), info.pop("corrected_from", "")
    _word_apply(ex, info)
    if fixed and not any(x is not ex and str(x.get("word", "")).lower() == w2.lower() for x in words):
        ex["word"] = w2
        return fixed
    return ""


@app.post("/api/words/refresh_all")
async def api_words_refresh_all(request: Request = None):
    """«📖 Сверить все со словарём»: все слова, кроме своих (✍️), — заново из Викисловаря."""
    _words_owner(request)
    todo = [x["word"] for x in _words_load() if not x.get("own")][:80]

    def run():
        got = {}
        for w in todo:
            try:
                got[w] = _word_explain(w)
            except ValueError as e:
                got[w] = e
        return got
    got = await asyncio.to_thread(run)
    words = _words_load()
    res = {"ok": True, "dict": 0, "ai": [], "renamed": [], "failed": [], "own": sum(1 for x in words if x.get("own"))}
    for w, info in got.items():
        ex = _words_find(words, w)
        if not ex or ex.get("own"):
            continue
        if isinstance(info, Exception):
            res["failed"].append([w, str(info)])
            continue
        is_ai = info.get("ai")
        fixed = _word_refresh_one(words, ex, info)
        if fixed:
            res["renamed"].append([fixed, ex["word"]])
        if is_ai:
            res["ai"].append(ex["word"])
        else:
            res["dict"] += 1
    _words_save(words)
    return res


@app.post("/api/words/edit")
async def api_words_edit(body: dict, request: Request = None):
    """Переписать определение/пример/синонимы своими словами (в т.ч. надиктованными)."""
    _words_owner(request)
    try:
        w = _word_clean(body)
        info = _word_own_fields(body)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    words = _words_load()
    ex = _words_find(words, w)
    if not ex:
        return {"ok": False, "error": "нет такого слова"}
    ex.update(info)
    ex["own"] = True
    _words_save(words)
    return {"ok": True, "item": ex}


@app.post("/api/words/delete")
async def api_words_delete(body: dict, request: Request = None):
    _words_owner(request)
    try:
        w = _word_clean(body)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    words = _words_load()
    left = [x for x in words if str(x.get("word", "")).strip().lower() != w.lower()]
    if len(left) == len(words):
        return {"ok": False, "error": "нет такого слова"}
    _words_save(left)
    return {"ok": True}



# ── TABORDER v1: свой порядок вкладок (перетаскиванием), общий для телефона и ПК ──────
_UI_PREFS_PATH = "/root/telegram_bot/Data/ui_prefs.json"


def _req_uid(request):
    return getattr(getattr(request, "state", None), "uid", None) or _ADMIN_USER_ID


@app.get("/api/ui_prefs")
async def api_ui_prefs(request: Request = None):
    d = _read_json(_UI_PREFS_PATH)
    me = d.get(str(_req_uid(request)), {}) if isinstance(d, dict) else {}
    return {"ok": True, "tab_order": me.get("tab_order") or [],
            "details": me.get("details") or {}, "fx": me.get("fx") or {}, "vault": me.get("vault") or {}}


def _ui_prefs_update(uid, key, value):
    """Атомарно меняет один ключ настроек пользователя в ui_prefs.json."""
    import os as _o
    import tempfile as _tf
    d = _read_json(_UI_PREFS_PATH)
    if not isinstance(d, dict):
        d = {}
    d.setdefault(str(uid), {})[key] = value
    fd, tmp = _tf.mkstemp(dir=_o.path.dirname(_UI_PREFS_PATH), suffix=".tmp")
    with _o.fdopen(fd, "w", encoding="utf-8") as f:
        _mjson.dump(d, f, ensure_ascii=False, indent=1)
    _o.replace(tmp, _UI_PREFS_PATH)


@app.post("/api/ui_prefs/details")
async def api_ui_details(body: dict, request: Request = None):
    """Раскрыт/свёрнут блок на «Сегодня» — помним на сервере (между устройствами,
    и не теряется, когда Telegram чистит память WebView)."""
    import re as _r
    did, op = body.get("id"), body.get("open")
    if not isinstance(did, str) or not _r.fullmatch(r"[a-z0-9-]{1,32}", did) or not isinstance(op, bool):
        return {"ok": False, "error": "bad details"}
    uid = _req_uid(request)
    d = _read_json(_UI_PREFS_PATH)
    cur = ((d.get(str(uid)) or {}).get("details") if isinstance(d, dict) else None) or {}
    cur = {k: v for k, v in cur.items() if isinstance(v, bool)}
    cur[did] = op
    if len(cur) > 40:
        return {"ok": False, "error": "too many"}
    _ui_prefs_update(uid, "details", cur)
    return {"ok": True, "details": cur}


@app.post("/api/ui_prefs/fx")
async def api_ui_fx(body: dict, request: Request = None):
    """Последняя пара валют и сумма в конвертере."""
    f, t = str(body.get("from", "")).upper(), str(body.get("to", "")).upper()
    if f not in _FX_CODES or t not in _FX_CODES:
        return {"ok": False, "error": "bad currency"}
    amt = str(body.get("amount", ""))[:24]
    _ui_prefs_update(_req_uid(request), "fx", {"from": f, "to": t, "amount": amt})
    return {"ok": True}


@app.post("/api/ui_prefs/vault")
async def api_ui_vault(body: dict, request: Request = None):
    """VAULTFAV v1: «⭐ только избранные» в паролях — помним между сессиями и устройствами."""
    fo = body.get("fav_only")
    if not isinstance(fo, bool):
        return {"ok": False, "error": "bad vault prefs"}
    _ui_prefs_update(_req_uid(request), "vault", {"fav_only": fo})
    return {"ok": True}


@app.post("/api/ui_prefs/tab_order")
async def api_ui_tab_order(body: dict, request: Request = None):
    import re as _r
    order = body.get("order")
    if not isinstance(order, list) or len(order) > 60 or \
            not all(isinstance(t, str) and _r.fullmatch(r"[a-z0-9_]{1,24}", t) for t in order):
        return {"ok": False, "error": "bad order"}
    seen, clean = set(), []
    for t in order:
        if t not in seen:
            seen.add(t)
            clean.append(t)
    d = _read_json(_UI_PREFS_PATH)
    if not isinstance(d, dict):
        d = {}
    d.setdefault(str(_req_uid(request)), {})["tab_order"] = clean
    import os as _o
    import tempfile as _tf
    fd, tmp = _tf.mkstemp(dir=_o.path.dirname(_UI_PREFS_PATH), suffix=".tmp")
    with _o.fdopen(fd, "w", encoding="utf-8") as f:
        _mjson.dump(d, f, ensure_ascii=False, indent=1)
    _o.replace(tmp, _UI_PREFS_PATH)
    return {"ok": True, "order": clean}


# ── QUICKADD v1: «✨» — написал/сказал как есть, ИИ раскладывает по разделам ──────────
_QUICK_TYPES = ("reminder", "todo", "note", "shop", "expense")
_WD_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


def _quick_user_tz(uid):
    """Пояс пользователя из user_settings (как у бота), иначе Москва."""
    from zoneinfo import ZoneInfo
    try:
        c = sqlite3.connect(DB_PATH, timeout=5)
        try:
            row = c.execute("SELECT timezone FROM user_settings WHERE user_id=?", (uid,)).fetchone()
        finally:
            c.close()
        if row and row[0]:
            return ZoneInfo(str(row[0]))
    except Exception:
        pass
    return ZoneInfo("Europe/Moscow")


def _quick_prompt(text, now):
    return (
        "Разложи запись пользователя по разделам личного органайзера. Сейчас " + now.strftime("%Y-%m-%d %H:%M")
        + " (" + _WD_RU[now.weekday()] + ").\n"
        "Разделы:\n"
        "- reminder — нужно напомнить в конкретное время/день («завтра в 9 позвонить», «в пятницу оплатить»);\n"
        "- todo — дело без конкретного времени («починить кран», «разобрать почту»);\n"
        "- shop — что купить; каждый товар отдельной записью («молоко и хлеб» → две записи);\n"
        "- expense — УЖЕ потраченные деньги с суммой («такси 450», «потратил 2300 на продукты», «вчера кофе 220»); "
        "«купить молоко» — это shop, не expense. Поле amount — сумма в рублях числом, category — одно из: "
        + ", ".join(c[0] + " (" + c[2] + ")" for c in _EXP_CATS) + "; when — дата траты «YYYY-MM-DD», если названа "
        "(«вчера» → вчерашняя дата), иначе null. Текст — на что потрачено, без суммы;\n"
        "- note — мысль, идея, факт, ссылка, всё остальное.\n"
        "ВРЕМЯ НАПОМИНАНИЯ И ТЕКСТ: время напоминания — то, что стоит ПЕРЕД словом «напомни» или СРАЗУ после "
        "него; всё, О ЧЁМ напомнить, — это текст, вместе со своими датами и временем. Это ОДНА запись, не две.\n"
        "  «в субботу в 16 напомни пойти на тест в воскресенье в 9» → одно напоминание: when = суббота 16:00, "
        "text = «Пойти на тест в воскресенье в 9».\n"
        "  «напомни завтра в 10 что встреча перенесена на пятницу в 15» → одно: when = завтра 10:00, "
        "text = «Встреча перенесена на пятницу в 15».\n"
        "  «завтра в 9 позвонить маме и в 18 забрать посылку» → два напоминания (два разных дела, у каждого своё время).\n"
        "Если в тексте несколько разных вещей — несколько записей. Текст записи — коротко, по-русски, "
        "без слов «напомни», «купить», «задача», с большой буквы. Для reminder поле when — «YYYY-MM-DD HH:MM» "
        "в будущем; дата без времени → 09:00; «через 2 часа» считай от текущего времени. Для остальных when = null.\n"
        "Ответ — только JSON: {\"items\": [{\"type\": \"reminder|todo|note|shop|expense\", \"text\": \"…\", \"when\": \"…\"|null, "
        "\"amount\": число|null, \"category\": \"…\"|null}]}\n\n"
        "Запись: " + text
    )


def _quick_llm(prompt):
    """→ сырой ответ модели (строка). Отдельная функция — тесты её подменяют."""
    import httpx
    key = open(_GROQ_KEY_PATH, encoding="utf-8").read().strip()
    with httpx.Client(proxy=_groq_proxy_url(), timeout=40) as c:
        r = c.post("https://api.groq.com/openai/v1/chat/completions",
                   headers={"Authorization": f"Bearer {key}"},
                   json={"model": "openai/gpt-oss-120b", "temperature": 0,
                         "response_format": {"type": "json_object"},
                         "messages": [{"role": "user", "content": prompt}]})
    if r.status_code != 200:
        raise ValueError(f"Groq ответил {r.status_code}")
    return r.json()["choices"][0]["message"]["content"] or ""


def _quick_json(raw):
    raw = (raw or "").replace("```json", "").replace("```", "").strip()
    try:
        return _mjson.loads(raw)
    except Exception:
        a, b = raw.find("{"), raw.rfind("}")
        if a >= 0 and b > a:
            return _mjson.loads(raw[a:b + 1])
        raise


# QUICKREM v1: «в субботу в 16 напомни пойти на тест в воскресенье в 9» — ИИ делил на два напоминания
# (суббота «Пойти тест» + воскресенье «Тест»). Если перед «напомни» стоит только время, всё после —
# это текст одного напоминания; склеиваем, что бы ни ответил ИИ.
import re as _re_qr
_QR_WD = r"(?:понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)"
_QR_MON = r"(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
_QR_TIME_PART = (r"(?:сегодня|завтра|послезавтра|утром|вечером|днём|днем|ночью|"
                 r"(?:в|во)\s+" + _QR_WD + r"|в\s+\d{1,2}(?:[:.]\d{2})?(?:\s*(?:утра|вечера|дня|ночи|час(?:а|ов)?))?|"
                 r"\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?|\d{1,2}\s+" + _QR_MON + r"|"
                 r"через\s+(?:\d+\s+)?(?:минут\w*|час\w*|дн\w*|день|недел\w*))")
_QR_HEAD = _re_qr.compile(r"^\s*((?:" + _QR_TIME_PART + r")(?:[\s,]+(?:" + _QR_TIME_PART + r"))*)[\s,]+напомни(?:те|ть)?\b[\s,]*(.+)$",
                      _re_qr.I | _re_qr.S)


def _quick_merge_reminder(text, items):
    m = _QR_HEAD.match(text or "")
    if not m or len(_re_qr.findall(r"\bнапомни", text.lower())) != 1:
        return items
    rems = [i for i in items if i["type"] == "reminder"]
    if len(items) <= 1 or not rems:
        return items
    body = m.group(2).strip()
    body = _re_qr.sub(r"^(?:мне|нам)\s+", "", body, flags=_re_qr.I)
    body = _re_qr.sub(r"^(?:о\s+том,?\s+)?что\s+", "", body, flags=_re_qr.I).strip(" ,.")
    if not body:
        return items
    timed = [r for r in rems if r.get("at_ts")]
    first = min(timed, key=lambda r: r["at_ts"]) if timed else rems[0]   # время из начала фразы — самое раннее
    return [dict(first, text=(body[:1].upper() + body[1:])[:2000])]


def _quick_clean(data, tz, now):
    items = []
    for it in (data.get("items") if isinstance(data, dict) else None) or []:
        if not isinstance(it, dict):
            continue
        typ = str(it.get("type") or "").strip().lower()
        txt = " ".join(str(it.get("text") or "").split())[:2000]
        if typ not in _QUICK_TYPES or not txt:
            continue
        out = {"type": typ, "text": txt, "when": None, "at_ts": None}
        if typ == "expense":                           # EXPENSES v1
            try:
                amt = round(float(str(it.get("amount")).replace(",", ".").replace(" ", "")), 2)
            except Exception:
                amt = None
            if amt is None or not 0 < amt < 10_000_000:
                p = _exp_parse_one(txt, now.date())    # сумма осталась в тексте — достанем сами
                amt = p["amount"] if p else None
                if p:
                    txt = p["note"]
            cat = str(it.get("category") or "")
            out.update(text=txt, amount=amt, category=cat if cat in _EXP_CAT else _exp_guess_cat(txt))
            try:
                d = _exp_date.fromisoformat(str(it.get("when") or "")[:10])
                out["day"] = d.isoformat() if d <= now.date() else now.date().isoformat()
            except ValueError:
                out["day"] = now.date().isoformat()
        if typ == "reminder":
            try:
                w = datetime.strptime(str(it.get("when") or "").strip().replace("T", " ")[:16], "%Y-%m-%d %H:%M")
                w = w.replace(tzinfo=tz)
                if w > now:
                    out["when"] = w.strftime("%Y-%m-%dT%H:%M")
                    out["at_ts"] = int(w.timestamp())
            except Exception:
                pass                                   # время не понял — спросим в окне
        items.append(out)
        if len(items) >= 10:
            break
    return items


@app.post("/api/quick_parse")
async def api_quick_parse(body: dict, request: Request = None):
    text = " ".join(str((body or {}).get("text") or "").split())
    if not text:
        return {"ok": False, "error": "пусто"}
    text = text[:3000]
    tz = _quick_user_tz(_req_uid(request))
    now = datetime.now(tz)
    try:
        raw = await asyncio.to_thread(_quick_llm, _quick_prompt(text, now))
        items = _quick_merge_reminder(text, _quick_clean(_quick_json(raw), tz, now))
        if items:
            return {"ok": True, "ai": True, "items": items}
    except Exception as e:
        print(f"[quick_parse] ИИ не ответил: {type(e).__name__}", flush=True)
    # ИИ недоступен или ничего не понял — одной заметкой, тип можно сменить в окне
    return {"ok": True, "ai": False, "items": [{"type": "note", "text": text, "when": None, "at_ts": None}]}


@app.post("/api/quick_reminder_ts")
async def api_quick_reminder_ts(body: dict, request: Request = None):
    """Время, исправленное руками в окне («YYYY-MM-DDTHH:MM» в поясе пользователя) → unix."""
    tz = _quick_user_tz(_req_uid(request))
    try:
        w = datetime.strptime(str((body or {}).get("when") or "")[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=tz)
    except Exception:
        return {"ok": False, "error": "время: ГГГГ-ММ-ДДTЧЧ:ММ"}
    if w <= datetime.now(tz):
        return {"ok": False, "error": "это время уже прошло"}
    return {"ok": True, "at_ts": int(w.timestamp())}


@app.post("/api/quick_voice")
async def api_quick_voice(file: UploadFile = File(...)):
    """Голос → текст (Whisper). Разбор — тем же /api/quick_parse."""
    raw = await file.read()
    if not raw:
        return {"ok": False, "error": "пустая запись"}
    if len(raw) > _ATTACH_MAX_BYTES:
        return {"ok": False, "error": "слишком длинная запись"}
    src_ext = (_safe_filename(file.filename or "voice.webm").rsplit(".", 1)[-1] or "webm").lower()
    audio, ext, _m = await asyncio.to_thread(_fix_audio_duration, raw, src_ext)
    text = await asyncio.to_thread(_whisper_transcribe, audio, "voice." + ext)
    if not text:
        return {"ok": False, "error": "не разобрал речь"}
    return {"ok": True, "text": text}


# ── EXPENSES v1: расходы (вкладка «💸 Расходы», строка «такси 450», ✨) ───────────────
# METERS v1: показания счётчиков (вкладка «🧮 Счётчики») — в той же базе, что напоминания.
# uid — строго из гейта: каждый видит и меняет только своё.
import re as _re_exp
from datetime import date as _exp_date

_EXP_CATS = [("food", "🍎", "Продукты"), ("cafe", "🍽", "Кафе и еда"), ("transport", "🚕", "Транспорт"),
             ("home", "🏠", "Дом и ЖКХ"), ("connect", "📱", "Связь и подписки"), ("health", "💊", "Здоровье"),
             ("clothes", "👕", "Одежда"), ("gifts", "🎁", "Подарки"), ("fun", "🎮", "Развлечения"),
             ("other", "📦", "Другое")]
_EXP_CAT = {c[0]: c for c in _EXP_CATS}
# начало слова → категория (порядок важен: первое совпадение)
_EXP_KW = [
    ("cafe", "кафе кофе капучино латте ресторан обед ужин завтрак бар пицц суши ролл бургер шаурм шаверм столов "
             "фастфуд макдон вкусно_и_точка kfc ростикс бизнес-ланч ланч доставка_еды яндекс_еда"),
    ("transport", "такси метро автобус трамва троллейбус электричк бензин заправк топлив парковк каршеринг "
                  "поезд ржд самолёт самолет авиа проезд тройк штраф мойк шиномонтаж"),
    ("connect", "связь телефон мобильн интернет подписк яндекс_плюс spotify netflix кинопоиск icloud vpn "
                "хостинг сервер vps телеграм_премиум"),
    ("home", "жкх коммунал квартплат аренд электроэнерг ремонт мебел посуд бытов хозтовар икеа леруа"),
    ("health", "аптек лекарств врач стоматолог зубн анализ клиник витамин массаж"),
    ("clothes", "одежд обув куртк кроссовк джинс футболк брюк платье шапк"),
    ("gifts", "подарок подарк букет цветы"),
    ("fun", "кино театр концерт игр steam развлеч боулинг книг музей отпуск отел гостиниц экскурс"),
    ("food", "продукт пятёрочк пятерочк магнит перекрёст перекрест вкусвилл лента ашан дикси молоко хлеб "
             "мяс овощ фрукт супермаркет самокат сбермаркет купер магазин"),
]
_EXP_KW_RX = [(cat, _re_exp.compile(r"(?<!\w)(?:" + "|".join(_re_exp.escape(w).replace("_", r"\s+") for w in words.split())
                                    + r")", _re_exp.I))
              for cat, words in _EXP_KW]
_EXP_MON = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
            "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}
_EXP_MON_RX = r"(январ[яь]|феврал[яь]|марта?|апрел[яь]|ма[яй]|июн[яь]|июл[яь]|августа?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])"
_EXP_MONTH_NAMES = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь",
                    "октябрь", "ноябрь", "декабрь"]
_EXP_MONTH_IN = ["январе", "феврале", "марте", "апреле", "мае", "июне", "июле", "августе", "сентябре",
                 "октябре", "ноябре", "декабре"]


def _strict_uid(request) -> int:
    uid = getattr(getattr(request, "state", None), "uid", None)
    if uid is None:
        raise HTTPException(status_code=403, detail="Нет пользователя")
    return int(uid)


def _exp_today(uid):
    return datetime.now(_quick_user_tz(uid)).date()


def _exp_guess_cat(text):
    for cat, rx in _EXP_KW_RX:
        if rx.search(text or ""):
            return cat
    return "other"


def _exp_money(v):
    s = ("%.2f" % float(v)).rstrip("0").rstrip(".")
    neg = s.startswith("-")
    s = s.lstrip("-")
    ip, _, fp = s.partition(".")
    ip = "{:,}".format(int(ip)).replace(",", " ")
    return ("−" if neg else "") + ip + ("," + fp if fp else "") + " ₽"


def _exp_parse_one(seg, today):
    """«такси 450», «вчера кофе 220», «продукты 2 340,50 ₽ 3 октября», «1.5к ремонт» → dict | None."""
    s = " " + " ".join(str(seg or "").split()) + " "
    day = today
    low = s.lower()
    m = _re_exp.search(r"(?<!\w)(позавчера|вчера|сегодня)(?!\w)", low)
    if m:
        day = today - timedelta(days={"позавчера": 2, "вчера": 1, "сегодня": 0}[m.group(1)])
        s = s[:m.start()] + " " + s[m.end():]
    else:
        m = _re_exp.search(r"(?<![\d.])(\d{1,2})\s+" + _EXP_MON_RX + r"(?!\w)", s, _re_exp.I)
        m2 = None if m else _re_exp.search(r"(?<![\d.,])(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?![\d.,]*\d)(?!\s*(?:к|тыс|k|₽|р\.?|руб)(?!\w))", s, _re_exp.I)
        try:
            if m:
                mon = next(v for k, v in _EXP_MON.items() if m.group(2).lower().startswith(k))
                dd, yy = int(m.group(1)), None
            elif m2:
                dd, mon = int(m2.group(1)), int(m2.group(2))
                yy = int(m2.group(3)) if m2.group(3) else None
                if yy is not None and yy < 100:
                    yy += 2000
            if m or m2:
                cand = _exp_date(yy or today.year, mon, dd)
                if yy is None and cand > today:
                    cand = _exp_date(today.year - 1, mon, dd)
                day = cand
                mm = m or m2
                s = s[:mm.start()] + " " + s[mm.end():]
        except (ValueError, StopIteration):
            pass
    s = _re_exp.sub(r"(?<!\d)\d{1,2}:\d{2}(?!\d)", " ", s)              # время «в 12:30» — не сумма
    # сумма: «2 340,50», «1500», «1.5к», «2 тыс», можно с ₽/р/руб
    nums = list(_re_exp.finditer(
        r"(?<![\w.,])(\d{1,3}(?:[  ]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(к|тыс\.?|т\.?р\.?|k)?"
        r"(?:\s*(₽|р\.?|руб\w*|rub))?(?!\w)", s, _re_exp.I))
    if not nums:
        return None
    def _v(n):
        x = float(n.group(1).replace(" ", "").replace(" ", "") + ("." + n.group(2) if n.group(2) else ""))
        return x * 1000 if n.group(3) else x
    # с ₽/руб — точно сумма; иначе самое большое число («2 кофе 400», «кофе 250 в 9»)
    pick = next((n for n in nums if n.group(4)), None) or max(nums, key=_v)
    val = _v(pick)
    s = s[:pick.start()] + " " + s[pick.end():]
    note = _re_exp.sub(r"(?<!\w)(потратил[аи]?|потрачено|заплатил[аи]?|оплатил[аи]?|расход|трата|ушло)(?!\w)",
                       " ", s, flags=_re_exp.I)
    note = " ".join(note.replace("₽", " ").split()).strip(" ,.;:-—")
    note = _re_exp.sub(r"^(?:(?:на|за|в)\s+)+", "", note, flags=_re_exp.I)
    if not 0 < val < 10_000_000:
        return None
    cat = _exp_guess_cat(note)
    note = note[:1].upper() + note[1:] if note else _EXP_CAT[cat][2]
    return {"amount": round(val, 2), "category": cat, "note": note[:200], "day": day.isoformat()}


def _exp_parse(text, today):
    """Строка может содержать несколько трат: «такси 450, кофе 200 и продукты 1200»."""
    text = " ".join(str(text or "").split())[:500]
    parts = [p for p in _re_exp.split(r"\s*(?:[;\n]|,(?!\s*\d)|\s+и\s+)\s*", text) if p.strip()]   # «2 340,50» не делим
    if len(parts) > 1 and all(_re_exp.search(r"\d", p) for p in parts):
        out = [_exp_parse_one(p, today) for p in parts]
        if all(out):
            return out
    one = _exp_parse_one(text, today)
    return [one] if one else []


def _exp_clean(body, today):
    try:
        amount = round(float(str(body.get("amount")).replace(",", ".").replace(" ", "")), 2)
    except Exception:
        return None, "Сумма не число"
    if not 0 < amount < 10_000_000:
        return None, "Сумма должна быть больше нуля"
    cat = str(body.get("category") or "")
    note = " ".join(str(body.get("note") or "").split())[:200]
    if cat not in _EXP_CAT:
        cat = _exp_guess_cat(note)
    ds = str(body.get("day") or "").strip()[:10]
    try:
        day = _exp_date.fromisoformat(ds) if ds else today
    except ValueError:
        return None, "Дата не распознана"
    if day > today:
        return None, "Дата в будущем"
    if day.year < 2000:
        return None, "Слишком старая дата"
    return {"amount": amount, "category": cat, "note": note or _EXP_CAT[cat][2], "day": day.isoformat()}, ""


def _exp_db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, "
              "amount REAL NOT NULL, category TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', day TEXT NOT NULL, "
              "created_ts INTEGER NOT NULL)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_expenses_user_day ON expenses(user_id, day)")
    return c


def _exp_pub(r):
    cat = _EXP_CAT.get(r[2]) or _EXP_CAT["other"]
    return {"id": r[0], "amount": r[1], "amount_label": _exp_money(r[1]), "category": cat[0], "emoji": cat[1],
            "cat_title": cat[2], "note": r[3], "day": r[4]}


def _exp_month_payload(uid, month=None):
    today = _exp_today(uid)
    try:
        y, mo = (int(x) for x in str(month or "").split("-")[:2]) if month else (today.year, today.month)
        first = _exp_date(y, mo, 1)
    except Exception:
        first = today.replace(day=1)
    if first > today.replace(day=1):
        first = today.replace(day=1)
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    prev = (first - timedelta(days=1)).replace(day=1)
    c = _exp_db()
    try:
        rows = c.execute("SELECT id, amount, category, note, day FROM expenses WHERE user_id=? AND day>=? AND day<? "
                         "ORDER BY day DESC, id DESC", (uid, first.isoformat(), nxt.isoformat())).fetchall()
        is_cur = first == today.replace(day=1)
        # сравнение честное: текущий месяц — с прошлым к тому же числу
        cut = prev.replace(day=min(today.day, (first - timedelta(days=1)).day)) + timedelta(days=1) if is_cur else first
        prev_total = c.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE user_id=? AND day>=? AND day<?",
                               (uid, prev.isoformat(), cut.isoformat())).fetchone()[0]
        oldest = c.execute("SELECT MIN(day) FROM expenses WHERE user_id=?", (uid,)).fetchone()[0]
    finally:
        c.close()
    items = [_exp_pub(r) for r in rows]
    total = round(sum(r[1] for r in rows), 2)
    by = {}
    for r in rows:
        by[r[2]] = by.get(r[2], 0) + r[1]
    cats = [{"category": k, "emoji": _EXP_CAT.get(k, _EXP_CAT["other"])[1], "title": _EXP_CAT.get(k, _EXP_CAT["other"])[2],
             "total": round(v, 2), "label": _exp_money(v), "pct": round(v * 100 / total) if total else 0}
            for k, v in sorted(by.items(), key=lambda kv: -kv[1])]
    cmp_label = ""
    if prev_total and total:
        diff = round((total - prev_total) * 100 / prev_total)
        when = (" к " + str(today.day) + "-му числу") if is_cur else ""
        word = _EXP_MONTH_IN[prev.month - 1]
        cmp_label = ("столько же, сколько в " + word + when) if diff == 0 else \
            ("на " + str(abs(diff)) + "% " + ("больше" if diff > 0 else "меньше") + ", чем в " + word + when)
    days = {}
    for it in items:
        d = days.setdefault(it["day"], {"day": it["day"], "total": 0, "items": []})
        d["total"] += it["amount"]
        d["items"].append(it)
    for d in days.values():
        d["total_label"] = _exp_money(d["total"])
        dd = _exp_date.fromisoformat(d["day"])
        d["label"] = "Сегодня" if dd == today else "Вчера" if dd == today - timedelta(days=1) else \
            "%d %s" % (dd.day, ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
                                "сентября", "октября", "ноября", "декабря"][dd.month - 1])
    return {"ok": True, "month": first.strftime("%Y-%m"),
            "month_label": _EXP_MONTH_NAMES[first.month - 1].capitalize() + (" " + str(first.year) if first.year != today.year else ""),
            "is_current": is_cur, "prev_month": prev.strftime("%Y-%m") if oldest and oldest < first.isoformat() else None,
            "next_month": None if is_cur else nxt.strftime("%Y-%m"),
            "total": total, "total_label": _exp_money(total), "count": len(items), "cmp_label": cmp_label,
            "categories": cats, "days": sorted(days.values(), key=lambda d: d["day"], reverse=True),
            "cat_list": [{"id": k, "emoji": e, "title": t} for k, e, t in _EXP_CATS], "today": today.isoformat()}


def _exp_insert(uid, items):
    c = _exp_db()
    try:
        ids = []
        for it in items:
            cur = c.execute("INSERT INTO expenses(user_id, amount, category, note, day, created_ts) VALUES(?,?,?,?,?,?)",
                            (uid, it["amount"], it["category"], it["note"], it["day"], int(time.time())))
            ids.append(cur.lastrowid)
        c.commit()
    finally:
        c.close()
    return ids


@app.get("/api/expenses")
async def api_expenses(request: Request = None, month: str = ""):
    return await asyncio.to_thread(_exp_month_payload, _strict_uid(request), month)


@app.post("/api/expenses/parse")
async def api_expenses_parse(body: dict, request: Request = None):
    uid = _strict_uid(request)
    items = _exp_parse((body or {}).get("text"), _exp_today(uid))
    if not items:
        return {"ok": False, "error": "Не нашёл сумму — например «такси 450»"}
    for it in items:
        c = _EXP_CAT[it["category"]]
        it.update(emoji=c[1], cat_title=c[2], amount_label=_exp_money(it["amount"]))
    return {"ok": True, "items": items}


@app.post("/api/expenses")
async def api_expenses_add(body: dict, request: Request = None):
    """{amount, category?, note?, day?} — одна трата; {text: "такси 450, кофе 200"} — разобрать и сохранить."""
    uid = _strict_uid(request)
    today = _exp_today(uid)
    body = body or {}
    if body.get("text") is not None and body.get("amount") is None:
        items = _exp_parse(body.get("text"), today)
        if not items:
            return {"ok": False, "error": "Не нашёл сумму — например «такси 450»"}
    else:
        it, err = _exp_clean(body, today)
        if err:
            return {"ok": False, "error": err}
        items = [it]
    ids = await asyncio.to_thread(_exp_insert, uid, items)
    out = []
    for i, it in zip(ids, items):
        c = _EXP_CAT[it["category"]]
        out.append(dict(it, id=i, emoji=c[1], cat_title=c[2], amount_label=_exp_money(it["amount"])))
    return {"ok": True, "items": out}


@app.patch("/api/expenses/{eid}")
async def api_expenses_edit(eid: int, body: dict, request: Request = None):
    uid = _strict_uid(request)
    it, err = _exp_clean(body or {}, _exp_today(uid))
    if err:
        return {"ok": False, "error": err}
    c = _exp_db()
    try:
        n = c.execute("UPDATE expenses SET amount=?, category=?, note=?, day=? WHERE id=? AND user_id=?",
                      (it["amount"], it["category"], it["note"], it["day"], eid, uid)).rowcount
        c.commit()
    finally:
        c.close()
    return {"ok": True} if n else {"ok": False, "error": "Не найдено"}


@app.delete("/api/expenses/{eid}")
async def api_expenses_del(eid: int, request: Request = None):
    uid = _strict_uid(request)
    c = _exp_db()
    try:
        r = c.execute("SELECT id, amount, category, note, day FROM expenses WHERE id=? AND user_id=?", (eid, uid)).fetchone()
        if r:
            c.execute("DELETE FROM expenses WHERE id=? AND user_id=?", (eid, uid))
            c.commit()
    finally:
        c.close()
    if not r:
        return {"ok": False, "error": "Не найдено"}
    return {"ok": True, "item": {"amount": r[1], "category": r[2], "note": r[3], "day": r[4]}}


# ── METERS v1 ───────────────────────────────────────────────────────────────────────
_MTR_KINDS = {"cold": ("💧", "Холодная вода", "м³"), "hot": ("🔥", "Горячая вода", "м³"),
              "elec": ("⚡", "Электричество", "кВт·ч"), "elec_day": ("☀️", "Электричество — день", "кВт·ч"),
              "elec_night": ("🌙", "Электричество — ночь", "кВт·ч"), "gas": ("🔵", "Газ", "м³"),
              "heat": ("♨️", "Отопление", "Гкал"), "other": ("🧮", "Счётчик", "")}
_MTR_REM_TEXT = "🧮 Передать показания счётчиков (MiniApp → 🧮 Счётчики)"


def _mtr_db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.executescript(
        "CREATE TABLE IF NOT EXISTS meters (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, "
        "name TEXT NOT NULL, kind TEXT NOT NULL, unit TEXT NOT NULL DEFAULT '', tariff REAL, created_ts INTEGER NOT NULL);"
        "CREATE TABLE IF NOT EXISTS meter_readings (id INTEGER PRIMARY KEY AUTOINCREMENT, meter_id INTEGER NOT NULL, "
        "user_id INTEGER NOT NULL, value REAL NOT NULL, day TEXT NOT NULL, created_ts INTEGER NOT NULL);"
        "CREATE INDEX IF NOT EXISTS ix_meter_readings ON meter_readings(meter_id, day);"
        "CREATE TABLE IF NOT EXISTS meter_prefs (user_id INTEGER PRIMARY KEY, day INTEGER, hhmm TEXT, reminder_id INTEGER);")
    return c


def _mtr_num(v):
    s = ("%.3f" % float(v)).rstrip("0").rstrip(".")
    ip, _, fp = s.partition(".")
    neg = ip.startswith("-")
    ip = "{:,}".format(abs(int(ip))).replace(",", " ")
    return ("−" if neg else "") + ip + ("," + fp if fp else "")


def _mtr_payload(uid):
    today = _exp_today(uid)
    c = _mtr_db()
    try:
        meters = c.execute("SELECT id, name, kind, unit, tariff FROM meters WHERE user_id=? ORDER BY id", (uid,)).fetchall()
        pref = c.execute("SELECT day, hhmm, reminder_id FROM meter_prefs WHERE user_id=?", (uid,)).fetchone()
        rem_alive = False
        if pref and pref[2]:
            rem_alive = c.execute("SELECT 1 FROM reminders WHERE id=? AND user_id=? AND enabled!=0",
                                  (pref[2], uid)).fetchone() is not None
        out = []
        month0 = today.replace(day=1).isoformat()
        for mid, name, kind, unit, tariff in meters:
            rs = c.execute("SELECT id, value, day FROM meter_readings WHERE meter_id=? AND user_id=? "
                           "ORDER BY day DESC, id DESC LIMIT 13", (mid, uid)).fetchall()
            hist = []
            for i, (rid, val, d) in enumerate(rs[:12]):
                use = round(val - rs[i + 1][1], 3) if i + 1 < len(rs) else None
                hist.append({"id": rid, "value": val, "value_label": _mtr_num(val), "day": d, "usage": use,
                             "usage_label": "" if use is None else ("+" + _mtr_num(use)) if use >= 0 else "сброс"})
            e = _MTR_KINDS.get(kind, _MTR_KINDS["other"])
            m = {"id": mid, "name": name, "kind": kind, "emoji": e[0], "unit": unit, "tariff": tariff,
                 "history": hist, "last": hist[0] if hist else None,
                 "done_this_month": bool(hist) and hist[0]["day"] >= month0}
            u0 = hist[0]["usage"] if hist else None
            if u0 is not None and u0 < 0:
                m["reset"] = True                       # меньше прошлого: счётчик меняли — новый отсчёт
            elif u0 is not None:
                m["usage"], m["usage_label"] = u0, _mtr_num(u0)
                m["period"] = hist[1]["day"] + "…" + hist[0]["day"]
                if tariff:
                    m["cost_label"] = _exp_money(u0 * tariff)
                u1 = hist[1]["usage"]
                if u1 is not None and u1 > 0:
                    m["trend"] = round((u0 - u1) * 100 / u1)
            out.append(m)
    finally:
        c.close()
    pday = pref[0] if pref and rem_alive else None
    due = bool(out) and not all(m["done_this_month"] for m in out) and (pday is None or today.day >= pday - 3)
    copy = "\n".join(m["name"] + ": " + m["last"]["value_label"] + (" " + m["unit"] if m["unit"] else "")
                     for m in out if m["last"])
    return {"ok": True, "meters": out, "due": due, "copy_text": copy, "today": today.isoformat(),
            "prefs": {"day": pday, "hhmm": (pref[1] if pref and rem_alive else None) or "10:00"},
            "kinds": [{"id": k, "emoji": v[0], "title": v[1], "unit": v[2]} for k, v in _MTR_KINDS.items()]}


def _mtr_own(c, mid, uid):
    return c.execute("SELECT id, kind FROM meters WHERE id=? AND user_id=?", (mid, uid)).fetchone()


@app.get("/api/meters")
async def api_meters(request: Request = None):
    return await asyncio.to_thread(_mtr_payload, _strict_uid(request))


def _mtr_fields(body, kind_default="other"):
    kind = str(body.get("kind") or kind_default)
    if kind not in _MTR_KINDS:
        return None, "Тип счётчика не распознан"
    e = _MTR_KINDS[kind]
    name = " ".join(str(body.get("name") or e[1]).split())[:60]
    unit = " ".join(str(body.get("unit") if body.get("unit") is not None else e[2]).split())[:12]
    tariff = body.get("tariff")
    if tariff in (None, ""):
        tariff = None
    else:
        try:
            tariff = round(float(str(tariff).replace(",", ".")), 4)
        except Exception:
            return None, "Тариф не число"
        if not 0 <= tariff < 100_000:
            return None, "Тариф вне диапазона"
    return {"kind": kind, "name": name or e[1], "unit": unit, "tariff": tariff}, ""


def _mtr_value(v):
    try:
        x = round(float(str(v).replace(",", ".").replace(" ", "").replace(" ", "")), 3)
    except Exception:
        return None
    return x if 0 <= x < 1e9 else None


@app.post("/api/meters")
async def api_meters_add(body: dict, request: Request = None):
    uid = _strict_uid(request)
    f, err = _mtr_fields(body or {})
    if err:
        return {"ok": False, "error": err}
    init = (body or {}).get("initial")
    iv = None
    if init not in (None, ""):
        iv = _mtr_value(init)
        if iv is None:
            return {"ok": False, "error": "Начальное показание не число"}
    c = _mtr_db()
    try:
        if c.execute("SELECT COUNT(*) FROM meters WHERE user_id=?", (uid,)).fetchone()[0] >= 20:
            return {"ok": False, "error": "Не больше 20 счётчиков"}
        mid = c.execute("INSERT INTO meters(user_id, name, kind, unit, tariff, created_ts) VALUES(?,?,?,?,?,?)",
                        (uid, f["name"], f["kind"], f["unit"], f["tariff"], int(time.time()))).lastrowid
        if iv is not None:
            c.execute("INSERT INTO meter_readings(meter_id, user_id, value, day, created_ts) VALUES(?,?,?,?,?)",
                      (mid, uid, iv, _exp_today(uid).isoformat(), int(time.time())))
        c.commit()
    finally:
        c.close()
    return {"ok": True, "id": mid}


@app.patch("/api/meters/{mid}")
async def api_meters_edit(mid: int, body: dict, request: Request = None):
    uid = _strict_uid(request)
    c = _mtr_db()
    try:
        row = _mtr_own(c, mid, uid)
        if not row:
            return {"ok": False, "error": "Не найдено"}
        f, err = _mtr_fields(body or {}, row[1])
        if err:
            return {"ok": False, "error": err}
        c.execute("UPDATE meters SET name=?, kind=?, unit=?, tariff=? WHERE id=? AND user_id=?",
                  (f["name"], f["kind"], f["unit"], f["tariff"], mid, uid))
        c.commit()
    finally:
        c.close()
    return {"ok": True}


@app.delete("/api/meters/{mid}")
async def api_meters_del(mid: int, request: Request = None):
    uid = _strict_uid(request)
    c = _mtr_db()
    try:
        if not _mtr_own(c, mid, uid):
            return {"ok": False, "error": "Не найдено"}
        c.execute("DELETE FROM meter_readings WHERE meter_id=? AND user_id=?", (mid, uid))
        c.execute("DELETE FROM meters WHERE id=? AND user_id=?", (mid, uid))
        c.commit()
    finally:
        c.close()
    return {"ok": True}


@app.post("/api/meters/readings")
async def api_meters_readings(body: dict, request: Request = None):
    """{day?, items: [{meter_id, value}], force?} — показания за один день; повтор в тот же день заменяет."""
    uid = _strict_uid(request)
    body = body or {}
    today = _exp_today(uid)
    ds = str(body.get("day") or "").strip()[:10]
    try:
        day = _exp_date.fromisoformat(ds) if ds else today
    except ValueError:
        return {"ok": False, "error": "Дата не распознана"}
    if day > today:
        return {"ok": False, "error": "Дата в будущем"}
    items = [i for i in (body.get("items") or []) if isinstance(i, dict) and str(i.get("value", "")).strip() != ""]
    if not items:
        return {"ok": False, "error": "Нет показаний"}
    c = _mtr_db()
    try:
        plan, warn = [], []
        for it in items:
            try:
                mid = int(it.get("meter_id"))
            except Exception:
                return {"ok": False, "error": "Счётчик не найден"}
            row = c.execute("SELECT name FROM meters WHERE id=? AND user_id=?", (mid, uid)).fetchone()
            if not row:
                return {"ok": False, "error": "Счётчик не найден"}
            v = _mtr_value(it.get("value"))
            if v is None:
                return {"ok": False, "error": row[0] + ": показание не число"}
            before = c.execute("SELECT value FROM meter_readings WHERE meter_id=? AND day<? ORDER BY day DESC, id DESC LIMIT 1",
                               (mid, day.isoformat())).fetchone()
            after = c.execute("SELECT value FROM meter_readings WHERE meter_id=? AND day>? ORDER BY day ASC, id ASC LIMIT 1",
                              (mid, day.isoformat())).fetchone()
            if (before and v < before[0]) or (after and v > after[0]):
                warn.append(row[0] + ": " + _mtr_num(v) + (" меньше прошлого " + _mtr_num(before[0]) if before and v < before[0]
                                                         else " больше следующего " + _mtr_num(after[0])))
            plan.append((mid, v))
        if warn and not body.get("force"):
            return {"ok": False, "need_force": True,
                    "error": "Проверь: " + "; ".join(warn) + ". Если счётчик меняли — сохрани ещё раз."}
        for mid, v in plan:
            c.execute("DELETE FROM meter_readings WHERE meter_id=? AND user_id=? AND day=?", (mid, uid, day.isoformat()))
            c.execute("INSERT INTO meter_readings(meter_id, user_id, value, day, created_ts) VALUES(?,?,?,?,?)",
                      (mid, uid, v, day.isoformat(), int(time.time())))
        c.commit()
    finally:
        c.close()
    return {"ok": True, "saved": len(plan)}


@app.delete("/api/meters/readings/{rid}")
async def api_meters_reading_del(rid: int, request: Request = None):
    uid = _strict_uid(request)
    c = _mtr_db()
    try:
        n = c.execute("DELETE FROM meter_readings WHERE id=? AND user_id=?", (rid, uid)).rowcount
        c.commit()
    finally:
        c.close()
    return {"ok": True} if n else {"ok": False, "error": "Не найдено"}


@app.post("/api/meters/prefs")
async def api_meters_prefs(body: dict, request: Request = None):
    """{day: 1..28 | null, hhmm} — ежемесячное напоминание «передать показания» (обычное напоминание бота)."""
    uid = _strict_uid(request)
    body = body or {}
    day = body.get("day")
    hhmm = str(body.get("hhmm") or "10:00")[:5]
    if day not in (None, "", 0):
        try:
            day = int(day)
        except Exception:
            return {"ok": False, "error": "День — число от 1 до 28"}
        if not 1 <= day <= 28:
            return {"ok": False, "error": "День — число от 1 до 28"}
        if not _re_exp.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hhmm):
            return {"ok": False, "error": "Время: ЧЧ:ММ"}
    else:
        day = None
    c = _mtr_db()
    try:
        old = c.execute("SELECT reminder_id FROM meter_prefs WHERE user_id=?", (uid,)).fetchone()
        if old and old[0]:
            c.execute("DELETE FROM reminders WHERE id=? AND user_id=?", (old[0], uid))
        c.execute("DELETE FROM meter_prefs WHERE user_id=?", (uid,))
        c.commit()
    finally:
        c.close()
    rid = None
    if day:
        ok, res = _create_recurring_reminder(_MTR_REM_TEXT, "monthly", {"day": day, "hhmm": hhmm})
        if not ok:
            return {"ok": False, "error": "Напоминание не создалось: " + str(res)}
        rid = res
        c = _mtr_db()
        try:
            c.execute("INSERT INTO meter_prefs(user_id, day, hhmm, reminder_id) VALUES(?,?,?,?)", (uid, day, hhmm, rid))
            c.commit()
        finally:
            c.close()
    _wake_bot()
    return {"ok": True, "day": day, "hhmm": hhmm, "reminder_id": rid}


# ── BDAYGIFT v1: идеи подарков у дней рождения ──────────────────────────────────────
def _bday_gifts_clean(v):
    if isinstance(v, str):
        v = v.split("\n")
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        x = " ".join(str(x or "").split()).lstrip("•-–— ").strip()[:200]
        if x and x not in out:
            out.append(x)
    return out[:20]


def _gift_llm(prompt):
    """→ сырой ответ модели. Отдельная функция — тесты её подменяют."""
    return _quick_llm(prompt)


@app.post("/api/birthdays/{idx}/gift_ideas")
async def api_birthday_gift_ideas(idx: int, body: dict = None, request: Request = None):
    _uid = _strict_uid(request)
    data = _read_birthdays()
    owner = _owner_bday_indices(data, _uid)
    if not (0 <= idx < len(owner)):
        return {"ok": False, "error": "not found"}
    b = data[owner[idx]]
    hint = " ".join(str((body or {}).get("hint") or "").split())[:300]
    age = ""
    if b.get("birth_year"):
        age = ", исполнится " + str(datetime.now().year - int(b["birth_year"]))
    have = _bday_gifts_clean(b.get("gifts"))
    prompt = ("Предложи 5 идей подарка на день рождения. Кому: «" + str(b.get("name", "")) + "»" + age + "."
              + (" Что известно: " + hint + "." if hint else "")
              + (" Уже есть идеи (не повторяй): " + "; ".join(have) + "." if have else "")
              + " Разные: практичный, для хобби, впечатление, оригинальный, недорогой. Без банальностей вроде цветов "
                "и торта. Каждая идея — 2–7 слов, по-русски, можно с примерной ценой в скобках."
                " Ответ — только JSON: {\"ideas\": [\"…\", …]}")
    try:
        raw = await asyncio.to_thread(_gift_llm, prompt)
        ideas = [i for i in _bday_gifts_clean((_quick_json(raw) or {}).get("ideas")) if i not in have][:6]
    except Exception as e:
        print(f"[gift_ideas] ИИ не ответил: {type(e).__name__}", flush=True)
        return {"ok": False, "error": "ИИ сейчас не отвечает — попробуй позже"}
    if not ideas:
        return {"ok": False, "error": "ИИ ничего не придумал — попробуй добавить, что человек любит"}
    return {"ok": True, "ideas": ideas}


@app.post("/api/pos/tlv")
async def api_pos_tlv(body: dict):
    """Разбор TLV/EMV-дампа."""
    raw = (body.get("data") or "").strip()
    if not raw:
        return {"ok": False, "error": "пустой дамп"}
    try:
        items = _parse_tlv(raw)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    if not items:
        return {"ok": False, "error": "не удалось разобрать — проверьте hex"}
    return {"ok": True, "items": items}


@app.get("/api/pos/lookup")
async def api_pos_lookup(q: str = ""):
    """Поиск по кодам ответа и EMV-тегам."""
    q = (q or "").strip().upper()
    codes, tags = [], []
    for code, (desc, kind) in _RESP_CODES.items():
        if not q or q in code or q.lower() in desc.lower():
            codes.append({"code": code, "desc": desc, "kind": kind})
    for tag, name in _EMV_TAGS.items():
        if not q or q in tag or q.lower() in name.lower():
            tags.append({"tag": tag, "name": name})
    return {"ok": True, "codes": codes[:30], "tags": tags[:40]}


@app.get("/api/pos/rrn")
async def api_pos_rrn(rrn: str = ""):
    """Декодирование RRN."""
    return _decode_rrn(rrn)


@app.post("/api/bulk/delete")
async def api_bulk_delete(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    """Массовое удаление: {"type": "note|todo|reminder", "ids": [1,2,3]}."""
    kind = (body.get("type") or "").strip()
    ids = body.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return {"ok": False, "error": "empty ids"}
    ids = [int(i) for i in ids]

    if kind == "note":
        notes = _read_json(_NOTES_PATH)
        if not isinstance(notes, list):
            return {"ok": False, "error": "no notes"}
        victims = [n for n in notes if isinstance(n, dict) and n.get("id") in ids]
        if not victims:
            return {"ok": False, "error": "not found"}
        notes = [n for n in notes if not (isinstance(n, dict) and n.get("id") in ids)]
        _write_json(_NOTES_PATH, notes)
        _undo_record("note_delete_bulk", {"notes": victims},
                     "заметок: " + str(len(victims)))
        _cleanup_orphan_attachments()
        return {"ok": True, "count": len(victims)}

    if kind == "todo":
        data = _read_json(_TODOS_PATH)
        cont = _todos_container(data, _uid)
        victims = []
        for lname, items in list(cont.items()):
            if not isinstance(items, list):
                continue
            for i in items:
                if isinstance(i, dict) and i.get("id") in ids:
                    victims.append({"todo": i, "list": lname})
            cont[lname] = [i for i in items if not (isinstance(i, dict) and i.get("id") in ids)]
        if not victims:
            return {"ok": False, "error": "not found"}
        _write_json(_TODOS_PATH, data)
        _undo_record("todo_delete_bulk", {"todos": victims},
                     "задач: " + str(len(victims)))
        return {"ok": True, "count": len(victims)}

    if kind == "shop":
        items = _shop_load()
        victims = [i for i in items if isinstance(i, dict) and i.get("id") in ids and _shop_owned(i, _uid)]
        if not victims:
            return {"ok": False, "error": "not found"}
        _vids = {v.get("id") for v in victims}
        items = [i for i in items if not (isinstance(i, dict) and i.get("id") in _vids)]
        _write_json(_SHOP_PATH, items)
        _undo_record("shop_delete_bulk", {"items": victims},
                     "покупок: " + str(len(victims)))
        return {"ok": True, "count": len(victims)}

    if kind == "reminder":
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            q = ",".join("?" * len(ids))
            rows = conn.execute(
                "SELECT id, enabled FROM reminders WHERE id IN (" + q + ") AND user_id = ?",
                (*ids, _uid),
            ).fetchall()
            prev = [{"id": r["id"], "enabled": r["enabled"]} for r in rows]
            cur = conn.execute(
                "UPDATE reminders SET enabled = ? WHERE id IN (" + q + ") "
                "AND user_id = ? AND enabled IN (?, ?)",
                (ENABLED_DISABLED, *ids, _uid,
                 ENABLED_ACTIVE, ENABLED_PAUSED),
            )
            conn.commit()
            affected = cur.rowcount
        finally:
            conn.close()
        if affected:
            _undo_record("rem_delete_bulk", {"reminders": prev},
                         "напоминаний: " + str(affected))
        return {"ok": affected > 0, "count": affected}

    return {"ok": False, "error": "unknown type"}


@app.post("/api/bulk/todo_done")
async def api_bulk_todo_done(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    """Массовая отметка задач выполненными."""
    ids = [int(i) for i in (body.get("ids") or [])]
    if not ids:
        return {"ok": False, "error": "empty ids"}
    data = _read_json(_TODOS_PATH)
    cont = _todos_container(data, _uid)
    now = datetime.now(MSK).strftime("%Y-%m-%d %H:%M")
    n = 0
    for items in cont.values():
        if not isinstance(items, list):
            continue
        for i in items:
            if isinstance(i, dict) and i.get("id") in ids and not i.get("done"):
                i["done"] = True
                i["done_at"] = now
                n += 1
    if n:
        _write_json(_TODOS_PATH, data)
    return {"ok": n > 0, "count": n}


@app.post("/api/bulk/shop_bought")
async def api_bulk_shop_bought(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    """Массово отметить покупки купленными."""
    ids = [int(i) for i in (body.get("ids") or [])]
    if not ids:
        return {"ok": False, "error": "empty ids"}
    items = _shop_load()
    now = datetime.now(MSK).strftime("%Y-%m-%d %H:%M")
    n = 0
    for i in items:
        if isinstance(i, dict) and i.get("id") in ids and not i.get("done") and _shop_owned(i, _uid):
            i["done"] = True
            i["done_at"] = now
            n += 1
    if n:
        _write_json(_SHOP_PATH, items)
    return {"ok": n > 0, "count": n}


@app.post("/api/bulk/rem_pause")
async def api_bulk_rem_pause(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    """Массовая пауза напоминаний."""
    ids = [int(i) for i in (body.get("ids") or [])]
    if not ids:
        return {"ok": False, "error": "empty ids"}
    conn = sqlite3.connect(DB_PATH)
    try:
        q = ",".join("?" * len(ids))
        cur = conn.execute(
            "UPDATE reminders SET enabled = ? WHERE id IN (" + q + ") "
            "AND user_id = ? AND enabled = ?",
            (ENABLED_PAUSED, *ids, _uid, ENABLED_ACTIVE),
        )
        conn.commit()
        affected = cur.rowcount
    finally:
        conn.close()
    return {"ok": affected > 0, "count": affected}


@app.get("/api/undo")
async def api_undo_peek():
    """Что можно отменить (для показа кнопки)."""
    slot = _undo_slot()
    if not slot.get("kind"):
        return {"available": False}
    if (time.time() - slot.get("ts", 0)) > _UNDO_TTL:
        return {"available": False}
    left = int(_UNDO_TTL - (time.time() - slot["ts"]))
    return {"available": True, "desc": slot.get("desc", ""), "seconds_left": left}


@app.post("/api/undo")
async def api_undo():
    """Отменить последнее действие."""
    action = _undo_pop()
    if not action:
        return {"ok": False, "error": "Нечего отменять (или прошло больше 5 минут)"}

    kind, data = action["kind"], action["data"]

    # Восстановление заметки
    if kind == "note_delete":
        notes = _read_json(_NOTES_PATH)
        if not isinstance(notes, list):
            notes = []
        notes.append(data["note"])
        notes.sort(key=lambda n: n.get("id", 0) if isinstance(n, dict) else 0)
        _write_json(_NOTES_PATH, notes)
        return {"ok": True, "restored": "note", "desc": action.get("desc", "")}

    # Восстановление задачи
    if kind == "todo_delete":
        todos = _read_json(_TODOS_PATH)
        if not isinstance(todos, dict):
            todos = {}
        cont = _todos_container(todos, _cur_uid())
        lname = data.get("list", "default")
        cont.setdefault(lname, []).append(data["todo"])
        _write_json(_TODOS_PATH, todos)
        return {"ok": True, "restored": "todo", "desc": action.get("desc", "")}

    # Восстановление покупки
    if kind == "shop_delete":
        items = _shop_load()
        items.append(data["item"])
        items.sort(key=lambda i: i.get("id", 0) if isinstance(i, dict) else 0)
        _write_json(_SHOP_PATH, items)
        return {"ok": True, "restored": "shop", "desc": action.get("desc", "")}

    # Массовое восстановление удалённых покупок
    if kind == "shop_delete_bulk":
        items = _shop_load()
        items.extend(data["items"])
        items.sort(key=lambda i: i.get("id", 0) if isinstance(i, dict) else 0)
        _write_json(_SHOP_PATH, items)
        return {"ok": True, "restored": "shop", "count": len(data["items"]),
                "desc": action.get("desc", "")}

    # Возврат очищенных купленных
    if kind == "shop_clear":
        items = _shop_load()
        items.extend(data["items"])
        items.sort(key=lambda i: i.get("id", 0) if isinstance(i, dict) else 0)
        _write_json(_SHOP_PATH, items)
        return {"ok": True, "restored": "shop", "count": len(data["items"]),
                "desc": action.get("desc", "")}

    # Массовое восстановление заметок
    if kind == "note_delete_bulk":
        notes = _read_json(_NOTES_PATH)
        if not isinstance(notes, list):
            notes = []
        notes.extend(data["notes"])
        notes.sort(key=lambda n: n.get("id", 0) if isinstance(n, dict) else 0)
        _write_json(_NOTES_PATH, notes)
        return {"ok": True, "restored": "note", "count": len(data["notes"]),
                "desc": action.get("desc", "")}

    # Массовое восстановление задач
    if kind == "todo_delete_bulk":
        todos = _read_json(_TODOS_PATH)
        if not isinstance(todos, dict):
            todos = {}
        cont = _todos_container(todos, _cur_uid())
        for rec in data["todos"]:
            cont.setdefault(rec.get("list", "default"), []).append(rec["todo"])
        _write_json(_TODOS_PATH, todos)
        return {"ok": True, "restored": "todo", "count": len(data["todos"]),
                "desc": action.get("desc", "")}

    # Массовое восстановление напоминаний
    if kind == "rem_delete_bulk":
        try:
            conn = sqlite3.connect(DB_PATH)
            for rec in data["reminders"]:
                conn.execute(
                    "UPDATE reminders SET enabled = ? WHERE id = ? AND user_id = ?",
                    (rec.get("enabled", ENABLED_ACTIVE), rec["id"], _cur_uid()),
                )
            conn.commit()
            conn.close()
            return {"ok": True, "restored": "reminder", "count": len(data["reminders"]),
                    "desc": action.get("desc", "")}
        except Exception as e:
            return {"ok": False, "error": str(e)[:200]}

    # Восстановление напоминания (удаление soft: enabled=DISABLED → возвращаем прежний)
    if kind == "rem_delete":
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.execute(
                "UPDATE reminders SET enabled = ? WHERE id = ? AND user_id = ?",
                (data.get("enabled", ENABLED_ACTIVE), data["id"], _cur_uid()),
            )
            conn.commit()
            conn.close()
            return {"ok": True, "restored": "reminder", "desc": action.get("desc", "")}
        except Exception as e:
            return {"ok": False, "error": str(e)[:200]}

    return {"ok": False, "error": "unknown action"}


@app.delete("/api/notes/{note_id}")
async def api_notes_delete(note_id: int, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "no notes"}
    victim = next((n for n in notes if isinstance(n, dict) and n.get("id") == note_id and _note_owned(n, _uid)), None)
    before = len(notes)
    notes = [n for n in notes if not (isinstance(n, dict) and n.get("id") == note_id and _note_owned(n, _uid))]
    if len(notes) == before:
        return {"ok": False, "error": "not found"}
    _write_json(_NOTES_PATH, notes)
    if victim:
        _undo_record("note_delete", {"note": victim},
                     "заметка «" + str(victim.get("text", ""))[:40] + "»")
    _cleanup_orphan_attachments()
    return {"ok": True}

@app.post("/api/qa_cache_clear")
async def api_qa_cache_clear():
    try:
        _write_json(_QA_CACHE_PATH, {})
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}

# ===== Checklists (/check) =====
_CHECKS_PATH = "/root/telegram_bot/Data/checklists.json"
_CHECKS_KIND_PATH = "/root/telegram_bot/Data/checks_kind.json"

def _read_checks_kind():
    try:
        with open(_CHECKS_KIND_PATH, encoding='utf-8') as f:
            d = _json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def _write_checks_kind(d):
    try:
        import tempfile, os as _os
        fd, tmp = tempfile.mkstemp(dir='/root/telegram_bot/Data', suffix='.tmp')
        with _os.fdopen(fd, 'w', encoding='utf-8') as f:
            _json.dump(d, f, ensure_ascii=False)
        _os.replace(tmp, _CHECKS_KIND_PATH)
    except Exception:
        pass

_CHECKS_UID = "507121583"


def _read_checks(uid=None):
    _key = str(uid) if uid is not None else _CHECKS_UID
    try:
        with open(_CHECKS_PATH, "r", encoding="utf-8") as f:
            d = _mjson.load(f)
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    u = d.get(_key)
    if not isinstance(u, dict):
        u = {}
    return d, u


def _write_checks(d, u, uid=None):
    _key = str(uid) if uid is not None else _CHECKS_UID
    d[_key] = u
    _write_json(_CHECKS_PATH, d)


def _chk_counts(items):
    """Считает ЛИСТОВЫЕ пункты: у пункта с подпунктами (s) в зачёт идут
    подпункты, у обычного — он сам. Пункты без 's' работают как раньше."""
    done = total = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        subs = it.get("s")
        if isinstance(subs, list) and subs:
            for sb in subs:
                if isinstance(sb, dict):
                    total += 1
                    if sb.get("d"):
                        done += 1
        else:
            total += 1
            if it.get("d"):
                done += 1
    return done, total


# ===== Orders (/order) — заказы по людям, аналог checks на orders.json =====
_ORDERS_PATH = "/root/telegram_bot/Data/orders.json"
_ORDERS_UID = "507121583"


def _read_orders():
    try:
        with open(_ORDERS_PATH, "r", encoding="utf-8") as f:
            d = _mjson.load(f)
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    u = d.get(str(_cur_uid()))
    if not isinstance(u, dict):
        u = {}
    return d, u


def _write_orders(d, u):
    d[str(_cur_uid())] = u
    _write_json(_ORDERS_PATH, d)


def _ord_counts(items):
    done = total = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        total += 1
        if it.get("d"):
            done += 1
    return done, total


@app.get("/api/orders")
async def api_orders():
    _, u = _read_orders()
    result = []
    for name, items in u.items():
        if not isinstance(items, list):
            continue
        done, total = _ord_counts(items)
        result.append({"name": name, "items": items, "done": done, "total": total})
    return result


@app.post("/api/orders/add")
async def api_orders_add(body: dict):
    name = (body.get("name") or "").strip()
    text = (body.get("text") or "").strip()
    if not name or not text:
        return {"ok": False, "error": "empty"}
    d, u = _read_orders()
    u.setdefault(name, []).append({"t": text, "d": False})
    _write_orders(d, u)
    return {"ok": True}


@app.post("/api/orders/toggle")
async def api_orders_toggle(body: dict):
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    d, u = _read_orders()
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        items[idx]["d"] = not items[idx].get("d", False)
        _write_orders(d, u)
        return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/api/orders/delete")
async def api_orders_delete(body: dict):
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    d, u = _read_orders()
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        items.pop(idx)
        if not items:
            u.pop(name, None)
        _write_orders(d, u)
        return {"ok": True}
    return {"ok": False, "error": "not found"}


def _chk_sync_parent(it):
    """Родитель выполнен, когда выполнены все подпункты."""
    subs = it.get("s")
    if isinstance(subs, list) and subs:
        it["d"] = all(bool(sb.get("d")) for sb in subs if isinstance(sb, dict))


@app.get("/api/checks")
async def api_checks(request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    _, u = _read_checks(_uid)
    _chk_tpls = _tpl_ids("check")
    _kinds = _read_checks_kind()
    result = []
    for name, items in u.items():
        if not isinstance(items, list):
            continue
        done, total = _chk_counts(items)
        result.append({"name": name, "items": items, "done": done,
                       "total": total, "tpl": name in _chk_tpls,
                       "kind": _kinds.get(name, "sport")})
    return result


@app.get("/api/search")
async def api_search(q: str = "", request: Request = None):
    """Единый поиск."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    q = (q or "").strip().lower().replace("ё", "е")
    res = {"q": q, "notes": [], "todos": [], "checks": [], "reminders": []}
    if len(q) < 2:
        return res
    notes = _read_json(_NOTES_PATH)
    if isinstance(notes, list):
        for n in notes:
            if not _note_owned(n, _uid):
                continue
            if not isinstance(n, dict):
                continue
            hay = (str(n.get("text", "")) + " " + " ".join(n.get("tags") or [])).lower().replace("ё", "е")
            if q in hay:
                res["notes"].append({
                    "id": n.get("id"),
                    "text": n.get("text", ""),
                    "tags": n.get("tags") or [],
                })
    todos = _read_json(_TODOS_PATH)
    if isinstance(todos, dict):
        owner = todos.get(str(_uid))
        lists = owner if isinstance(owner, dict) else {}
        for lname, items in lists.items():
            if not isinstance(items, list):
                continue
            for it in items:
                if isinstance(it, dict) and q in str(it.get("text", "")).lower().replace("ё", "е"):
                    res["todos"].append({
                        "id": it.get("id"),
                        "text": it.get("text", ""),
                        "done": bool(it.get("done")),
                        "list": lname,
                    })
    try:
        _, u = _read_checks(_uid)
        for name, items in u.items():
            if not isinstance(items, list):
                continue
            nmatch = q in str(name).lower().replace("ё", "е")
            for it in items:
                if isinstance(it, dict) and (q in str(it.get("t", "")).lower().replace("ё", "е") or nmatch):
                    res["checks"].append({
                        "list": name,
                        "text": it.get("t", ""),
                        "done": bool(it.get("d")),
                    })
    except Exception:
        pass
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM reminders WHERE user_id = ? AND enabled IN (?, ?) "
            "ORDER BY next_run_utc_ts ASC",
            (_uid, ENABLED_ACTIVE, ENABLED_PAUSED),
        ).fetchall()
        conn.close()
        for r in rows:
            d = _rem_row_to_dict(r)
            if q in str(d.get("text", "")).lower().replace("ё", "е"):
                res["reminders"].append({
                    "id": d.get("id"),
                    "text": d.get("text", ""),
                    "status": d.get("status"),
                    "datetime_local": d.get("datetime_local"),
                })
    except Exception:
        pass
    for k in ("notes", "todos", "checks", "reminders"):
        res[k] = res[k][:25]
    return res


@app.post("/api/checks/copy")
async def api_checks_copy(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Глубокая копия чек-листа: сохраняет подпункты (s), все отметки сбрасывает.
    Раньше копирование собиралось во фронте через /add и теряло подпункты."""
    src = (body.get("from") or "").strip()
    dst = (body.get("to") or "").strip()
    if not src or not dst:
        return {"ok": False, "error": "empty"}
    d, u = _read_checks(_uid)
    items = u.get(src)
    if not isinstance(items, list):
        return {"ok": False, "error": "not found"}
    if dst in u:
        return {"ok": False, "error": "exists"}
    new_items = []
    for it in items:
        if not isinstance(it, dict):
            continue
        ni = {"t": it.get("t", ""), "d": False}
        subs = it.get("s")
        if isinstance(subs, list) and subs:
            ni["s"] = [{"t": sb.get("t", ""), "d": False}
                       for sb in subs if isinstance(sb, dict)]
        new_items.append(ni)
    u[dst] = new_items
    _write_checks(d, u, _uid)
    return {"ok": True, "count": len(new_items)}


@app.post("/api/checks/create")
async def api_checks_create(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    name = (body.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "empty name"}
    d, u = _read_checks(_uid)
    if name not in u:
        u[name] = []
    _write_checks(d, u, _uid)
    return {"ok": True}


@app.post("/api/checks/remind")
async def api_checks_remind(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Создать напоминание-чек-лист (cl_ref) из Mini App."""
    name = (body.get("name") or "").strip()
    dt_str = (body.get("datetime") or "").strip()
    if not name or not dt_str:
        return {"ok": False, "error": "empty"}
    _, u = _read_checks(_uid)
    if name not in u:
        return {"ok": False, "error": "checklist not found"}
    now_ts = int(time.time())
    cl_json = _mjson.dumps({"cl_ref": name}, ensure_ascii=False)
    daily = bool(body.get("daily"))
    if daily:
        try:
            _tp = dt_str.split("T")[1]
            _h, _m = int(_tp[:2]), int(_tp[3:5])
            assert 0 <= _h < 24 and 0 <= _m < 60
        except Exception:
            return {"ok": False, "error": "bad time"}
        import datetime as _dtm
        _msk = _rem_tz(_dtm.timedelta(hours=3))
        _now = _dtm.datetime.now(_msk)
        _tgt = _now.replace(hour=_h, minute=_m, second=0, microsecond=0)
        if _tgt <= _now:
            _tgt += _dtm.timedelta(days=1)
        next_ts = int(_tgt.timestamp())
        cron_expr = f"{_m} {_h} * * *"
        conn = sqlite3.connect(DB_PATH)
        try:
            cur = conn.execute(
                "INSERT INTO reminders ("
                "chat_id, user_id, thread_id, text, kind, "
                "interval_seconds, weekday_time_hhmm, next_run_utc_ts, "
                "enabled, created_at_utc_ts, source, checklist, cron_expr"
                ") VALUES (?, ?, ?, ?, 'cron', NULL, NULL, ?, ?, ?, 'tg', ?, ?)",
                (
                    _user_chat_thread(_cur_uid())[0],
                    _cur_uid(),
                    _user_chat_thread(_cur_uid())[1],
                    "\U0001f4cb " + name,
                    next_ts,
                    ENABLED_ACTIVE,
                    now_ts,
                    cl_json,
                    cron_expr,
                ),
            )
            new_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        _wake_bot()
        return {"ok": True, "id": new_id, "daily": True}
    try:
        next_ts = _rem_local_to_utc_ts(dt_str)
    except Exception as e:
        return {"ok": False, "error": f"bad datetime: {e}"}
    if next_ts <= now_ts:
        return {"ok": False, "error": "datetime is in the past"}
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "INSERT INTO reminders ("
            "chat_id, user_id, thread_id, text, kind, "
            "interval_seconds, weekday_time_hhmm, next_run_utc_ts, "
            "enabled, created_at_utc_ts, source, checklist"
            ") VALUES (?, ?, ?, ?, 'once', NULL, NULL, ?, ?, ?, 'tg', ?)",
            (
                _user_chat_thread(_cur_uid())[0],
                _cur_uid(),
                _user_chat_thread(_cur_uid())[1],
                "\U0001f4cb " + name,
                next_ts,
                ENABLED_ACTIVE,
                now_ts,
                cl_json,
            ),
        )
        new_id = cur.lastrowid
        conn.commit()
    finally:
        conn.close()
    _wake_bot()
    return {"ok": True, "id": new_id}


@app.post("/api/checks/sub_add")
async def api_checks_sub_add(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Добавить подпункт к пункту чек-листа."""
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    text = (body.get("text") or "").strip()
    if not name or not text:
        return {"ok": False, "error": "empty"}
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        it = items[idx]
        subs = it.get("s")
        if not isinstance(subs, list):
            subs = []
            it["s"] = subs
        subs.append({"t": text, "d": False})
        _chk_sync_parent(it)
        _write_checks(d, u, _uid)
        return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/api/checks/sub_toggle")
async def api_checks_sub_toggle(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Переключить подпункт; родитель пересчитывается автоматически."""
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    sidx = body.get("sidx")
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        it = items[idx]
        subs = it.get("s")
        if isinstance(subs, list) and isinstance(sidx, int) and 0 <= sidx < len(subs):
            subs[sidx]["d"] = not subs[sidx].get("d", False)
            _chk_sync_parent(it)
            _write_checks(d, u, _uid)
            return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/api/checks/sub_edit")
async def api_checks_sub_edit(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Изменить текст подпункта."""
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    sidx = body.get("sidx")
    text = (body.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        it = items[idx]
        subs = it.get("s")
        if isinstance(subs, list) and isinstance(sidx, int) and 0 <= sidx < len(subs):
            subs[sidx]["t"] = text
            _write_checks(d, u, _uid)
            return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/api/checks/sub_delete")
async def api_checks_sub_delete(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Удалить подпункт."""
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    sidx = body.get("sidx")
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        it = items[idx]
        subs = it.get("s")
        if isinstance(subs, list) and isinstance(sidx, int) and 0 <= sidx < len(subs):
            subs.pop(sidx)
            if not subs:
                it.pop("s", None)
            else:
                _chk_sync_parent(it)
            _write_checks(d, u, _uid)
            return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/api/checks/add")
async def api_checks_add(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    name = (body.get("name") or "").strip()
    text = (body.get("text") or "").strip()
    if not name or not text:
        return {"ok": False, "error": "empty"}
    d, u = _read_checks(_uid)
    # Синтаксис «Отжимания: 15, 15, 15» → пункт с подпунктами.
    subs = []
    if ":" in text:
        head, _, tail = text.partition(":")
        head = head.strip()
        parts = [p.strip() for p in tail.split(",") if p.strip()]
        if head and len(parts) >= 2:
            text = head
            subs = [{"t": p, "d": False} for p in parts]
    item = {"t": text, "d": False}
    if subs:
        item["s"] = subs
    u.setdefault(name, []).append(item)
    _write_checks(d, u, _uid)
    return {"ok": True}


@app.post("/api/checks/rename")
async def api_checks_rename(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Переименовать чек-лист + обновить cl_ref в напоминаниях."""
    old = (body.get("old") or "").strip()
    new = (body.get("new") or "").strip()
    if not old or not new:
        return {"ok": False, "error": "empty"}
    d, u = _read_checks(_uid)
    if old not in u:
        return {"ok": False, "error": "not found"}
    if new in u and new != old:
        return {"ok": False, "error": "exists"}
    new_u = {}
    for k, v in u.items():
        new_u[new if k == old else k] = v
    _write_checks(d, new_u, _uid)
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute("SELECT id, checklist FROM reminders WHERE checklist LIKE '%cl_ref%'").fetchall()
        for rid, cl in rows:
            try:
                data = _mjson.loads(cl)
                if isinstance(data, dict) and data.get("cl_ref") == old:
                    data["cl_ref"] = new
                    conn.execute("UPDATE reminders SET checklist = ? WHERE id = ?",
                                 (_mjson.dumps(data, ensure_ascii=False), rid))
            except Exception:
                pass
        conn.commit()
        conn.close()
    except Exception:
        pass
    return {"ok": True}


@app.post("/api/checks/edit")
async def api_checks_edit(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Изменить текст пункта чек-листа."""
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    text = (body.get("text") or "").strip()
    if not name or not text:
        return {"ok": False, "error": "empty"}
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        items[idx]["t"] = text
        _write_checks(d, u, _uid)
        return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/api/checks/set_kind")
async def api_checks_set_kind(body: dict, request: Request = None):
    name = (body.get("name") or "").strip()
    kind = (body.get("kind") or "sport").strip()
    if kind not in ("sport", "general"):
        kind = "sport"
    if not name:
        return {"ok": False, "error": "empty name"}
    d = _read_checks_kind()
    d[name] = kind
    _write_checks_kind(d)
    return {"ok": True, "kind": kind}


@app.post("/api/checks/sub_reset_item")
async def api_checks_sub_reset_item(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """\u0421\u043d\u044f\u0442\u044c \u043e\u0442\u043c\u0435\u0442\u043a\u0438 \u0443 \u0432\u0441\u0435\u0445 \u043f\u043e\u0434\u043f\u0443\u043d\u043a\u0442\u043e\u0432 \u043e\u0434\u043d\u043e\u0433\u043e \u043f\u0443\u043d\u043a\u0442\u0430 (\u0434\u043b\u044f \u043f\u043e\u0434\u0445\u043e\u0434\u043e\u0432)."""
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        it = items[idx]
        subs = it.get("s")
        if isinstance(subs, list):
            for sb in subs:
                if isinstance(sb, dict):
                    sb["d"] = False
            _chk_sync_parent(it)
            _write_checks(d, u, _uid)
            return {"ok": True}
    return {"ok": False, "error": "not found"}


# DAY-PIN v1: пункты чек-листа с днём недели (ПН…ВС отдельным словом) при очистке не сбрасываются
import re as _re_daypin
_CHECK_DAY_RE = _re_daypin.compile(r"(?<![А-Яа-яЁё])(ПН|ВТ|СР|ЧТ|ПТ|СБ|ВС|Пн|Вт|Ср|Чт|Пт|Сб|Вс)(?![А-Яа-яЁё])")


@app.post("/api/checks/reset")
async def api_checks_reset(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    """Снять или проставить отметки у всех пунктов и подпунктов листа."""
    name = (body.get("name") or "").strip()
    done = bool(body.get("done"))
    if not name:
        return {"ok": False, "error": "empty name"}
    d, u = _read_checks(_uid)
    items = u.get(name)
    if not isinstance(items, list):
        return {"ok": False, "error": "not found"}
    for it in items:
        if not isinstance(it, dict):
            continue
        if not done and _CHECK_DAY_RE.search(str(it.get("t") or "")):
            continue  # DAY-PIN v1: день недели в названии — очистка не трогает
        it["d"] = done
        subs = it.get("s")
        if isinstance(subs, list):
            for sb in subs:
                if isinstance(sb, dict):
                    sb["d"] = done
    _write_checks(d, u, _uid)
    return {"ok": True}


@app.post("/api/checks/toggle")
async def api_checks_toggle(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        _it = items[idx]
        _new = not _it.get("d", False)
        _it["d"] = _new
        _subs = _it.get("s")
        if isinstance(_subs, list):
            for _sb in _subs:
                if isinstance(_sb, dict):
                    _sb["d"] = _new
        _write_checks(d, u, _uid)
        return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.post("/api/checks/delete")
async def api_checks_delete(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    name = (body.get("name") or "").strip()
    idx = body.get("idx")
    d, u = _read_checks(_uid)
    items = u.get(name)
    if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
        items.pop(idx)
        _write_checks(d, u, _uid)
        return {"ok": True}
    return {"ok": False, "error": "not found"}


@app.delete("/api/checks")
async def api_checks_drop(name: str, request: Request = None):
    _uid = getattr(request.state, "uid", _CHECKS_UID) if request is not None else _CHECKS_UID
    d, u = _read_checks(_uid)
    if name in u:
        del u[name]
        _write_checks(d, u, _uid)
    return {"ok": True}


@app.put("/api/todos/lists")
async def api_list_rename(name: str, payload: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    new_name = (payload.get("new_name") or "").strip()
    if not new_name:
        return {"ok": False, "error": "empty name"}
    data = _read_json(_TODOS_PATH)
    if not isinstance(data, dict):
        return {"ok": False, "error": "todos.json not dict"}
    cont = _todos_container(data, _uid)
    if name not in cont:
        return {"ok": False, "error": "list not found"}
    if new_name == name:
        return {"ok": True}
    if new_name in cont:
        return {"ok": False, "error": "already exists"}
    new_cont = {}
    for k, v in cont.items():
        new_cont[new_name if k == name else k] = v
    cont.clear()
    cont.update(new_cont)
    _write_json(_TODOS_PATH, data)
    return {"ok": True}


@app.delete("/api/todos/lists")
async def api_list_delete(name: str, move_to_default: bool = False, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_json(_TODOS_PATH)
    if not isinstance(data, dict):
        return {"ok": False, "error": "todos.json not dict"}
    cont = _todos_container(data, _uid)
    if name not in cont:
        return {"ok": False, "error": "list not found"}
    items = cont[name] if isinstance(cont[name], list) else []
    deleted_count = len(items)
    moved = 0
    if move_to_default and items:
        if "default" not in cont or not isinstance(cont.get("default"), list):
            cont["default"] = []
        cont["default"].extend(items)
        moved = len(items)
        deleted_count = 0
    del cont[name]
    _write_json(_TODOS_PATH, data)
    return {"ok": True, "deleted_todos": deleted_count, "moved_to_default": moved}


@app.get("/api/todos/lists")
async def api_todos_lists(request: Request = None):
    """Список имён всех списков задач (ключи из todos.json), default первым."""
    data = _read_json(_TODOS_PATH)
    if not isinstance(data, dict):
        return ["default"]
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    keys = list(_todos_container(data, _uid).keys())
    if "default" in keys:
        keys.remove("default")
        return ["default"] + keys
    return ["default"] + keys if keys else ["default"]



@app.put("/api/todos/{todo_id}")
async def api_todo_update(todo_id: int, payload: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    from datetime import datetime as _dt
    text = (payload.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    new_list = (payload.get("list") or "").strip() or "default"
    data = _read_json(_TODOS_PATH)
    if not isinstance(data, dict):
        return {"ok": False, "error": "todos.json not dict"}
    cont = _todos_container(data, _uid)
    found_list, found_idx, found_todo = None, None, None
    for list_name, items in cont.items():
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items):
            if isinstance(item, dict) and item.get("id") == todo_id:
                found_list, found_idx, found_todo = list_name, i, item
                break
        if found_todo:
            break
    if not found_todo:
        return {"ok": False, "error": "not found"}
    found_todo["text"] = text
    found_todo["edited_at"] = _dt.now().strftime("%Y-%m-%dT%H:%M:%S")
    if new_list == found_list:
        cont[found_list][found_idx] = found_todo
    else:
        del cont[found_list][found_idx]
        if new_list not in cont:
            cont[new_list] = []
        cont[new_list].append(found_todo)
    _write_json(_TODOS_PATH, data)
    return {"ok": True, "id": todo_id, "old_list": found_list, "new_list": new_list}


@app.post("/api/todos")
async def api_todos_create(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    text = (body.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    list_name = (body.get("list") or "default").strip() or "default"

    data = _read_json(_TODOS_PATH)
    if not isinstance(data, dict):
        data = {}
    cont = _todos_container(data, _uid)
    if list_name not in cont:
        cont[list_name] = []

    all_ids = [
        item.get("id", 0)
        for items in cont.values() if isinstance(items, list)
        for item in items if isinstance(item, dict)
    ]
    next_id = max(all_ids, default=0) + 1

    item = {
        "id": next_id,
        "text": text,
        "done": False,
        "created_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
    }
    cont[list_name].append(item)
    _write_json(_TODOS_PATH, data)
    return {"ok": True, "id": next_id, "list": list_name}



@app.post("/api/todo_done/{todo_id}")
async def api_todo_done(todo_id: int, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_json(_TODOS_PATH)
    cont = _todos_container(data, _uid)
    for list_name, items in cont.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and item.get("id") == todo_id:
                item["done"] = not item.get("done", False)
                if item["done"]:
                    item["done_at"] = datetime.now(MSK).strftime("%Y-%m-%d %H:%M")
                else:
                    item.pop("done_at", None)
                _write_json(_TODOS_PATH, data)
                return {"ok": True}
    return {"ok": False}


def _autoclean_key():
    u = _cur_uid()
    return "todos_autoclean" if u == _ADMIN_USER_ID else f"todos_autoclean_{u}"


@app.get("/api/todos/autoclean")
async def api_todos_autoclean_get(request: Request = None):
    """Прочитать настройки авто-очистки выполненных задач."""
    prefs = _read_json(_UIPREFS_PATH)
    if not isinstance(prefs, dict):
        prefs = {}
    cfg = prefs.get(_autoclean_key()) or {}
    return {"ok": True,
            "enabled": bool(cfg.get("enabled", False)),
            "days": int(cfg.get("days", 30))}


@app.post("/api/todos/autoclean")
async def api_todos_autoclean_set(body: dict, request: Request = None):
    """Сохранить настройки авто-очистки. days в диапазоне 1..3650."""
    try:
        _days = int(body.get("days", 30))
    except Exception:
        _days = 30
    _days = max(1, min(3650, _days))
    _enabled = bool(body.get("enabled", False))
    prefs = _read_json(_UIPREFS_PATH)
    if not isinstance(prefs, dict):
        prefs = {}
    prefs[_autoclean_key()] = {"enabled": _enabled, "days": _days}
    _write_json(_UIPREFS_PATH, prefs)
    return {"ok": True, "enabled": _enabled, "days": _days}


@app.post("/api/todos/clear_done")
async def api_todos_clear_done(request: Request = None):
    """Удалить все выполненные задачи владельца + их вложения (через GC)."""
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_json(_TODOS_PATH)
    cont = _todos_container(data, _uid)

    def _dir_bytes(_p):
        _tot = 0
        try:
            for _root, _dirs, _files in os.walk(_p):
                for _f in _files:
                    try:
                        _tot += os.path.getsize(os.path.join(_root, _f))
                    except Exception:
                        pass
        except Exception:
            pass
        return _tot

    done_items = []
    freed = 0
    for _lname, _items in list(cont.items()):
        if not isinstance(_items, list):
            continue
        _keep = []
        for _i in _items:
            if isinstance(_i, dict) and _i.get("done"):
                done_items.append({"list": _lname, "todo": _i})
                if _i.get("id") is not None:
                    freed += _dir_bytes(os.path.join(_ATTACH_DIR, "todo_" + str(_i["id"])))
            else:
                _keep.append(_i)
        cont[_lname] = _keep

    if not done_items:
        return {"ok": False, "error": "\u043d\u0435\u0442 \u0432\u044b\u043f\u043e\u043b\u043d\u0435\u043d\u043d\u044b\u0445 \u0437\u0430\u0434\u0430\u0447"}

    _write_json(_TODOS_PATH, data)
    _undo_record("todos_clear", {"items": done_items},
                 "\u0432\u044b\u043f\u043e\u043b\u043d\u0435\u043d\u043d\u044b\u0445: " + str(len(done_items)))
    removed = _cleanup_orphan_attachments()
    return {"ok": True, "count": len(done_items),
            "folders_removed": removed,
            "freed_mb": round(freed / 1048576, 1)}


@app.delete("/api/todo/{todo_id}")
async def api_todo_delete(todo_id: int, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_json(_TODOS_PATH)
    cont = _todos_container(data, _uid)
    changed = False
    victim = None
    victim_list = None
    for list_name, items in list(cont.items()):
        if not isinstance(items, list):
            continue
        for i in items:
            if isinstance(i, dict) and i.get("id") == todo_id:
                victim, victim_list = i, list_name
                break
        new_items = [i for i in items if not (isinstance(i, dict) and i.get("id") == todo_id)]
        if len(new_items) != len(items):
            cont[list_name] = new_items
            changed = True
    if changed:
        _write_json(_TODOS_PATH, data)
        if victim:
            _undo_record("todo_delete", {"todo": victim, "list": victim_list},
                         "задача «" + str(victim.get("text", ""))[:40] + "»")
        return {"ok": True}
    return {"ok": False}


@app.put("/api/notes/{note_id}")
async def api_note_update(note_id: int, payload: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    from datetime import datetime as _dt
    text = (payload.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    tags = payload.get("tags") or []
    if not isinstance(tags, list):
        tags = []
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "notes.json corrupted"}
    note = next((n for n in notes if n.get("id") == note_id and _note_owned(n, _uid)), None)
    if not note:
        return {"ok": False, "error": "not found"}
    note["text"] = text
    note["tags"] = tags
    note["edited_at"] = _dt.now().strftime("%Y-%m-%dT%H:%M:%S")
    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "id": note_id}


@app.patch("/api/notes/{note_id}/pin")
async def api_note_toggle_pin(note_id: int, request: Request = None):
    """Toggle pinned. Не трогает text/tags — атомарное закрепление."""
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "notes.json corrupted"}
    note = next((n for n in notes if n.get("id") == note_id and _note_owned(n, _uid)), None)
    if not note:
        return {"ok": False, "error": "not found"}
    note["pinned"] = not note.get("pinned", False)
    if note["pinned"] and "pin_order" not in note:
        # новому закреплённому — порядковый номер в конец группы
        _mx = max([(n.get("pin_order") or 0) for n in notes if n.get("pinned")] + [0])
        note["pin_order"] = _mx + 1
    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "id": note_id, "pinned": note["pinned"]}


@app.patch("/api/notes/{note_id}/pin_move")
async def api_note_pin_move(note_id: int, body: dict, request: Request = None):
    """Двигает закреплённую заметку вверх/вниз среди закреплённых (swap pin_order)."""
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    direction = str(body.get("dir", "")).strip()
    if direction not in ("up", "down"):
        return {"ok": False, "error": "bad dir"}
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        return {"ok": False, "error": "notes.json corrupted"}
    # закреплённые владельца, отсортированные по текущему pin_order
    pinned = [n for n in notes if n.get("pinned") and _note_owned(n, _uid)]
    # нормализуем pin_order (у кого нет — по текущему порядку в файле)
    pinned_sorted = sorted(pinned, key=lambda n: n.get("pin_order") if n.get("pin_order") is not None else 1e9)
    for i, n in enumerate(pinned_sorted):
        n["pin_order"] = i + 1
    idx = next((i for i, n in enumerate(pinned_sorted) if n.get("id") == note_id), None)
    if idx is None:
        return {"ok": False, "error": "not found or not pinned"}
    swap = idx - 1 if direction == "up" else idx + 1
    if swap < 0 or swap >= len(pinned_sorted):
        return {"ok": True, "id": note_id, "moved": False}  # уже с краю
    a, b = pinned_sorted[idx], pinned_sorted[swap]
    a["pin_order"], b["pin_order"] = b["pin_order"], a["pin_order"]
    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "id": note_id, "moved": True}


# ── Режим сортировки заметок (per-uid, между устройствами) ────────────
_UIPREFS_PATH = "/root/telegram_bot/Data/ui_prefs.json"


@app.get("/api/notes/sort")
async def api_notes_sort_get(request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    prefs = _read_json(_UIPREFS_PATH)
    if not isinstance(prefs, dict):
        prefs = {}
    val = (prefs.get(str(_uid)) or {}).get("notes_sort", "new")
    return {"ok": True, "sort": val}


@app.post("/api/notes/sort")
async def api_notes_sort_set(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    val = str(body.get("sort", "")).strip()
    if val not in ("new", "old", "pin", "tag"):
        return {"ok": False, "error": "bad sort"}
    prefs = _read_json(_UIPREFS_PATH)
    if not isinstance(prefs, dict):
        prefs = {}
    entry = prefs.get(str(_uid), {})
    entry["notes_sort"] = val
    prefs[str(_uid)] = entry
    _write_json(_UIPREFS_PATH, prefs)
    return {"ok": True, "sort": val}


def _cleanup_orphan_attachments() -> int:
    """Удаляет папки вложений заметок, которых больше нет в notes.json.

    Ленивая уборка: вызывается при удалении заметки. Папку заметки, лежащей
    в undo-буфере, не трогаем — её ещё можно восстановить (TTL 5 мин).
    """
    import shutil as _shutil
    removed = 0
    try:
        if not os.path.isdir(_ATTACH_DIR):
            return 0
        notes = _read_json(_NOTES_PATH)
        alive = {
            str(n.get("id")) for n in notes
            if isinstance(n, dict) and n.get("id") is not None
        } if isinstance(notes, list) else set()

        # заметка в undo-буфере — её вложения нужны для восстановления
        _pend = _undo_pending_note_ids()
        pending = next(iter(_pend)) if len(_pend) == 1 else None
        alive |= _pend

        # Каталоги задач и напоминаний тоже живые — раньше их не было
        # в alive, и уборщик сносил их при удалении ЛЮБОЙ заметки.
        try:
            _td = _read_json(_TODOS_PATH)
            # задачи ВСЕХ пользователей: {uid: {список: [...]}} (+ легаси-плоские списки)
            _conts = [v for v in (_td.values() if isinstance(_td, dict) else []) if isinstance(v, dict)]
            _conts.append({k: v for k, v in (_td.items() if isinstance(_td, dict) else []) if isinstance(v, list)})
            for _cont in _conts:
                for _lst in _cont.values():
                    if isinstance(_lst, list):
                        for _t in _lst:
                            if isinstance(_t, dict) and _t.get("id") is not None:
                                alive.add("todo_" + str(_t["id"]))
        except Exception:
            # Не смогли прочитать задачи — БЕЗОПАСНЕЕ ничего не удалять,
            # чем снести вложения из-за сбоя чтения.
            return 0
        try:
            _conn = sqlite3.connect(DB_PATH)
            for (_rid,) in _conn.execute("SELECT id FROM reminders"):
                alive.add("rem_" + str(_rid))
            _conn.close()
        except Exception:
            return 0
        for name in os.listdir(_ATTACH_DIR):
            path = os.path.join(_ATTACH_DIR, name)
            if not os.path.isdir(path):
                continue
            if name in alive or name == pending:
                continue
            # Незнакомый формат имени — не наше дело, оставляем.
            if not (name.isdigit() or name.startswith("todo_") or name.startswith("rem_")):
                continue
            _shutil.rmtree(path, ignore_errors=True)
            removed += 1
    except Exception:
        pass
    return removed


@app.delete("/api/note/{note_id}")
async def api_note_delete(note_id: int):
    notes = _read_json(_NOTES_PATH)
    if isinstance(notes, list):
        victim = next((n for n in notes if isinstance(n, dict) and n.get("id") == note_id
                       and _note_owned(n, _cur_uid())), None)
        if victim is None:
            return {"ok": False}
        notes = [n for n in notes if n is not victim]
        _write_json(_NOTES_PATH, notes)
        if victim:
            _undo_record("note_delete", {"note": victim},
                         "заметка «" + str(victim.get("text", ""))[:40] + "»")
        # Вложения текущей заметки НЕ трогаем — её можно вернуть через undo.
        # Зато подчищаем сирот от прошлых удалений (ленивая уборка).
        _cleanup_orphan_attachments()
        return {"ok": True}
    return {"ok": False}




# ── Sync API ──────────────────────────────────────────────

@app.get("/api/sync/notes")
async def sync_get_notes():
    """Заметки владельца с UUID для синхронизации с десктопом (чужие не отдаём)."""
    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        notes = []
    # Ensure all notes have uuid
    changed = False
    for n in notes:
        if not n.get("uuid"):
            import uuid as _uuid
            n["uuid"] = str(_uuid.uuid4())
            changed = True
    if changed:
        _write_json(_NOTES_PATH, notes)
    return [n for n in notes if _note_owned(n, _ADMIN_USER_ID)]


@app.post("/api/sync/notes")
async def sync_push_notes(request: Request):
    """Принять заметки с десктопа. Merge по UUID."""
    incoming = await request.json()
    if not isinstance(incoming, list):
        return {"error": "expected list"}

    notes = _read_json(_NOTES_PATH)
    if not isinstance(notes, list):
        notes = []

    # Build uuid index
    by_uuid = {n["uuid"]: n for n in notes if n.get("uuid")}
    max_id = max((n.get("id", 0) for n in notes), default=0)

    added = 0
    updated = 0
    for inc in incoming:
        uid = inc.get("uuid")
        if not uid:
            continue
        if uid in by_uuid:
            # Update: desktop wins if newer
            existing = by_uuid[uid]
            inc_ts = inc.get("ts", 0)
            ex_ts = existing.get("ts", 0)
            if inc_ts > ex_ts:
                existing["text"] = inc.get("text", existing.get("text", ""))
                existing["tags"] = inc.get("tags", existing.get("tags", []))
                existing["pinned"] = inc.get("pinned", existing.get("pinned", False))
                existing["ts"] = inc_ts
                updated += 1
        else:
            # New note from desktop
            max_id += 1
            notes.append({
                "id": max_id,
                "uuid": uid,
                "text": inc.get("text", ""),
                "tags": inc.get("tags", []),
                "pinned": inc.get("pinned", False),
                "ts": inc.get("ts", int(__import__("time").time())),
                "source": "desktop",
                "user_id": _ADMIN_USER_ID,   # синхронизация — только владелец
            })
            added += 1

    _write_json(_NOTES_PATH, notes)
    return {"ok": True, "added": added, "updated": updated, "total": len(notes)}


@app.delete("/api/sync/notes/{note_uuid}")
async def sync_delete_note(note_uuid: str):
    notes = _read_json(_NOTES_PATH)
    if isinstance(notes, list):
        notes = [n for n in notes if not (n.get("uuid") == note_uuid and _note_owned(n, _ADMIN_USER_ID))]
        _write_json(_NOTES_PATH, notes)
        return {"ok": True}
    return {"ok": False}




# ── NP Runner Achievements API ────────────────────────────
import time as _time2

_ACHIEVEMENTS_PATH = "/root/telegram_bot/Data/nprunner_achievements.json"

_NPR_STATE_PATH = "/root/telegram_bot/Data/nprunner_state.json"


def _npr_merge(old: dict, new: dict) -> dict:
    """Числа — максимум, наборы — объединение. Так прогресс не теряется
    ни при игре оффлайн, ни при игре с двух устройств."""
    out = dict(old or {})
    for k in ("best", "wallet"):
        out[k] = max(int(out.get(k) or 0), int(new.get(k) or 0))
    # owned: {id: true}
    owned = dict(out.get("owned") or {})
    owned.update({k: v for k, v in (new.get("owned") or {}).items() if v})
    out["owned"] = owned
    # upgrades/consumables: {id: level} — берём больший уровень
    for key in ("upgrades", "consumables"):
        cur = dict(out.get(key) or {})
        for k, v in (new.get(key) or {}).items():
            try:
                cur[k] = max(int(cur.get(k) or 0), int(v or 0))
            except Exception:
                cur[k] = v
        out[key] = cur
    # modeRecords: {mode: score}
    mr = dict(out.get("modeRecords") or {})
    for k, v in (new.get("modeRecords") or {}).items():
        try:
            mr[k] = max(int(mr.get(k) or 0), int(v or 0))
        except Exception:
            pass
    out["modeRecords"] = mr
    ach = dict(out.get("achievements") or {})
    for k, v in (new.get("achievements") or {}).items():
        if v:
            ach[k] = True
    out["achievements"] = ach
    for k in ("selected", "selectedMode"):
        if new.get(k):
            out[k] = new[k]
    out["updated"] = int(time.time())
    return out


@app.get("/api/nprunner/state/{player_id}")
async def npr_state_get(player_id: str):
    data = _read_json(_NPR_STATE_PATH)
    if not isinstance(data, dict):
        data = {}
    return data.get(player_id, {})


@app.post("/api/nprunner/state/{player_id}")
async def npr_state_post(player_id: str, request: Request):
    incoming = await request.json()
    data = _read_json(_NPR_STATE_PATH)
    if not isinstance(data, dict):
        data = {}
    data[player_id] = _npr_merge(data.get(player_id) or {}, incoming or {})
    _write_json(_NPR_STATE_PATH, data)
    return {"ok": True, "state": data[player_id]}


@app.get("/api/achievements/{player_id}")
async def get_achievements(player_id: str):
    data = _read_json(_ACHIEVEMENTS_PATH)
    if not isinstance(data, dict):
        data = {}
    return data.get(player_id, {"score": 0, "coins": 0, "achievements": [], "games": 0})

@app.post("/api/achievements/{player_id}")
async def save_achievements(player_id: str, request: Request):
    incoming = await request.json()
    data = _read_json(_ACHIEVEMENTS_PATH)
    if not isinstance(data, dict):
        data = {}
    existing = data.get(player_id, {"score": 0, "coins": 0, "achievements": [], "games": 0})
    # Update best score
    existing["score"] = max(existing.get("score", 0), incoming.get("score", 0))
    existing["coins"] = max(existing.get("coins", 0), incoming.get("coins", 0))
    existing["games"] = existing.get("games", 0) + 1
    existing["last_played"] = int(_time2.time())
    # Merge achievements
    old_achs = set(existing.get("achievements", []))
    new_achs = set(incoming.get("achievements", []))
    existing["achievements"] = sorted(old_achs | new_achs)
    data[player_id] = existing
    _write_json(_ACHIEVEMENTS_PATH, data)
    return {"ok": True, "total_achievements": len(existing["achievements"])}

@app.get("/api/leaderboard")
async def get_leaderboard():
    data = _read_json(_ACHIEVEMENTS_PATH)
    if not isinstance(data, dict):
        return []
    board = [{"id": k, "score": v.get("score",0), "coins": v.get("coins",0), "games": v.get("games",0)}
             for k, v in data.items()]
    board.sort(key=lambda x: x["score"], reverse=True)
    return board[:20]


@app.get("/api/prometheus")
async def api_prometheus():
    import urllib.request, json
    def query(q):
        try:
            url = f"http://localhost:9090/api/v1/query?query={urllib.parse.quote(q)}"
            with urllib.request.urlopen(url, timeout=3) as r:
                data = json.loads(r.read())
            return float(data["data"]["result"][0]["value"][1])
        except:
            return None
    def query_range(q, minutes=60):
        try:
            import time
            end = int(time.time())
            start = end - minutes * 60
            url = f"http://localhost:9090/api/v1/query_range?query={urllib.parse.quote(q)}&start={start}&end={end}&step=60"
            with urllib.request.urlopen(url, timeout=3) as r:
                data = json.loads(r.read())
            result = data["data"]["result"]
            if not result:
                return []
            return [{"ts": int(v[0]), "val": float(v[1])} for v in result[0]["values"]]
        except:
            return []
    import urllib.parse
    cpu_now = query('100 - (avg(irate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)')
    ram_total = query('node_memory_MemTotal_bytes')
    ram_free = query('node_memory_MemAvailable_bytes')
    ram_pct = round((1 - ram_free / ram_total) * 100, 1) if ram_total and ram_free else None
    cpu_history = query_range('100 - (avg(irate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)')
    ram_history = query_range('(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100')
    return {
        "cpu_now": round(cpu_now, 1) if cpu_now is not None else None,
        "ram_pct": ram_pct,
        "cpu_history": cpu_history,
        "ram_history": ram_history,
    }

@app.get("/vkapp")
async def vkapp_page(request: Request):
    return _app_html_response(request, "/root/dashboard/miniapp.html")


@app.get("/vkapp_old", response_class=FileResponse)
async def vkapp_old_page():
    return FileResponse(
        "/root/dashboard/vkapp.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


# APPHTML v1: miniapp.html ~630 КБ. Раньше уходил целиком без сжатия и с no-store — на слабом
# 4G страница грузилась десятки секунд. Теперь gzip (~155 КБ) и ETag: телефон хранит копию и
# переспрашивает «не изменилась?» — без изменений ответ 304 в пару сотен байт; после деплоя ETag
# другой, новая версия приходит сразу.
_APP_HTML_CACHE = {}


def _app_html_entry(path):
    import gzip as _gz
    import hashlib as _hl
    st = os.stat(path)
    key = (path, st.st_mtime_ns, st.st_size)
    ent = _APP_HTML_CACHE.get(path)
    if not ent or ent["key"] != key:
        raw = open(path, "rb").read()
        ent = {"key": key, "raw": raw, "gz": _gz.compress(raw, 6),
               "etag": '"' + _hl.sha1(raw).hexdigest()[:20] + '"'}
        _APP_HTML_CACHE[path] = ent
    return ent


def _app_html_response(request, path, media_type="text/html; charset=utf-8", cache="no-cache"):
    from fastapi.responses import Response
    ent = _app_html_entry(path)
    hdr = {"ETag": ent["etag"], "Cache-Control": cache, "Vary": "Accept-Encoding"}
    inm = request.headers.get("if-none-match", "") if request is not None else ""
    if ent["etag"] in [t.strip().removeprefix("W/") for t in inm.split(",")]:
        return Response(status_code=304, headers=hdr)
    ae = request.headers.get("accept-encoding", "") if request is not None else ""
    if "gzip" in ae.lower():
        return Response(ent["gz"], media_type=media_type,
                        headers={**hdr, "Content-Encoding": "gzip"})
    return Response(ent["raw"], media_type=media_type, headers=hdr)


_MINIAPP_HTML = "/root/dashboard/miniapp.html"


@app.get("/miniapp")
async def miniapp_page(request: Request):
    return _app_html_response(request, _MINIAPP_HTML)


@app.get("/miniapp/version")
async def miniapp_version():
    """LIVEUPDATE v1: отпечаток текущей miniapp.html (тот же ETag, что у страницы).
    MiniApp сверяет его раз в минуту и после деплоя обновляется сама, без перезахода.
    Открыт без initData: кроме хэша файла ничего не отдаёт."""
    try:
        v = _app_html_entry(_MINIAPP_HTML)["etag"].strip('"')
    except OSError:
        v = ""
    from fastapi.responses import JSONResponse
    return JSONResponse({"v": v}, headers={"Cache-Control": "no-store"})


@app.get("/miniapp/jsqr.js")
async def miniapp_jsqr(request: Request):
    """QRGALLERY v1: распознавание QR с картинки из галереи (jsQR, Apache-2.0).
    Лежит у нас, а не на CDN: внешние CDN из России открываются через раз.
    Грузится MiniApp только если в телефоне нет встроенного BarcodeDetector."""
    return _app_html_response(request, os.path.join(os.path.dirname(os.path.abspath(__file__)), "jsqr.min.js"),
                              media_type="application/javascript; charset=utf-8",
                              cache="public, max-age=2592000")



import subprocess as _sp

@app.post("/restart/{service}")
async def restart_service(service: str):
    allowed = {"united_bot", "vk_bot"}
    if service not in allowed:
        return {"error": "unknown service"}
    # --no-block: systemd рестартит в фоне, иначе тяжёлый бот не успевает
    # подняться за таймаут и запрос падает с TimeoutExpired
    try:
        r = _sp.run(
            ["systemctl", "restart", "--no-block", service],
            timeout=10, capture_output=True,
        )
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or b"").decode()[:200] or "restart failed"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    return {"ok": True, "service": service}

@app.post("/api/system/errors_clear")
async def api_errors_clear():
    """Пометить текущий момент как «ошибки просмотрены»."""
    try:
        _err_ack_set()
        return {"ok": True}
    except Exception as _e:
        return {"ok": False, "error": str(_e)}


_AIOPS_DIR = Path("/root/ai_ops")


# В ai_ops.log между итогами идут служебные строки разбора («tool read_log(…) -> …», «groq rate limit…»).
# Показываем последний ИТОГ; если после него ещё идёт разбор (свежие служебные строки) — busy.
_AIOPS_STATUS_PREFIXES = ("ok", "paused", "pending", "incident:", "cooldown:", "done:", "action:")


def _aiops_last(path, now=None):
    import re as _r
    import time as _t
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
    except Exception:
        return "", False
    now = now or _t.time()
    busy = False
    for ln in reversed(lines):
        m = _r.match(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$", ln)
        if not m:
            continue
        msg = m.group(2)
        if msg.startswith(_AIOPS_STATUS_PREFIXES):
            return ln, busy and not msg.startswith(("done:", "ok", "paused", "pending", "cooldown:"))
        if msg.startswith(("tool ", "groq ")):
            try:
                if now - _t.mktime(_t.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")) < 300:
                    busy = True
            except Exception:
                pass
    return "", busy


@app.get("/api/aiops/status")
async def api_aiops_status():
    """Состояние AI-Ops и лента последних инцидентов для раздела «Система»."""
    import json as _aj
    _d = _AIOPS_DIR
    paused = (_d / "PAUSE").exists()
    timer = (await _run("systemctl is-active ai_ops.timer 2>/dev/null")).strip()
    try:
        st = _aj.loads((_d / "state.json").read_text(encoding="utf-8"))
    except Exception:
        st = {}
    reports = []
    try:
        for _ln in (_d / "reports.jsonl").read_text(encoding="utf-8").splitlines()[-15:]:
            try:
                reports.append(_aj.loads(_ln))
            except Exception:
                pass
    except Exception:
        pass
    reports.reverse()
    last, busy = _aiops_last((_d / "ai_ops.log"))
    return {"ok": True, "paused": paused,
            "timer": timer.splitlines()[0] if timer else "unknown",
            "pending": st.get("pending", []), "incident": st.get("incident"),
            "last": last[:200], "busy": busy, "reports": reports}


@app.post("/api/aiops/pause")
async def api_aiops_pause(body: dict):
    """Пауза AI-Ops: создаёт/удаляет /root/ai_ops/PAUSE."""
    try:
        _f = _AIOPS_DIR / "PAUSE"
        if body.get("paused"):
            _f.write_text("paused from MiniApp\n", encoding="utf-8")
        elif _f.exists():
            _f.unlink()
        return {"ok": True, "paused": _f.exists()}
    except Exception as _e:
        return {"ok": False, "error": str(_e)[:200]}


@app.post("/api/aiops/audit")
async def api_aiops_audit():
    """Фоновый ИИ-аудит без действий (--force --dry). Отчёт — в топик и в ленту."""
    import subprocess as _asp
    running = (await _run("pgrep -f 'ai_ops.p[y] --force' 2>/dev/null")).strip()
    if running:
        return {"ok": False, "error": "аудит уже идёт"}
    try:
        _asp.Popen(["/usr/bin/python3", "/root/ai_ops/ai_ops.py", "--force", "--dry"],
                   stdout=_asp.DEVNULL, stderr=_asp.DEVNULL, start_new_session=True)
        return {"ok": True}
    except Exception as _e:
        return {"ok": False, "error": str(_e)[:200]}


@app.post("/api/system/selfcheck")
async def api_system_selfcheck():
    """Живая проверка канала: бот polling, VPN-выход, Telegram, Groq."""
    _socks = "127.0.0.1:1081"
    checks = []
    try:
        _act = (await _run("systemctl is-active united_bot 2>/dev/null")).strip()
        checks.append({"name": "Бот (polling)", "ok": _act == "active", "detail": _act or "unknown"})
    except Exception as _e:
        checks.append({"name": "Бот (polling)", "ok": False, "detail": str(_e)[:80]})
    try:
        _out = (await _run("curl -s -m 8 --socks5 " + _socks + " https://ipinfo.io/json 2>/dev/null")).strip()
        import json as _js
        _info = _js.loads(_out) if _out else {}
        checks.append({"name": "VPN-выход", "ok": bool(_info.get("country")),
                       "detail": str(_info.get("country") or "?") + " / " + str(_info.get("ip") or "?")})
    except Exception as _e:
        checks.append({"name": "VPN-выход", "ok": False, "detail": str(_e)[:80]})
    try:
        _tc = (await _run("curl -s -o /dev/null -m 8 -w '%{http_code}' --socks5 " + _socks + " https://api.telegram.org 2>/dev/null")).strip()
        checks.append({"name": "Telegram", "ok": _tc not in ("", "000"), "detail": "HTTP " + (_tc or "нет ответа")})
    except Exception as _e:
        checks.append({"name": "Telegram", "ok": False, "detail": str(_e)[:80]})
    try:
        try:
            with open("/root/telegram_bot/Data/groq_key.txt", encoding="utf-8") as _f:
                _key = _f.read().strip()
        except Exception:
            _key = ""
        _gc = (await _run("curl -s -o /dev/null -m 12 --socks5 " + _socks + " -H 'Authorization: Bearer " + _key + "' -w '%{http_code}' https://api.groq.com/openai/v1/models 2>/dev/null")).strip()
        checks.append({"name": "Groq", "ok": _gc == "200", "detail": "HTTP " + (_gc or "нет ответа")})
    except Exception as _e:
        checks.append({"name": "Groq", "ok": False, "detail": str(_e)[:80]})
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


@app.get("/api/system")
async def api_system():
    """Сводка состояния VPS для вкладки «Система» в Mini App."""
    svcs = await get_services()
    sys_info = await get_system()
    hc = get_healthchecks()
    errs = await get_errors()
    return {
        "services": svcs,
        "system": sys_info,
        "healthchecks": hc,
        "errors": errs,
        "ts": datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.get("/", response_class=HTMLResponse)
async def index():
    svcs = await get_services()
    sys_info = await get_system()
    hc = get_healthchecks()
    rems = get_reminders()
    errs = await get_errors()
    now = datetime.now(MSK).strftime("%d.%m.%Y %H:%M:%S MSK")
    metrics = get_metrics()
    import json as _json
    html = HTML
    html = html.replace("{{metrics_json}}", _json.dumps(metrics))
    for k, v in [("{{timestamp}}", now), ("{{services_html}}", _render_services(svcs)),
                  ("{{system_html}}", _render_system(sys_info)),
                  ("{{hc_html}}", _render_hc(hc)), ("{{reminders_html}}", _render_reminders(rems)),
                  ("{{errors_html}}", _render_errors(errs))]:
        html = html.replace(k, v)
    return html


# ─────────────────────── REMINDERS API ────────────────────────────────
# Added by patch_dashboard_reminders_api.py
from datetime import datetime as _rem_dt, timezone as _rem_tz
from pydantic import BaseModel as _RemBaseModel
from typing import Optional as _RemOptional

ADMIN_USER_ID_FOR_REMINDERS = 507121583
ADMIN_CHAT_ID_FOR_REMINDERS = -1003710661511  # топик группы «Напоминания»
ADMIN_THREAD_ID_FOR_REMINDERS = 837


def _wake_bot() -> None:
    """Будит поллер бота после прямой вставки напоминания в БД."""
    try:
        import subprocess as _sp
        from os import environ as _oe
        _env = dict(_oe)
        _env["LD_PRELOAD"] = ""
        _sp.run(["curl", "-sS", "--max-time", "3", "-X", "POST",
                 "http://127.0.0.1:9102/wake"],
                capture_output=True, timeout=6, env=_env)
    except Exception:
        pass

ENABLED_ACTIVE = 1
ENABLED_DISABLED = 0
ENABLED_PAUSED = 2


class _RemCreateBody(_RemBaseModel):
    text: str
    datetime: str  # "YYYY-MM-DDTHH:MM" local Europe/Moscow
    kind: str = "once"
    at_ts: _RemOptional[int] = None  # точный момент (unix, с секундами) — таймер MiniApp; важнее datetime


class _RemPatchBody(_RemBaseModel):
    text: _RemOptional[str] = None
    datetime: _RemOptional[str] = None  # "YYYY-MM-DDTHH:MM" local
    geo_lat: _RemOptional[float] = None
    geo_lon: _RemOptional[float] = None
    geo_radius_m: _RemOptional[int] = None
    geo_place_name: _RemOptional[str] = None


def _rem_local_to_utc_ts(dt_str: str) -> int:
    """Convert 'YYYY-MM-DDTHH:MM' (Europe/Moscow) to unix ts."""
    s = dt_str.replace(" ", "T")
    dt_naive = _rem_dt.strptime(s, "%Y-%m-%dT%H:%M")
    # Treat input as Moscow time (UTC+3, no DST)
    moscow = _rem_tz(__import__("datetime").timedelta(hours=3))
    dt_msk = dt_naive.replace(tzinfo=moscow)
    return int(dt_msk.timestamp())


def _rem_row_to_dict(row) -> dict:
    next_ts = row["next_run_utc_ts"]
    moscow = _rem_tz(__import__("datetime").timedelta(hours=3))
    dt_local = _rem_dt.fromtimestamp(next_ts, tz=moscow)
    enabled = row["enabled"]
    if enabled == ENABLED_ACTIVE:
        status = "active"
    elif enabled == ENABLED_PAUSED:
        status = "paused"
    else:
        status = "disabled"
    _nr = []
    _kind = row["kind"]
    if _kind and _kind != "once" and row["weekday_time_hhmm"]:
        try:
            _RU_MON = ["янв","фев","мар","апр","май","июн","июл","авг","сен","окт","ноя","дек"]
            _RU_DOW = ["пн","вт","ср","чт","пт","сб","вс"]
            _occ = _rr.next_occurrences(_kind, row["weekday_time_hhmm"], 3)
            _now_year = _dt_skip.now(_ZI_skip("Europe/Moscow")).year
            _show_year = len({d.year for d in _occ}) > 1 or (bool(_occ) and _occ[0].year != _now_year)
            def _fmt_occ(d):
                _base = f"{_RU_DOW[d.weekday()]}, {d.day} {_RU_MON[d.month-1]}"
                if _show_year:
                    _base += f" {d.year}"
                return f"{_base} {d.strftime('%H:%M')}"
            _nr = [_fmt_occ(d) for d in _occ]
        except Exception:
            _nr = []
    return {
        "id": row["id"],
        "text": row["text"],
        "kind": row["kind"],
        "datetime_local": dt_local.strftime("%Y-%m-%dT%H:%M"),
        "datetime_iso": dt_local.isoformat(),
        "next_run_utc_ts": next_ts,
        "status": status,
        "next_runs": _nr,
        "enabled": enabled,
        "interval_seconds": row["interval_seconds"],
        "geo_lat": row["geo_lat"] if "geo_lat" in row.keys() else None,
        "geo_lon": row["geo_lon"] if "geo_lon" in row.keys() else None,
        "geo_radius_m": row["geo_radius_m"] if "geo_radius_m" in row.keys() else None,
        "geo_place_name": row["geo_place_name"] if "geo_place_name" in row.keys() else None,
        "weekday_time_hhmm": row["weekday_time_hhmm"],
        "attachments": (_json.loads(row["attachments"])
                        if "attachments" in row.keys() and row["attachments"]
                        else []),
    }


@app.get("/api/rem_settings")
async def api_rem_settings_get():
    conn = sqlite3.connect(DB_PATH)
    try:
        try:
            row = conn.execute(
                "SELECT escalate_every FROM user_settings WHERE user_id = ?",
                (_cur_uid(),),
            ).fetchone()
        except Exception:
            row = None
        ev = int(row[0]) if row and row[0] is not None else 600
    finally:
        conn.close()
    return {"ok": True, "escalate_every": ev}


@app.post("/api/rem_settings")
async def api_rem_settings_set(body: dict):
    try:
        ev = int(body.get("escalate_every", 600))
    except (TypeError, ValueError):
        return {"ok": False, "error": "bad value"}
    if ev < 0:
        ev = 0
    if ev > 0 and ev < 60:
        ev = 60          # минимум 1 минута, если включено
    if ev > 7200:
        ev = 7200        # максимум 2 часа
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            "INSERT INTO user_settings (user_id, escalate_every) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET escalate_every = excluded.escalate_every",
            (_cur_uid(), ev),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "escalate_every": ev}


_DIGEST_CFG_PATH = Path("/root/telegram_bot/Data/digest_config.json")


def _notify_time_read(uid=None) -> str:
    try:
        cfg = _json.loads(_DIGEST_CFG_PATH.read_text(encoding="utf-8"))
        t = cfg.get(str(uid if uid is not None else _ADMIN_USER_ID), {}).get("time", "07:30")
        hh, mm = map(int, t.split(":"))
        return f"{hh:02d}:{mm:02d}"
    except Exception:
        return "07:30"


_SYSNOTIFY_CFG_PATH = Path("/root/telegram_bot/Data/sysnotify_config.json")


def _sysnotify_read() -> dict:
    try:
        cfg = _json.loads(_SYSNOTIFY_CFG_PATH.read_text(encoding="utf-8"))
        if isinstance(cfg, dict):
            return cfg
    except Exception:
        pass
    return {}


@app.get("/api/sysnotify")
async def api_sysnotify_get(request: Request = None):
    cfg = _sysnotify_read()
    b = cfg.get("backup") or {}
    try:
        h = int(b.get("h", 3)); m = int(b.get("m", 0))
        if not (0 <= h < 24 and 0 <= m < 60):
            h, m = 3, 0
    except Exception:
        h, m = 3, 0
    return {"ok": True, "backup_time": f"{h:02d}:{m:02d}"}


@app.post("/api/sysnotify")
async def api_sysnotify_set(body: dict, request: Request = None):
    t = str(body.get("backup_time", "")).strip()
    try:
        hh, mm = map(int, t.split(":"))
        assert 0 <= hh <= 23 and 0 <= mm <= 59
    except Exception:
        return {"ok": False, "error": "bad time"}
    cfg = _sysnotify_read()
    b = cfg.get("backup") or {}
    b["h"] = hh; b["m"] = mm
    cfg["backup"] = b
    fd, tmp = tempfile.mkstemp(dir=str(_SYSNOTIFY_CFG_PATH.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        _json.dump(cfg, f, ensure_ascii=False)
    os.replace(tmp, str(_SYSNOTIFY_CFG_PATH))
    return {"ok": True, "backup_time": f"{hh:02d}:{mm:02d}"}


@app.get("/api/notify_time")
async def api_notify_time_get(request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    return {"ok": True, "time": _notify_time_read(_uid)}


@app.post("/api/notify_time")
async def api_notify_time_set(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    t = str(body.get("time", "")).strip()
    try:
        hh, mm = map(int, t.split(":"))
        assert 0 <= hh <= 23 and 0 <= mm <= 59
    except Exception:
        return {"ok": False, "error": "bad time"}
    t_norm = f"{hh:02d}:{mm:02d}"
    try:
        cfg = _json.loads(_DIGEST_CFG_PATH.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}
    uid = str(_uid)
    entry = cfg.get(uid, {"enabled": True})
    entry["time"] = t_norm
    cfg[uid] = entry
    fd, tmp = tempfile.mkstemp(dir=str(_DIGEST_CFG_PATH.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        _json.dump(cfg, f, ensure_ascii=False)
    os.replace(tmp, str(_DIGEST_CFG_PATH))
    return {"ok": True, "time": t_norm}


# ── Мониторинг входящих ЛС (userbot on/off через флаг-файл) ────────────
_MONITOR_FLAG = Path("/root/tg_userbot/Data/monitor_disabled")


def _monitor_enabled() -> bool:
    # наличие файла = ВЫКЛ; нет файла = ВКЛ (дефолт — оповещать)
    return not _MONITOR_FLAG.exists()


@app.get("/api/monitor")
async def api_monitor_get(request: Request = None):
    return {"ok": True, "enabled": _monitor_enabled()}


@app.post("/api/monitor")
async def api_monitor_set(body: dict, request: Request = None):
    enabled = bool(body.get("enabled", True))
    try:
        _MONITOR_FLAG.parent.mkdir(parents=True, exist_ok=True)
        if enabled:
            # включить мониторинг = убрать флаг «выключено»
            try:
                _MONITOR_FLAG.unlink()
            except FileNotFoundError:
                pass
        else:
            # выключить = создать флаг
            _MONITOR_FLAG.write_text("disabled", encoding="utf-8")
        return {"ok": True, "enabled": _monitor_enabled()}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


_QUIET_PATH = Path("/root/telegram_bot/Data/quiet_hours.json")


def _quiet_read(uid=None) -> dict:
    try:
        d = _json.loads(_QUIET_PATH.read_text(encoding="utf-8"))
        e = d.get(str(uid if uid is not None else _ADMIN_USER_ID))
        if e and "start" in e and "end" in e:
            return {"enabled": True, "start": e["start"], "end": e["end"]}
    except Exception:
        pass
    return {"enabled": False, "start": "23:00", "end": "08:00"}


@app.get("/api/quiet_hours")
async def api_quiet_get(request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    r = _quiet_read(_uid)
    return {"ok": True, **r}


@app.post("/api/quiet_hours")
async def api_quiet_set(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    enabled = bool(body.get("enabled"))
    try:
        d = _json.loads(_QUIET_PATH.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            d = {}
    except Exception:
        d = {}
    uid = str(_uid)
    if not enabled:
        d.pop(uid, None)
    else:
        def _norm(s):
            hh, mm = map(int, str(s).split(":"))
            assert 0 <= hh <= 23 and 0 <= mm <= 59
            return f"{hh:02d}:{mm:02d}"
        try:
            st = _norm(body.get("start", "23:00"))
            en = _norm(body.get("end", "08:00"))
        except Exception:
            return {"ok": False, "error": "bad time"}
        d[uid] = {"start": st, "end": en}
    fd, tmp = tempfile.mkstemp(dir=str(_QUIET_PATH.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        _json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, str(_QUIET_PATH))
    return {"ok": True, **_quiet_read()}


_TEMPLATES_PATH = "/root/telegram_bot/Data/templates.json"


def _tpl_load() -> dict:
    """Реестр шаблонов: {"rem": [id...], "check": ["Имя"...]}.
    Признак шаблона хранится ЗДЕСЬ, а не в тексте записи."""
    try:
        with open(_TEMPLATES_PATH, "r", encoding="utf-8") as f:
            d = _mjson.load(f)
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    for k in ("rem", "check"):
        if not isinstance(d.get(k), list):
            d[k] = []
    return d


def _tpl_save(d: dict) -> None:
    _write_json(_TEMPLATES_PATH, d)


def _tpl_ids(kind: str) -> set:
    return set(_tpl_load().get(kind) or [])


@app.post("/api/template/toggle")
async def api_template_toggle(body: dict):
    """Пометить/снять пометку шаблона. type: rem | check, key: id | имя."""
    kind = (body.get("type") or "").strip()
    key = body.get("key")
    if kind not in ("rem", "check") or key in (None, ""):
        return {"ok": False, "error": "bad args"}
    if kind == "rem":
        try:
            key = int(key)
        except Exception:
            return {"ok": False, "error": "bad key"}
        _c = sqlite3.connect(DB_PATH)
        try:
            _mine = _c.execute("SELECT 1 FROM reminders WHERE id=? AND user_id=?", (key, _cur_uid())).fetchone()
        finally:
            _c.close()
        if not _mine:
            return {"ok": False, "error": "not found"}
    d = _tpl_load()
    lst = d.get(kind) or []
    if key in lst:
        lst = [x for x in lst if x != key]
        state = False
    else:
        lst = lst + [key]
        state = True
    d[kind] = lst
    _tpl_save(d)
    return {"ok": True, "tpl": state}


@app.get("/api/reminders")
async def api_reminders_list(request: Request = None):
    """List reminders (active + paused) for the current user."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM reminders WHERE user_id = ? AND enabled IN (?, ?) "
            "ORDER BY next_run_utc_ts ASC",
            (_uid, ENABLED_ACTIVE, ENABLED_PAUSED),
        ).fetchall()
    finally:
        conn.close()
    _tpls = _tpl_ids("rem")
    _items = []
    for r in rows:
        _it = _rem_row_to_dict(r)
        _it["tpl"] = _it.get("id") in _tpls
        _items.append(_it)
    return {"items": _items}


def _user_chat_or_owner(uid):
    """chat_id получателя из реестра users.json.
    Если uid нет в реестре: для обычного пользователя — его ЛС (chat_id==uid),
    и лишь как последний резерв (uid<=0 или сам owner) — owner-чат.
    Для доставки напоминаний/ДР в чат владельца записи."""
    try:
        d = _json.loads(open("/root/telegram_bot/Data/users.json", encoding="utf-8").read())
        cid = d.get(str(int(uid)), {}).get("chat_id")
        if cid is not None:
            return int(cid)
    except Exception:
        pass
    # НЕ найден в реестре: для обычного пользователя шлём в его ЛС
    # (в Telegram личный chat_id == user_id), а НЕ молча в owner-группу —
    # иначе чужое напоминание утекает в чат владельца. Owner сюда не
    # доходит: у него отдельная ветка в _user_chat_thread выше.
    try:
        _u = int(uid)
        if _u > 0 and _u != ADMIN_USER_ID_FOR_REMINDERS:
            return _u
    except Exception:
        pass
    return ADMIN_CHAT_ID_FOR_REMINDERS


def _user_chat_thread(uid):
    """Согласованная пара (chat_id, thread_id) для доставки напоминаний.
    Owner -> групповой топик «Напоминания» (837). Остальные -> их личка
    (thread None; bot_poller обнулит thread при chat_id>=0)."""
    try:
        if int(uid) == ADMIN_USER_ID_FOR_REMINDERS:
            return ADMIN_CHAT_ID_FOR_REMINDERS, ADMIN_THREAD_ID_FOR_REMINDERS
    except Exception:
        pass
    return _user_chat_or_owner(uid), None


@app.post("/api/reminders")
async def api_reminders_create(body: _RemCreateBody, request: Request = None):
    """Create a one-off reminder."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    _rem_chat, _rem_thread = _user_chat_thread(_uid)
    text = (body.text or "").strip()
    if not text:
        return {"ok": False, "error": "empty text"}
    now_ts = int(time.time())
    if body.at_ts is not None:
        # таймер: «HH:MM» срезал бы секунды и сообщение пришло бы раньше конца
        next_ts = int(body.at_ts)
        if next_ts > now_ts + 366 * 86400:
            return {"ok": False, "error": "at_ts too far"}
    else:
        try:
            next_ts = _rem_local_to_utc_ts(body.datetime)
        except Exception as e:
            return {"ok": False, "error": f"bad datetime: {e}"}
    if next_ts <= now_ts:
        return {"ok": False, "error": "datetime is in the past"}

    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "INSERT INTO reminders ("
            "chat_id, user_id, thread_id, text, kind, "
            "interval_seconds, weekday_time_hhmm, next_run_utc_ts, "
            "enabled, created_at_utc_ts, source"
            ") VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, 'tg')",
            (
                _rem_chat,
                _uid,
                _rem_thread,
                text,
                body.kind or "once",
                next_ts,
                ENABLED_ACTIVE,
                now_ts,
            ),
        )
        new_id = cur.lastrowid
        conn.commit()
    finally:
        conn.close()
    _wake_bot()
    return {"ok": True, "id": new_id}



def _recur_edit_cols(kind, cur_spec, cur_interval, dt_str):
    from datetime import time as _t, timedelta as _td
    _UTC = _ZI_skip("UTC"); _MSK = _ZI_skip("Europe/Moscow")
    anchor = _rem_dt.strptime(dt_str.replace(" ", "T"), "%Y-%m-%dT%H:%M")
    hhmm = f"{anchor.hour:02d}:{anchor.minute:02d}"

    if kind == "every":
        return {"next_run_utc_ts": _rem_local_to_utc_ts(dt_str)}

    if kind == "weekly":
        new_spec = f"{anchor.weekday()}|{hhmm}"
    elif kind == "monthly":
        new_spec = f"{anchor.day}|{hhmm}"
    elif kind == "yearly":
        new_spec = f"{anchor.month}-{anchor.day}|{hhmm}"
    elif kind == "multi_weekly":
        try:
            wds = _rr.decode_spec("multi_weekly", cur_spec).get("weekdays") or [anchor.weekday()]
        except Exception:
            wds = [anchor.weekday()]
        wd_str = ",".join(str(w) for w in sorted(set(int(x) for x in wds)))
        new_spec = f"{wd_str}|{hhmm}"
    elif kind == "weekdays":
        new_spec = hhmm
    else:
        return {"next_run_utc_ts": _rem_local_to_utc_ts(dt_str)}

    if kind == "weekdays":
        now_l = _dt_skip.now(_MSK)
        cand = _dt_skip.combine(now_l.date(), _t(anchor.hour, anchor.minute), tzinfo=_MSK)
        if cand <= now_l:
            cand += _td(days=1)
        while cand.weekday() >= 5:
            cand += _td(days=1)
        nxt = cand
    else:
        occ = _rr.next_occurrences(kind, new_spec, 1)
        if not occ:
            raise ValueError(f"no occ {kind}/{new_spec}")
        nxt = occ[0]
    return {"weekday_time_hhmm": new_spec,
            "next_run_utc_ts": int(nxt.astimezone(_UTC).timestamp())}


@app.patch("/api/reminders/{rid}")
async def api_reminders_patch(rid: int, body: _RemPatchBody, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    sets = []
    params = []
    if body.text is not None:
        sets.append("text = ?")
        params.append(body.text.strip())
    if body.datetime is not None:
        _conn_k = sqlite3.connect(DB_PATH)
        try:
            _krow = _conn_k.execute(
                "SELECT kind, weekday_time_hhmm, interval_seconds "
                "FROM reminders WHERE id = ? AND user_id = ?",
                (rid, _uid),
            ).fetchone()
        finally:
            _conn_k.close()
        if _krow is None:
            return {"ok": False, "error": "not found"}
        try:
            _cols = _recur_edit_cols(_krow[0], _krow[1], _krow[2], body.datetime)
        except Exception as e:
            return {"ok": False, "error": f"bad datetime: {e}"}
        for _c, _v in _cols.items():
            sets.append(f"{_c} = ?")
            params.append(_v)
    # Гео-поля (используем model_fields_set чтобы отличить None от не-передано)
    fields_set = body.model_fields_set if hasattr(body, "model_fields_set") else set()
    for geo_col in ("geo_lat", "geo_lon", "geo_radius_m", "geo_place_name"):
        if geo_col in fields_set:
            sets.append(f"{geo_col} = ?")
            params.append(getattr(body, geo_col))
    if not sets:
        return {"ok": False, "error": "nothing to update"}
    params.extend([rid, _uid])
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            f"UPDATE reminders SET {', '.join(sets)} "
            f"WHERE id = ? AND user_id = ?",
            tuple(params),
        )
        conn.commit()
        affected = cur.rowcount
    finally:
        conn.close()
    return {"ok": affected > 0}


from datetime import datetime as _dt_skip
from zoneinfo import ZoneInfo as _ZI_skip

_SKIP_CALENDAR_KINDS = {"weekdays", "weekly", "monthly", "yearly", "multi_weekly"}


def _compute_skip_ts(kind, weekday_time_hhmm, interval_seconds, cur_next_run_utc_ts):
    """Следующий next_run для пропуска ближайшего срабатывания. (ok, ts|error)."""
    if kind in ("once", "geo"):
        return False, "нельзя пропустить разовое"
    if kind == "every":
        if not interval_seconds:
            return False, "no interval"
        return True, int(cur_next_run_utc_ts) + int(interval_seconds)
    if kind == "cron":
        return False, "cron не поддерживается"
    if kind in _SKIP_CALENDAR_KINDS:
        if not weekday_time_hhmm:
            return False, "no spec"
        _utc = _ZI_skip("UTC"); _msk = _ZI_skip("Europe/Moscow")
        cur_local = _dt_skip.fromtimestamp(int(cur_next_run_utc_ts), tz=_utc).astimezone(_msk)
        try:
            nxt = _rr.next_occurrences(kind, weekday_time_hhmm, 1, now_local=cur_local)[0]
        except (ValueError, KeyError) as e:
            return False, f"spec error: {e}"
        return True, int(nxt.astimezone(_utc).timestamp())
    return False, f"unknown kind: {kind}"


@app.post("/api/reminders/{rid}/skip")
async def api_reminder_skip(rid: int, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    """Пропустить ближайшее срабатывание повторяющегося: сдвинуть next_run на итерацию вперёд."""
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT kind, weekday_time_hhmm, interval_seconds, next_run_utc_ts "
            "FROM reminders WHERE id = ? AND user_id = ? AND enabled IN (?, ?)",
            (rid, _uid, ENABLED_ACTIVE, ENABLED_PAUSED),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "not found"}
        kind, wt, interval, cur_ts = row[0], row[1], row[2], row[3]
        ok, res = _compute_skip_ts(kind, wt, interval, cur_ts)
        if not ok:
            return {"ok": False, "error": res}
        cur = conn.execute(
            "UPDATE reminders SET next_run_utc_ts = ?, enabled = ? WHERE id = ? AND user_id = ?",
            (int(res), ENABLED_ACTIVE, rid, _uid),
        )
        conn.commit()
        affected = cur.rowcount
    finally:
        conn.close()
    if not affected:
        return {"ok": False, "error": "not updated"}
    return {"ok": True, "next_run": int(res)}


def _tg_cleanup_rem_msgs(rid: int) -> int:
    """Гасит сообщения напоминания в чате.

    У самого первого (оригинального) снимает кнопки,
    остальные повторы удаляет.
    """
    import logging
    import httpx
    log = logging.getLogger("dashboard")
    token = _bot_token()
    if not token:
        log.warning("rem cleanup: no bot token")
        return 0
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT chat_id, msg_id, ts FROM rem_msgs WHERE rem_id=? ORDER BY ts ASC, msg_id ASC",
            (rid,)).fetchall()
    except Exception as e:
        log.warning("rem cleanup: select failed id=%s err=%r", rid, e)
        rows = []
    finally:
        conn.close()
    log.info("rem cleanup start | id=%s rows=%s %s", rid, len(rows),
             [(r[1], r[2]) for r in rows])
    if not rows:
        return 0
    base = "https://api.telegram.org/bot%s/" % token
    done = 0
    try:
        with httpx.Client(proxy=_groq_proxy_url(), timeout=15) as c:
            for idx, (cid, mid, _ts) in enumerate(rows):
                act = "editMessageReplyMarkup" if idx == 0 else "deleteMessage"
                try:
                    r = c.post(base + act, json={"chat_id": cid, "message_id": mid})
                    if r.status_code == 200:
                        done += 1
                    else:
                        log.warning("rem cleanup: %s mid=%s -> %s %s",
                                    act, mid, r.status_code, r.text[:200])
                except Exception as e:
                    log.warning("rem cleanup: %s mid=%s err=%r", act, mid, e)
    except Exception as e:
        log.warning("rem cleanup: client failed id=%s err=%r", rid, e)
    # Чистим таблицу только после обработки.
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("DELETE FROM rem_msgs WHERE rem_id=?", (rid,))
        conn.commit()
    except Exception as e:
        log.warning("rem cleanup: delete rows failed id=%s err=%r", rid, e)
    finally:
        conn.close()
    log.info("rem cleanup done | id=%s ok=%s/%s", rid, done, len(rows))
    return done


@app.post("/api/reminders/{rid}/done")
async def api_reminder_done(rid: int, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    """Отметить выполненным.

    Разовое выключается, повторяющееся сдвигается на следующий раз.
    Счётчик эскалации сбрасывается в любом случае — иначе «Повторно (N)»
    утечёт в следующий цикл.
    """
    import time as _t
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT kind, weekday_time_hhmm, interval_seconds, next_run_utc_ts "
            "FROM reminders WHERE id = ? AND user_id = ? AND enabled IN (?, ?)",
            (rid, _uid, ENABLED_ACTIVE, ENABLED_PAUSED),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "not found"}
        kind, wt, interval, cur_ts = row[0], row[1], row[2], row[3]
        now_ts = int(_t.time())
        if str(kind) == "once":
            cur = conn.execute(
                "UPDATE reminders SET enabled = ?, escalate_count = 0 "
                "WHERE id = ? AND user_id = ?",
                (ENABLED_DISABLED, rid, _uid),
            )
            nxt = None
        else:
            if str(kind) == "every" and interval:
                # next_run у interval-напоминаний может быть заглушкой
                # на 10 лет вперёд, поэтому считаем от сейчас.
                nxt = now_ts + int(interval)
            else:
                ok, res = _compute_skip_ts(kind, wt, interval, cur_ts)
                if not ok:
                    return {"ok": False, "error": res}
                nxt = int(res)
            cur = conn.execute(
                "UPDATE reminders SET next_run_utc_ts = ?, enabled = ?, "
                "escalate_count = 0 WHERE id = ? AND user_id = ?",
                (int(nxt), ENABLED_ACTIVE, rid, _uid),
            )
        conn.commit()
        affected = cur.rowcount
    finally:
        conn.close()
    if not affected:
        return {"ok": False, "error": "not updated"}
    removed = await asyncio.to_thread(_tg_cleanup_rem_msgs, rid)
    return {"ok": True, "next_run": nxt, "removed": removed}


@app.post("/api/reminders/{rid}/pause")
async def api_reminders_pause(rid: int, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "UPDATE reminders SET enabled = ? "
            "WHERE id = ? AND user_id = ? AND enabled = ?",
            (ENABLED_PAUSED, rid, _uid, ENABLED_ACTIVE),
        )
        conn.commit()
        affected = cur.rowcount
    finally:
        conn.close()
    return {"ok": affected > 0}


@app.post("/api/reminders/{rid}/resume")
async def api_reminders_resume(rid: int, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    """Resume paused reminder. If its next_run is in the past — push to now+60s."""
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT next_run_utc_ts FROM reminders WHERE id = ? AND user_id = ?",
            (rid, _uid),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "not found"}
        now_ts = int(time.time())
        new_ts = max(int(row[0]), now_ts + 60)
        cur = conn.execute(
            "UPDATE reminders SET enabled = ?, next_run_utc_ts = ? "
            "WHERE id = ? AND user_id = ? AND enabled = ?",
            (ENABLED_ACTIVE, new_ts, rid, _uid, ENABLED_PAUSED),
        )
        conn.commit()
        affected = cur.rowcount
    finally:
        conn.close()
    return {"ok": affected > 0}


@app.delete("/api/reminders/{rid}")
async def api_reminders_delete(rid: int, request: Request = None):
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        # запомним текст и прежний enabled — для undo (удаление тут soft: enabled=DISABLED)
        row = conn.execute(
            "SELECT text, enabled FROM reminders WHERE id = ? AND user_id = ?",
            (rid, _uid),
        ).fetchone()
        cur = conn.execute(
            "UPDATE reminders SET enabled = ?, escalate_count = 0 "
            "WHERE id = ? AND user_id = ? AND enabled IN (?, ?)",
            (ENABLED_DISABLED, rid, _uid,
             ENABLED_ACTIVE, ENABLED_PAUSED),
        )
        conn.commit()
        affected = cur.rowcount
    finally:
        conn.close()
    if affected > 0 and row is not None:
        _undo_record("rem_delete", {"id": rid, "enabled": row["enabled"]},
                     "напоминание «" + str(row["text"] or "")[:40] + "»")
    return {"ok": affected > 0}

# ────────────────────── /REMINDERS API ────────────────────────────────



@app.get("/api/calendar/{year}/{month}")
async def api_calendar(year: int, month: int, request: Request = None):
    """События за месяц."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    last_day = calendar.monthrange(year, month)[1]
    start_dt = datetime(year, month, 1, 0, 0, 0, tzinfo=MSK)
    end_dt   = datetime(year, month, last_day, 23, 59, 59, tzinfo=MSK)
    start_ts = int(start_dt.timestamp())
    end_ts   = int(end_dt.timestamp())
    days = {}

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, text, next_run_utc_ts, kind, source FROM reminders "
            "WHERE user_id = ? AND enabled IN (?, ?) "
            "AND next_run_utc_ts BETWEEN ? AND ? "
            "ORDER BY next_run_utc_ts ASC",
            (_uid, ENABLED_ACTIVE, ENABLED_PAUSED, start_ts, end_ts),
        ).fetchall()
        for r in rows:
            local = datetime.fromtimestamp(r["next_run_utc_ts"], tz=MSK)
            days.setdefault(str(local.day), []).append({
                "type": "reminder",
                "text": (r["text"] or "")[:80],
                "time": local.strftime("%H:%M"),
                "kind": r["kind"],
                "source": r["source"],
                "id": r["id"],
            })
    finally:
        conn.close()

    bday_path = Path("/root/telegram_bot/Data/birthdays.json")
    if bday_path.exists():
        try:
            for b in _mjson.loads(bday_path.read_text(encoding="utf-8")):
                if b.get("user_id") != _uid:
                    continue
                if b.get("month") == month:
                    suffix = f" ({year - b['birth_year']})" if b.get("birth_year") else ""
                    days.setdefault(str(b["day"]), []).append({
                        "type": "birthday",
                        "text": (b.get("name", "") + suffix).strip(),
                    })
        except Exception:
            pass

    return {"year": year, "month": month, "days": days}

@app.get("/api/places")
async def api_places(request: Request = None):
    """Список мест."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute(
            "SELECT id, name, lat, lon, address FROM places WHERE user_id = ? ORDER BY name",
            (_uid,),
        ).fetchall()
        return [
            {"id": r[0], "name": r[1], "lat": r[2], "lon": r[3], "address": r[4]}
            for r in rows
        ]
    finally:
        conn.close()

# ─────────────────────────────────────────────────────────────────────────────
# Перенос записи между типами (заметка ↔ задача ↔ напоминание).
# Перемещение: создаём в целевом типе, затем удаляем из исходного.
# АТОМАРНОСТЬ: исходную удаляем ТОЛЬКО после успешного создания цели —
# иначе при сбое запись потеряется.
# ─────────────────────────────────────────────────────────────────────────────

class _ConvertBody(_RemBaseModel):
    from_type: str          # "note" | "todo" | "reminder"
    id: int
    to_type: str            # "note" | "todo" | "reminder"
    datetime: _RemOptional[str] = None   # для to_type="reminder": локальная строка времени
    list: _RemOptional[str] = None       # для to_type="todo": имя списка (опц.)
    recurring: _RemOptional[dict] = None  # для to_type="reminder": повторяющееся


def _extract_text(from_type: str, rec_id: int) -> str | None:
    """Достать текст записи из исходного хранилища (без удаления)."""
    if from_type == "note":
        notes = _read_json(_NOTES_PATH)
        if isinstance(notes, list):
            for n in notes:
                if isinstance(n, dict) and n.get("id") == rec_id and _note_owned(n, _cur_uid()):
                    return (n.get("text") or "").strip()
        return None
    if from_type == "todo":
        data = _read_json(_TODOS_PATH)
        owner = str(_cur_uid())
        user_data = data.get(owner) if isinstance(data, dict) else None
        if not isinstance(user_data, dict):
            user_data = data if isinstance(data, dict) else {}
        for items in user_data.values():
            if isinstance(items, list):
                for t in items:
                    if isinstance(t, dict) and t.get("id") == rec_id:
                        return (t.get("text") or "").strip()
        return None
    if from_type == "reminder":
        conn = sqlite3.connect(DB_PATH)
        try:
            row = conn.execute(
                "SELECT text FROM reminders WHERE id = ? AND user_id = ?",
                (rec_id, _cur_uid()),
            ).fetchone()
        finally:
            conn.close()
        return (row[0] or "").strip() if row else None
    return None


def _delete_source(from_type: str, rec_id: int) -> bool:
    """Удалить исходную запись. Возвращает True при успехе."""
    if from_type == "note":
        notes = _read_json(_NOTES_PATH)
        if isinstance(notes, list):
            new = [n for n in notes if not (isinstance(n, dict) and n.get("id") == rec_id
                                            and _note_owned(n, _cur_uid()))]
            if len(new) != len(notes):
                _write_json(_NOTES_PATH, new)
                return True
        return False
    if from_type == "todo":
        data = _read_json(_TODOS_PATH)
        if not isinstance(data, dict):
            return False
        owner = str(_cur_uid())
        user_data = data.get(owner)
        if not isinstance(user_data, dict):
            if owner != str(_ADMIN_USER_ID):
                return False                       # плоский легаси-формат — только владельца
        target = user_data if isinstance(user_data, dict) else data
        removed = False
        for lst, items in target.items():
            if isinstance(items, list):
                new_items = [t for t in items if not (isinstance(t, dict) and t.get("id") == rec_id)]
                if len(new_items) != len(items):
                    target[lst] = new_items
                    removed = True
        if removed:
            _write_json(_TODOS_PATH, data)
        return removed
    if from_type == "reminder":
        conn = sqlite3.connect(DB_PATH)
        try:
            cur = conn.execute(
                "DELETE FROM reminders WHERE id = ? AND user_id = ?",
                (rec_id, _cur_uid()),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
    return False


def _create_target(to_type: str, text: str, when: str | None, list_name: str | None, recurring: dict | None = None):
    """Создать запись в целевом типе. Возвращает (ok, error_or_id)."""
    if to_type == "note":
        notes = _read_json(_NOTES_PATH)
        if not isinstance(notes, list):
            notes = []
        nid = max((n.get("id", 0) for n in notes if isinstance(n, dict)), default=0) + 1
        _nn = {
            "id": nid, "text": text, "tags": [], "pinned": False,
            "created_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
        }
        _nn["user_id"] = _cur_uid()   # всегда: бот показывает только заметки с user_id
        notes.append(_nn)
        _write_json(_NOTES_PATH, notes)
        return True, nid
    if to_type == "todo":
        data = _read_json(_TODOS_PATH)
        if not isinstance(data, dict):
            data = {}
        owner = str(_cur_uid())
        # пишем в секцию пользователя, если структура с user_key; иначе (только у владельца) — в плоскую
        is_legacy_flat = (owner == str(_ADMIN_USER_ID) and owner not in data
                          and any(isinstance(v, list) for v in data.values()))
        container = data if is_legacy_flat else data.setdefault(owner, {})
        if not isinstance(container, dict):
            container = data
        lname = (list_name or "default").strip() or "default"
        container.setdefault(lname, [])
        all_ids = [
            it.get("id", 0)
            for cont in (data.get(owner, {}), data) if isinstance(cont, dict)
            for items in cont.values() if isinstance(items, list)
            for it in items if isinstance(it, dict)
        ]
        tid = max(all_ids, default=0) + 1
        container[lname].append({
            "id": tid, "text": text, "done": False,
            "created_at": datetime.now(MSK).strftime("%Y-%m-%d %H:%M"),
        })
        _write_json(_TODOS_PATH, data)
        return True, tid
    if to_type == "reminder":
        if recurring:
            return _create_recurring_reminder(text, recurring.get("kind"), {k: recurring[k] for k in ("hhmm", "month", "day", "weekday", "weekdays") if k in recurring})
        if not when:
            return False, "datetime required for reminder"
        try:
            next_ts = _rem_local_to_utc_ts(when)
        except Exception as e:
            return False, f"bad datetime: {e}"
        if next_ts <= int(time.time()):
            return False, "datetime is in the past"
        conn = sqlite3.connect(DB_PATH)
        try:
            cur = conn.execute(
                "INSERT INTO reminders ("
                "chat_id, user_id, thread_id, text, kind, "
                "interval_seconds, weekday_time_hhmm, next_run_utc_ts, "
                "enabled, created_at_utc_ts, source"
                ") VALUES (?, ?, ?, ?, 'once', NULL, NULL, ?, ?, ?, 'tg')",
                (*_user_chat_thread(_cur_uid())[:1], _cur_uid(), _user_chat_thread(_cur_uid())[1],
                 text, next_ts, ENABLED_ACTIVE, int(time.time())),
            )
            rid = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return True, rid
    return False, "unknown to_type"


import rrule_helpers as _rr

_REC_KINDS = {"yearly", "monthly", "weekly", "multi_weekly", "weekdays"}


def _create_recurring_reminder(text: str, kind: str, params: dict):
    if kind not in _REC_KINDS:
        return False, f"bad kind: {kind}"
    if not (text or "").strip():
        return False, "empty text"
    try:
        k, spec, next_ts = _rr.build_recurring(kind, params)
    except (KeyError, ValueError) as e:
        return False, f"bad params: {e}"
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "INSERT INTO reminders ("
            "chat_id, user_id, thread_id, text, kind, "
            "interval_seconds, weekday_time_hhmm, next_run_utc_ts, "
            "enabled, created_at_utc_ts, source"
            ") VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, 'tg')",
            (_user_chat_thread(_cur_uid())[0], _cur_uid(), _user_chat_thread(_cur_uid())[1],
             text.strip(), k, spec, next_ts, ENABLED_ACTIVE, int(time.time())),
        )
        rid = cur.lastrowid
        conn.commit()
    finally:
        conn.close()
    return True, rid


@app.post("/api/reminders/recurring")
async def api_reminder_recurring(body: dict):
    kind = body.get("kind")
    params = {"hhmm": body.get("hhmm", "09:00")}
    for key in ("month", "day", "weekday", "weekdays"):
        if key in body:
            params[key] = body[key]
    ok, res = _create_recurring_reminder(body.get("text", ""), kind, params)
    if not ok:
        return {"ok": False, "error": res}
    _wake_bot()
    return {"ok": True, "id": res}


@app.post("/api/convert")
async def api_convert(body: _ConvertBody):
    _types = {"note", "todo", "reminder"}
    if body.from_type not in _types or body.to_type not in _types:
        return {"ok": False, "error": "bad type"}
    if body.from_type == body.to_type:
        return {"ok": False, "error": "same type"}

    text = _extract_text(body.from_type, body.id)
    if not text:
        return {"ok": False, "error": "source not found or empty"}

    # 1) создаём цель
    ok, res = _create_target(body.to_type, text, body.datetime, body.list, body.recurring)
    if not ok:
        return {"ok": False, "error": res}

    # 2) только теперь удаляем исходную (атомарность: при сбое выше запись цела)
    if not _delete_source(body.from_type, body.id):
        # цель создана, но исходную удалить не вышло — сообщаем, чтобы не было дубля втихую
        return {"ok": True, "id": res, "warning": "source not deleted (manual cleanup)"}

    _wake_bot()
    return {"ok": True, "id": res}


# ───────────────────────── Дни рождения (CRUD) ─────────────────────────
# Работает ТОЛЬКО с birthdays.json — авто-рассылка (бот, check_birthdays_daily)
# читает тот же файл и подхватит изменения. Shared с VK: читаем весь файл,
# меняем только записи владельца, чужие не трогаем.
_BDAY_PATH = "/root/telegram_bot/Data/birthdays.json"
_MONTHS_RU_GEN = {
    1: "января", 2: "февраля",
    3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля",
    8: "августа", 9: "сентября",
    10: "октября", 11: "ноября",
    12: "декабря",
}
_DAYS_IN_MONTH = {1:31,2:29,3:31,4:30,5:31,6:30,7:31,8:31,9:30,10:31,11:30,12:31}


def _read_birthdays():
    try:
        data = _mjson.loads(Path(_BDAY_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_birthdays(data):
    Path(_BDAY_PATH).write_text(
        _mjson.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _owner_bday_context(data, uid=None):
    _u = uid if uid is not None else _ADMIN_USER_ID
    for b in data:
        if isinstance(b, dict) and b.get("user_id") == _u:
            cid = b.get("chat_id")
            if cid is not None:
                return cid, b.get("thread_id")
    return _user_chat_or_owner(_u), None


def _bday_reminder_text(name, day, month, birth_year=None):
    return "\U0001f382 День рождения: " + f"{name} — {day} " + _MONTHS_RU_GEN.get(month, "")


def _owner_bday_indices(data, uid=None):
    _u = uid if uid is not None else _ADMIN_USER_ID
    return [i for i, b in enumerate(data)
            if isinstance(b, dict) and b.get("user_id") == _u]


def _validate_bday(name, day, month, birth_year):
    name = (name or "").strip()
    if not name:
        return None, "empty name"
    try:
        day = int(day); month = int(month)
    except (TypeError, ValueError):
        return None, "day/month must be int"
    if not (1 <= month <= 12):
        return None, "month out of range"
    if not (1 <= day <= _DAYS_IN_MONTH.get(month, 31)):
        return None, "day out of range for month"
    by = None
    if birth_year not in (None, "", 0):
        try:
            by = int(birth_year)
        except (TypeError, ValueError):
            return None, "birth_year must be int"
        if not (1900 <= by <= 2100):
            return None, "birth_year out of range"
    return {"name": name, "day": day, "month": month, "birth_year": by}, None


_RATES_CACHE = {"ts": 0, "data": None}


def _fetch_rates():
    """Курсы валют к рублю. Запрос ПРЯМОЙ: импортировать info_addon из
    бота нельзя — он тянет PTB из venv бота, которого у дашборда нет.
    Кэш 1 час: курс меняется редко."""
    import time as _t
    if _RATES_CACHE["data"] and (_t.time() - _RATES_CACHE["ts"]) < 3600:
        return _RATES_CACHE["data"]
    try:
        import httpx
        url = "https://api.exchangerate-api.com/v4/latest/RUB"
        try:
            with httpx.Client(timeout=20) as c:
                r = c.get(url, headers={"User-Agent": "curl/7.68.0"})
                js = r.json()
        except Exception:
            # Прямой доступ режется всё чаще — пробуем через прокси.
            with httpx.Client(proxy=_groq_proxy_url(), timeout=25) as c:
                r = c.get(url, headers={"User-Agent": "curl/7.68.0"})
                js = r.json()
        raw = js.get("rates") or {}
        out = {}
        for code in ("USD", "EUR", "CNY"):
            v = raw.get(code)
            if v:
                out[code] = round(1.0 / float(v), 2)
        if not out:
            return _RATES_CACHE["data"]
        _RATES_CACHE["data"] = out
        _RATES_CACHE["ts"] = int(_t.time())
        return out
    except Exception as e:
        log.warning("rates fetch failed: %r", e)
        return _RATES_CACHE["data"]


# ── FXCONV v1: конвертер валют на «Сегодня» — курсы ЦБ РФ (запасные источники) ──
_FX_CACHE = {"ts": 0, "data": None}
_FX_TTL = 3600
# порядок в выпадающем списке; показываются только те, что есть у источника
_FX_CODES = ("RUB", "USD", "EUR", "CNY", "KZT", "BYN", "TRY", "AED", "GBP", "JPY", "CHF", "GEL",
             "AMD", "UZS", "KGS", "AZN", "THB", "VND", "INR", "KRW", "HKD", "SGD", "CAD", "AUD",
             "PLN", "CZK", "SEK", "NOK", "MDL", "TJS", "EGP", "IDR")
_FX_NAMES = {"RUB": "Российский рубль", "USD": "Доллар США", "EUR": "Евро", "CNY": "Китайский юань",
             "KZT": "Казахстанский тенге", "BYN": "Белорусский рубль", "TRY": "Турецкая лира",
             "AED": "Дирхам ОАЭ", "GBP": "Фунт стерлингов", "JPY": "Японская иена", "CHF": "Швейцарский франк",
             "GEL": "Грузинский лари", "AMD": "Армянский драм", "UZS": "Узбекский сум", "KGS": "Киргизский сом",
             "AZN": "Азербайджанский манат", "THB": "Тайский бат", "VND": "Вьетнамский донг",
             "INR": "Индийская рупия", "KRW": "Южнокорейская вона", "HKD": "Гонконгский доллар",
             "SGD": "Сингапурский доллар", "CAD": "Канадский доллар", "AUD": "Австралийский доллар",
             "PLN": "Польский злотый", "CZK": "Чешская крона", "SEK": "Шведская крона", "NOK": "Норвежская крона",
             "MDL": "Молдавский лей", "TJS": "Таджикский сомони", "EGP": "Египетский фунт",
             "IDR": "Индонезийская рупия"}


def _fx_get(url, proxy=False, timeout=8):
    import httpx
    kw = {"timeout": timeout, "headers": {"User-Agent": "Mozilla/5.0 npostnov-dashboard"}}
    if proxy:
        kw["proxy"] = _groq_proxy_url()
    with httpx.Client(**kw) as c:
        r = c.get(url)
        r.raise_for_status()
        return r


def _fx_parse_cbr_xml(raw: bytes):
    """XML_daily.asp ЦБ: <ValCurs Date="05.10.2026"><Valute><CharCode/><Nominal/><Value>81,2</Value>…"""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(raw)
    rates, names = {}, {}
    for v in root.findall("Valute"):
        code = (v.findtext("CharCode") or "").strip()
        try:
            nom = float((v.findtext("Nominal") or "1").replace(",", "."))
            val = float((v.findtext("Value") or "").replace(",", ".").replace(" ", ""))
        except ValueError:
            continue
        if code and nom > 0 and val > 0:
            rates[code] = val / nom
            names[code] = (v.findtext("Name") or "").strip()
    return rates, names, root.get("Date") or ""


def _fx_parse_cbr_json(js: dict):
    rates, names = {}, {}
    for code, v in (js.get("Valute") or {}).items():
        try:
            nom, val = float(v.get("Nominal") or 1), float(v.get("Value"))
        except (TypeError, ValueError):
            continue
        if nom > 0 and val > 0:
            rates[code] = val / nom
            names[code] = v.get("Name") or ""
    d = str(js.get("Date") or "")[:10]
    try:
        d = datetime.strptime(d, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        pass
    return rates, names, d


def _fx_parse_erapi(js: dict):
    rates = {}
    for code, v in (js.get("rates") or {}).items():
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if v > 0:
            rates[code] = 1.0 / v          # API даёт «сколько единиц за 1 ₽»
    d = str(js.get("date") or "")
    try:
        d = datetime.strptime(d, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        pass
    return rates, {}, d


def _fx_fetch(force: bool = False):
    """Курсы «сколько ₽ за 1 единицу». ЦБ РФ → зеркало ЦБ → exchangerate-api. Кэш 1 час;
    если все источники молчат — отдаём последний удачный (с пометкой stale)."""
    import time as _t
    c = _FX_CACHE
    if not force and c["data"] and _t.time() - c["ts"] < _FX_TTL:
        return c["data"]
    sources = (
        ("ЦБ РФ", lambda: _fx_parse_cbr_xml(_fx_get("https://www.cbr.ru/scripts/XML_daily.asp").content)),
        ("ЦБ РФ", lambda: _fx_parse_cbr_json(_fx_get("https://www.cbr-xml-daily.ru/daily_json.js").json())),
        ("exchangerate-api", lambda: _fx_parse_erapi(_fx_get("https://api.exchangerate-api.com/v4/latest/RUB").json())),
        ("exchangerate-api", lambda: _fx_parse_erapi(_fx_get("https://api.exchangerate-api.com/v4/latest/RUB", proxy=True, timeout=15).json())),
    )
    errs = []
    for name, fn in sources:
        try:
            rates, names, date = fn()
        except Exception as e:
            errs.append(f"{name}: {type(e).__name__}")
            continue
        if not rates.get("USD"):
            errs.append(f"{name}: нет USD")
            continue
        rates["RUB"] = 1.0
        codes = [k for k in _FX_CODES if k in rates]
        data = {"ok": True, "source": name, "date": date, "fetched": int(_t.time()),
                "rates": {k: round(rates[k], 6) for k in codes},
                "names": {k: (names.get(k) or _FX_NAMES.get(k, k)) for k in codes}}
        c["data"], c["ts"] = data, _t.time()
        return data
    log.warning("fx: все источники недоступны: %s", "; ".join(errs))
    if c["data"]:
        return dict(c["data"], stale=True)
    return {"ok": False, "error": "Курсы сейчас недоступны"}


@app.get("/api/fx")
async def api_fx(refresh: int = 0):
    return await asyncio.to_thread(_fx_fetch, bool(refresh))


# ── COUNTDOWN v1: «⏳ Обратный отсчёт» на «Сегодня» — у каждого пользователя свой список ──
_CD_PATH = "/root/telegram_bot/Data/countdowns.json"
_CD_MAX = 50


def _cd_all() -> dict:
    d = _read_json(_CD_PATH)
    return d if isinstance(d, dict) else {}


def _cd_mine(uid=None) -> list:
    v = _cd_all().get(str(uid or _cur_uid()))
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _cd_save(items: list, uid=None) -> None:
    d = _cd_all()
    d[str(uid or _cur_uid())] = items
    _write_json(_CD_PATH, d)


def _cd_clean(body: dict):
    """→ (item без id, None) | (None, ошибка)."""
    import re as _cr
    b = body or {}
    title = " ".join(str(b.get("title") or "").split())[:80]
    if not title:
        return None, "Нужно название"
    date = str(b.get("date") or "").strip()
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return None, "Нужна дата"
    tm = str(b.get("time") or "").strip()
    if tm and not _cr.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", tm):
        return None, "Время в формате ЧЧ:ММ"
    emoji = str(b.get("emoji") or "").strip()[:8]
    return {"title": title, "date": date, "time": tm, "yearly": bool(b.get("yearly")), "emoji": emoji}, None


@app.get("/api/countdowns")
async def api_cd_list():
    return {"ok": True, "items": _cd_mine()}


@app.post("/api/countdowns")
async def api_cd_save(body: dict):
    item, err = _cd_clean(body)
    if err:
        return {"ok": False, "error": err}
    items = _cd_mine()
    cid = body.get("id")
    if cid:
        cur = next((x for x in items if x.get("id") == cid), None)
        if cur is None:
            return {"ok": False, "error": "не найдено"}
        cur.update(item)
    else:
        if len(items) >= _CD_MAX:
            return {"ok": False, "error": f"Не больше {_CD_MAX} событий"}
        item["id"] = max((int(x.get("id") or 0) for x in items), default=0) + 1
        items.append(item)
    _cd_save(items)
    return {"ok": True, "items": items}


@app.delete("/api/countdowns/{cid}")
async def api_cd_del(cid: int):
    items = _cd_mine()
    left = [x for x in items if x.get("id") != cid]
    if len(left) == len(items):
        return {"ok": False, "error": "не найдено"}
    _cd_save(left)
    return {"ok": True, "items": left}


_WEATHER_CACHE = {"ts": 0, "data": None}


_WEATHER_RU_MAP = {
    "sunny": "Ясно", "clear": "Ясно",
    "partly cloudy": "Переменная облачность",
    "cloudy": "Облачно", "overcast": "Пасмурно",
    "mist": "Дымка", "fog": "Туман", "freezing fog": "Ледяной туман",
    "patchy rain possible": "Возможен дождь",
    "patchy rain nearby": "Местами дождь",
    "light rain": "Небольшой дождь",
    "moderate rain": "Умеренный дождь",
    "heavy rain": "Сильный дождь",
    "light drizzle": "Изморось", "patchy light drizzle": "Изморось",
    "light rain shower": "Небольшой ливень",
    "moderate or heavy rain shower": "Ливень",
    "patchy snow possible": "Возможен снег",
    "light snow": "Небольшой снег", "moderate snow": "Снег",
    "heavy snow": "Сильный снег", "blizzard": "Метель",
    "thundery outbreaks possible": "Возможна гроза",
}

_WEATHER_FALLBACK_MAP = [
    ("thunder", "Гроза"), ("snow", "Снег"), ("sleet", "Мокрый снег"),
    ("drizzle", "Морось"), ("rain", "Дождь"), ("shower", "Ливень"),
    ("fog", "Туман"), ("mist", "Дымка"), ("overcast", "Пасмурно"),
    ("cloud", "Облачно"), ("clear", "Ясно"), ("sun", "Ясно"),
]


def _weather_desc_ru(desc: str) -> str:
    """Перевод описания погоды wttr.in на русский."""
    d = (desc or "").lower().strip()
    if d in _WEATHER_RU_MAP:
        return _WEATHER_RU_MAP[d]
    for _kw, _ru in _WEATHER_FALLBACK_MAP:
        if _kw in d:
            return _ru
    return desc


# WMO weather codes (Open-Meteo) -> русское описание.
_WMO_RU = {
    0: "Ясно", 1: "Преимущественно ясно", 2: "Переменная облачность",
    3: "Пасмурно", 45: "Туман", 48: "Изморозь",
    51: "Слабая морось", 53: "Морось", 55: "Сильная морось",
    56: "Ледяная морось", 57: "Ледяная морось",
    61: "Небольшой дождь", 63: "Дождь", 65: "Сильный дождь",
    66: "Ледяной дождь", 67: "Ледяной дождь",
    71: "Небольшой снег", 73: "Снег", 75: "Сильный снег", 77: "Снежная крупа",
    80: "Небольшой ливень", 81: "Ливень", 82: "Сильный ливень",
    85: "Снегопад", 86: "Сильный снегопад",
    95: "Гроза", 96: "Гроза с градом", 99: "Гроза с градом",
}


def _fetch_weather(city: str = None) -> dict | None:
    """Погода с Open-Meteo по координатам (через SOCKS5: RU IP блокируются).
    wttr.in заброшен — врал (-1/снег летом). Кэш 30 мин."""
    import time as _t
    if _WEATHER_CACHE["data"] and (_t.time() - _WEATHER_CACHE["ts"]) < 1800:
        return _WEATHER_CACHE["data"]
    try:
        # Координаты: сохранённое место «Дом», иначе Москва.
        _coords = None
        try:
            _coords = _geo_bias()
        except Exception:
            _coords = None
        if _coords and isinstance(_coords, (list, tuple)) and len(_coords) == 2:
            lat, lon = _coords[0], _coords[1]
        else:
            lat, lon = 55.7558, 37.6173  # Москва

        import sys as _sys
        if "/root/telegram_bot" not in _sys.path:
            _sys.path.insert(0, "/root/telegram_bot")
        try:
            from proxy_config import PROXY_URL
        except Exception:
            PROXY_URL = None
        import subprocess as _sp, json as _json
        from os import environ as _os_env

        url = (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,apparent_temperature,weather_code"
            "&daily=temperature_2m_min,temperature_2m_max,weather_code"
            "&forecast_days=7&timezone=Europe/Moscow"
        )
        _cmd = ["curl", "-sS", "--max-time", "25", url]
        if PROXY_URL:
            _cmd[1:1] = ["--proxy", PROXY_URL]
        _env = dict(_os_env)
        _env["LD_PRELOAD"] = ""
        _r = _sp.run(_cmd, capture_output=True, text=True, timeout=35, env=_env)
        if _r.returncode != 0 or not _r.stdout:
            return _WEATHER_CACHE.get("data")
        j = _json.loads(_r.stdout)
        cur = j["current"]
        daily = j["daily"]

        _code = int(cur.get("weather_code", 0))
        _desc = _WMO_RU.get(_code, "—")

        def _r1(x):
            try:
                return str(int(round(float(x))))
            except Exception:
                return str(x)

        out = {
            "temp": _r1(cur["temperature_2m"]),
            "feels": _r1(cur["apparent_temperature"]),
            "desc": _desc,
            "today": {
                "min": _r1(daily["temperature_2m_min"][0]),
                "max": _r1(daily["temperature_2m_max"][0]),
            },
            "tomorrow": {
                "min": _r1(daily["temperature_2m_min"][1]),
                "max": _r1(daily["temperature_2m_max"][1]),
            } if len(daily["temperature_2m_min"]) > 1 else None,
        }
        # Прогноз на 7 дней (для расширенного виджета).
        try:
            import datetime as _dt
            _wdow = ["вс", "пн", "вт", "ср", "чт", "пт", "сб"]
            _fc = []
            _dtimes = daily.get("time", [])
            _dcodes = daily.get("weather_code", [])
            for _i in range(len(_dtimes)):
                try:
                    _d = _dt.date.fromisoformat(_dtimes[_i])
                    _dow = _wdow[(_d.weekday() + 1) % 7]
                except Exception:
                    _dow = ""
                _fc.append({
                    "date": _dtimes[_i],
                    "dow": _dow,
                    "min": _r1(daily["temperature_2m_min"][_i]),
                    "max": _r1(daily["temperature_2m_max"][_i]),
                    "code": int(_dcodes[_i]) if _i < len(_dcodes) else 0,
                })
            out["forecast"] = _fc
        except Exception:
            out["forecast"] = []
        _WEATHER_CACHE["ts"] = _t.time()
        _WEATHER_CACHE["data"] = out
        return out
    except Exception:
        return _WEATHER_CACHE.get("data")

_TIME_PATH = os.path.join(os.path.dirname(str(_NOTES_PATH)), "time_entries.json")


def _per_uid_path(base: str) -> str:
    """Владелец — прежний файл (данные на месте), остальные — свой файл рядом."""
    u = _cur_uid()
    return base if u == _ADMIN_USER_ID else base[:-5] + f"_{u}.json"


def _time_load() -> dict:
    d = _read_json(_per_uid_path(_TIME_PATH))
    if not isinstance(d, dict):
        d = {}
    d.setdefault("active", None)
    if not isinstance(d.get("items"), list):
        d["items"] = []
    return d


def _time_save(d: dict) -> None:
    _write_json(_per_uid_path(_TIME_PATH), d)


@app.get("/api/time")
async def api_time_list():
    import time as _t
    d = _time_load()
    now = int(_t.time())
    day0 = int(datetime.now(MSK).replace(hour=0, minute=0, second=0,
                                         microsecond=0).timestamp())
    today = [i for i in d["items"] if int(i.get("end") or 0) >= day0]
    total = sum(int(i.get("sec") or 0) for i in today)
    act = d.get("active")
    if act:
        total += max(0, now - int(act.get("start") or now))
    return {"active": act, "now": now, "today_total": total,
            "items": sorted(d["items"], key=lambda i: -int(i.get("end") or 0))[:30]}


@app.post("/api/time/start")
async def api_time_start(body: dict):
    import time as _t
    d = _time_load()
    if d.get("active"):
        return {"ok": False, "error": "already running"}
    # Пустое имя допустимо: фронт покажет «Секундомер N» по позиции
    # в списке, поэтому текст не фиксируем в файле.
    label = (body.get("label") or "").strip()
    d["active"] = {"label": label, "start": int(_t.time())}
    _time_save(d)
    return {"ok": True, "active": d["active"]}


@app.post("/api/time/stop")
async def api_time_stop():
    import time as _t
    d = _time_load()
    act = d.get("active")
    if not act:
        return {"ok": False, "error": "not running"}
    now = int(_t.time())
    start = int(act.get("start") or now)
    ids = [int(i.get("id") or 0) for i in d["items"]]
    d["items"].append({
        "id": (max(ids) if ids else 0) + 1,
        "label": act.get("label") or "",
        "start": start, "end": now, "sec": max(0, now - start),
    })
    d["active"] = None
    _time_save(d)
    return {"ok": True}


@app.delete("/api/time/{eid}")
async def api_time_delete(eid: int):
    d = _time_load()
    before = len(d["items"])
    d["items"] = [i for i in d["items"] if int(i.get("id") or 0) != eid]
    _time_save(d)
    return {"ok": len(d["items"]) < before}


_ORS_KEY_PATH = "/root/telegram_bot/Data/ors_key.txt"


def _ors_key() -> str:
    try:
        with open(_ORS_KEY_PATH, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def _normalize_address(s: str) -> str:
    """Чистит адрес для геокодера: убирает «г./ул./д./пр-т» и пр. сокращения.
    В OSM улицы записаны без них, и «ул. X д. 9» уводит Photon на чужой дом.
    Логика скопирована из route_addon._normalize_address (бот и дашборд —
    разные процессы, общий импорт невозможен)."""
    import re as _re
    if not s:
        return ""
    s = _re.sub(r"\bг\.\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bул\.\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bпр-?т\.?\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bпр-?кт\.?\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bпер\.\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bш\.\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bнаб\.\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bпл\.\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bб-р\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bбул\.\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bмкр\.?\s*", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bд\.\s*(\d)", r"\1", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bдом\s+(\d)", r"\1", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bкорп\.?\s*", "к", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bкорпус\s*", "к", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bстр\.?\s*", "с", s, flags=_re.IGNORECASE)
    s = _re.sub(r"\bкв\.?\s*\d+", "", s, flags=_re.IGNORECASE)
    s = _re.sub(r"[,;]+", " ", s)
    s = _re.sub(r"\s+", " ", s).strip()
    return s


def _geo_bias():
    """Центр поиска — сохранённое место «Дом», иначе первое из map_places.
    Не хардкодим координаты: место и так лежит в Data/map_places.json."""
    try:
        places = _places_load()
        if not places:
            return None
        home = None
        for p in places:
            if str(p.get("name", "")).strip().lower() in ("дом", "home"):
                home = p
                break
        home = home or places[0]
        lat, lon = home.get("lat"), home.get("lon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            return lat, lon
    except Exception:
        pass
    return None


def _map_geocode(q: str):
    """Photon (как в боте) — без ключа, терпим к опечаткам."""
    import httpx
    try:
        # Photon отдаёт 403 через datacenter-прокси — ходим напрямую.
        with httpx.Client(timeout=15, headers={
                "User-Agent": "NPostnovBot/1.0 (npostnov@ya.ru)"}) as c:
            # lat/lon — приоритет ближним результатам. Без них Photon на
            # «Ленина 1» отдаёт Сочи и Йошкар-Олу вместо Подмосковья.
            _bias = _geo_bias()
            _params = {"q": _normalize_address(q) or q, "limit": 8}
            if _bias:
                _params["lat"], _params["lon"] = _bias
            r = c.get("https://photon.komoot.io/api", params=_params)
            js = r.json()
    except Exception as e:
        import logging as _lg
        _lg.getLogger("dashboard").warning("geocode fail: %r", e)
        return []
    out = []
    for f in (js.get("features") or []):
        c0 = (f.get("geometry") or {}).get("coordinates") or []
        p = f.get("properties") or {}
        if len(c0) < 2:
            continue
        street = p.get("street") or ""
        if p.get("housenumber"):
            street = (street + " " + p["housenumber"]).strip()
        # У сёл и СНТ city бывает пустым — берём ближайшее осмысленное.
        locality = (p.get("city") or p.get("town") or p.get("village")
                    or p.get("county") or p.get("district") or "")
        parts = [p.get("name"), street, locality,
                 p.get("state"), p.get("country")]
        lbl = ", ".join([x for x in parts if x])
        out.append({"lat": c0[1], "lon": c0[0], "label": lbl})
    # Photon отдаёт улицу кусками — схлопываем одинаковые подписи.
    seen, uniq = set(), []
    for i in out:
        if i["label"] in seen:
            continue
        seen.add(i["label"])
        uniq.append(i)
    return uniq


_PLACES_PATH = os.path.join(os.path.dirname(str(_NOTES_PATH)), "map_places.json")


def _places_load() -> list:
    d = _read_json(_per_uid_path(_PLACES_PATH))
    return d if isinstance(d, list) else []


@app.get("/api/map/places")
async def api_places_list():
    return {"items": _places_load()}


@app.post("/api/map/places")
async def api_places_add(body: dict):
    name = (body.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "empty name"}
    try:
        lat, lon = float(body["lat"]), float(body["lon"])
    except Exception:
        return {"ok": False, "error": "bad coords"}
    items = _places_load()
    items = [i for i in items if str(i.get("name", "")).lower() != name.lower()]
    items.append({"name": name, "lat": lat, "lon": lon,
                  "label": (body.get("label") or "").strip()})
    _write_json(_per_uid_path(_PLACES_PATH), items)
    return {"ok": True}


@app.delete("/api/map/places/{name}")
async def api_places_del(name: str):
    items = _places_load()
    left = [i for i in items if str(i.get("name", "")).lower() != name.lower()]
    _write_json(_per_uid_path(_PLACES_PATH), left)
    return {"ok": len(left) < len(items)}


@app.get("/api/map/search")
async def api_map_search(q: str = ""):
    q = (q or "").strip()
    if not q:
        return {"items": []}
    ql = q.lower()
    saved = [dict(i, label="\u2b50 " + i["name"] + (" \u00b7 " + i["label"] if i.get("label") else ""))
             for i in _places_load() if ql in str(i.get("name", "")).lower()]
    return {"items": saved + await asyncio.to_thread(_map_geocode, q)}


@app.post("/api/map/route")
async def api_map_route(body: dict):
    """Маршрут через OpenRouteService: геометрия + время и расстояние."""
    import httpx
    key = _ors_key()
    if not key:
        return {"ok": False, "error": "no ORS key"}
    pts = body.get("points") or []
    if len(pts) < 2:
        return {"ok": False, "error": "need 2 points"}
    prof = (body.get("profile") or "driving-car").strip()
    if prof not in ("driving-car", "foot-walking", "cycling-regular"):
        prof = "driving-car"
    coords = [[float(p["lon"]), float(p["lat"])] for p in pts]
    _body = {"coordinates": coords, "instructions": True, "language": "ru", "units": "m"}
    if len(coords) == 2:
        _body["alternative_routes"] = {"target_count": 3, "weight_factor": 1.6, "share_factor": 0.6}

    def _call():
        with httpx.Client(proxy=_groq_proxy_url(), timeout=30) as c:
            r = c.post(
                "https://api.openrouteservice.org/v2/directions/%s/geojson" % prof,
                headers={"Authorization": key,
                         "Content-Type": "application/json"},
                json=_body)
            return r.status_code, r.json()

    try:
        code, js = await asyncio.to_thread(_call)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    if code != 200:
        return {"ok": False, "error": str(js)[:200]}
    feats = js.get("features") or []
    if not feats:
        return {"ok": False, "error": "no route"}
    routes = []
    for f0 in feats:
        props = f0.get("properties") or {}
        summ = props.get("summary") or {}
        line = [[c[1], c[0]] for c in ((f0.get("geometry") or {}).get("coordinates") or [])]
        steps = []
        for seg in (props.get("segments") or []):
            for st in (seg.get("steps") or []):
                wp = st.get("way_points") or [0, 0]
                steps.append({
                    "text": st.get("instruction") or "",
                    "name": st.get("name") or "",
                    "distance": st.get("distance"),
                    "duration": st.get("duration"),
                    "type": st.get("type"),
                    "from": wp[0] if len(wp) > 0 else 0,
                    "to": wp[1] if len(wp) > 1 else 0,
                })
        routes.append({"line": line, "steps": steps,
                       "distance": summ.get("distance"),
                       "duration": summ.get("duration")})
    if not routes:
        return {"ok": False, "error": "no route"}
    r0 = routes[0]
    return {"ok": True, "routes": routes,
            "line": r0["line"], "steps": r0["steps"],
            "distance": r0["distance"], "duration": r0["duration"]}


@app.get("/api/today")
async def api_today(request: Request = None):
    """Сводка на сегодня."""
    _uid = getattr(request.state, "uid", ADMIN_USER_ID_FOR_REMINDERS) if request is not None else ADMIN_USER_ID_FOR_REMINDERS
    now = datetime.now(MSK)
    today = now.date()
    day_start = datetime(today.year, today.month, today.day, tzinfo=MSK)
    day_end = day_start + timedelta(days=1)
    ts_start = int(day_start.timestamp())
    ts_end = int(day_end.timestamp())

    res = {"date": today.strftime("%Y-%m-%d"), "reminders": [], "todos": [], "birthdays": []}
    try:
        res["weather"] = _fetch_weather()
    except Exception:
        res["weather"] = None
    try:
        res["rates"] = _fetch_rates()
    except Exception:
        res["rates"] = None

    # 1) Напоминания: срабатывают сегодня (активные)
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM reminders WHERE user_id = ? AND enabled = ? "
            "AND next_run_utc_ts >= ? AND next_run_utc_ts < ? "
            "ORDER BY next_run_utc_ts ASC",
            (_uid, ENABLED_ACTIVE, ts_start, ts_end),
        ).fetchall()
        conn.close()
        for r in rows:
            d = _rem_row_to_dict(r)
            res["reminders"].append({
                "id": d.get("id"),
                "text": d.get("text", ""),
                "datetime_local": d.get("datetime_local"),
                "kind": d.get("kind"),
            })
    except Exception:
        pass

    # 2) Задачи: невыполненные (owner-keyed структура)
    try:
        todos = _read_json(_TODOS_PATH)
        if isinstance(todos, dict):
            owner = todos.get(str(_uid))
            lists = owner if isinstance(owner, dict) else {}
            for lname, items in lists.items():
                if not isinstance(items, list):
                    continue
                for it in items:
                    if not isinstance(it, dict) or it.get("done"):
                        continue
                    res["todos"].append({
                        "id": it.get("id"),
                        "text": it.get("text", ""),
                        "list": lname,
                        "priority": it.get("priority", "normal"),
                        "deadline_at": it.get("deadline_at"),
                    })
    except Exception:
        pass

    # 3) Дни рождения сегодня
    try:
        data = _read_birthdays()
        for fi in _owner_bday_indices(data, _uid):
            b = data[fi]
            if b.get("day") == today.day and b.get("month") == today.month:
                age = None
                by = b.get("birth_year")
                if by:
                    age = today.year - int(by)
                res["birthdays"].append({
                    "name": b.get("name", ""),
                    "age": age,
                })
    except Exception:
        pass

    return res


@app.get("/api/birthdays")
async def api_birthdays_list(request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_birthdays()
    out = []
    for oi, fi in enumerate(_owner_bday_indices(data, _uid)):
        b = data[fi]
        out.append({"idx": oi, "name": b.get("name", ""), "day": b.get("day"),
                    "month": b.get("month"), "birth_year": b.get("birth_year"),
                    "gifts": _bday_gifts_clean(b.get("gifts"))})
    out.sort(key=lambda x: (x["month"] or 0, x["day"] or 0))
    return out


@app.post("/api/birthdays")
async def api_birthday_create(body: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    entry, err = _validate_bday(body.get("name"), body.get("day"),
                                body.get("month"), body.get("birth_year"))
    if err:
        return {"ok": False, "error": err}
    data = _read_birthdays()
    chat_id, thread_id = _owner_bday_context(data, _uid)
    entry.update({
        "reminder_text": _bday_reminder_text(entry["name"], entry["day"],
                                             entry["month"], entry["birth_year"]),
        "chat_id": chat_id, "thread_id": thread_id, "user_id": _uid,
    })
    gifts = _bday_gifts_clean(body.get("gifts"))
    if gifts:
        entry["gifts"] = gifts
    data.append(entry)
    _write_birthdays(data)
    return {"ok": True}


@app.put("/api/birthdays/{idx}")
async def api_birthday_update(idx: int, payload: dict, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_birthdays()
    owner = _owner_bday_indices(data, _uid)
    if not (0 <= idx < len(owner)):
        return {"ok": False, "error": "not found"}
    cur = data[owner[idx]]
    entry, err = _validate_bday(payload.get("name", cur.get("name")),
                                payload.get("day", cur.get("day")),
                                payload.get("month", cur.get("month")),
                                payload.get("birth_year", cur.get("birth_year")))
    if err:
        return {"ok": False, "error": err}
    cur["name"] = entry["name"]; cur["day"] = entry["day"]
    cur["month"] = entry["month"]; cur["birth_year"] = entry["birth_year"]
    cur["reminder_text"] = _bday_reminder_text(entry["name"], entry["day"],
                                               entry["month"], entry["birth_year"])
    cur["user_id"] = _uid
    if "gifts" in payload:                          # BDAYGIFT v1
        g = _bday_gifts_clean(payload.get("gifts"))
        if g:
            cur["gifts"] = g
        else:
            cur.pop("gifts", None)
    _write_birthdays(data)
    return {"ok": True}


@app.delete("/api/birthdays/{idx}")
async def api_birthday_delete(idx: int, request: Request = None):
    _uid = getattr(request.state, "uid", _ADMIN_USER_ID) if request is not None else _ADMIN_USER_ID
    data = _read_birthdays()
    owner = _owner_bday_indices(data, _uid)
    if not (0 <= idx < len(owner)):
        return {"ok": False, "error": "not found"}
    del data[owner[idx]]
    _write_birthdays(data)
    return {"ok": True}


# ─────────────────────────────────────────────────────────────
# Хранилище паролей: сервер отдаёт ТОЛЬКО шифротекст.
# Мастер-пароль сюда не приходит, расшифровка целиком в браузере
# (WebCrypto, PBKDF2 + AES-GCM). Ключа на сервере нет.
# ─────────────────────────────────────────────────────────────
VAULT_DB = "/root/telegram_bot/Data/vault.db"
VAULT_PBKDF2_ITERS = 600000


def _vault_conn():
    import sqlite3 as _sq
    return _sq.connect(VAULT_DB)


@app.get("/api/vault/meta")
async def api_vault_meta(request: Request):
    _require_admin(request)
    import base64 as _b64
    if not os.path.exists(VAULT_DB):
        return {"ok": False, "error": "no_vault"}
    c = _vault_conn()
    try:
        row = c.execute(
            "SELECT salt, check_blob, hint, dek_master, salt_recovery, "
            "dek_recovery, fmt FROM meta WHERE user_id=?",
            (_ADMIN_USER_ID,)).fetchone()
    finally:
        c.close()
    if not row:
        return {"ok": False, "error": "no_vault"}
    salt, check, hint, dek_m, salt_r, dek_r, fmt = row
    _b = lambda v: _b64.b64encode(v).decode() if v else ""
    return {
        "ok": True,
        "salt": _b64.b64encode(salt).decode(),
        "check": _b64.b64encode(check).decode(),
        "iters": VAULT_PBKDF2_ITERS,
        "hint": hint or "",
        "fmt": fmt or 1,
        "dek_master": _b(dek_m),
        "salt_recovery": _b(salt_r),
        "dek_recovery": _b(dek_r),
    }


@app.get("/api/vault/items")
async def api_vault_items(request: Request):
    _require_admin(request)
    import base64 as _b64
    if not os.path.exists(VAULT_DB):
        return []
    c = _vault_conn()
    try:
        rows = c.execute(
            "SELECT id, title, nonce, blob, created, fav FROM items "
            "WHERE user_id=? ORDER BY id", (_ADMIN_USER_ID,)).fetchall()
    finally:
        c.close()
    return [
        {
            "id": r[0],
            "title": r[1],
            "nonce": _b64.b64encode(r[2]).decode(),
            "blob": _b64.b64encode(r[3]).decode(),
            "created": r[4],
            "fav": r[5] or 0,
        }
        for r in rows
    ]


@app.post("/api/vault/item")
async def api_vault_add(request: Request):
    """Принимает УЖЕ зашифрованные браузером данные."""
    _require_admin(request)
    import base64 as _b64
    import time as _t
    body = await request.json()
    title = (body.get("title") or "").strip()[:120]
    nonce_b64 = body.get("nonce") or ""
    blob_b64 = body.get("blob") or ""
    if not title or not nonce_b64 or not blob_b64:
        return {"ok": False, "error": "bad_request"}
    try:
        nonce = _b64.b64decode(nonce_b64)
        blob = _b64.b64decode(blob_b64)
    except Exception:
        return {"ok": False, "error": "bad_base64"}
    if len(nonce) != 12:
        return {"ok": False, "error": "bad_nonce"}
    c = _vault_conn()
    try:
        cur = c.execute(
            "INSERT INTO items (user_id, title, nonce, blob, created) "
            "VALUES (?,?,?,?,?)",
            (_ADMIN_USER_ID, title, nonce, blob, int(_t.time())))
        c.commit()
        new_id = cur.lastrowid
    finally:
        c.close()
    return {"ok": True, "id": new_id}


@app.delete("/api/vault/item/{item_id}")
async def api_vault_del(item_id: int, request: Request):
    _require_admin(request)
    c = _vault_conn()
    try:
        cur = c.execute("DELETE FROM items WHERE id=? AND user_id=?",
                        (item_id, _ADMIN_USER_ID))
        c.commit()
        n = cur.rowcount
    finally:
        c.close()
    return {"ok": bool(n)}


@app.post("/api/vault/items_batch")
async def api_vault_add_batch(request: Request):
    """Пакетная вставка уже зашифрованных браузером записей (импорт из CSV)."""
    _require_admin(request)
    import base64 as _b64
    import time as _t
    body = await request.json()
    items = body.get("items") or []
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "empty"}
    if len(items) > 2000:
        return {"ok": False, "error": "too_many"}

    now = int(_t.time())
    rows = []
    for it in items:
        title = (it.get("title") or "").strip()[:120]
        try:
            nonce = _b64.b64decode(it.get("nonce") or "")
            blob = _b64.b64decode(it.get("blob") or "")
        except Exception:
            continue
        if not title or len(nonce) != 12 or not blob:
            continue
        rows.append((_ADMIN_USER_ID, title, nonce, blob, now))

    if not rows:
        return {"ok": False, "error": "nothing_valid"}

    c = _vault_conn()
    try:
        c.execute("BEGIN")
        c.executemany(
            "INSERT INTO items (user_id, title, nonce, blob, created) "
            "VALUES (?,?,?,?,?)", rows)
        c.commit()
    except Exception as e:
        try:
            c.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e)[:200]}
    finally:
        c.close()
    return {"ok": True, "added": len(rows)}


@app.post("/api/vault/fav/{item_id}")
async def api_vault_fav(item_id: int, request: Request):
    """Переключение пометки избранного. Содержимое записи не затрагивается."""
    _require_admin(request)
    c = _vault_conn()
    try:
        row = c.execute("SELECT fav FROM items WHERE id=? AND user_id=?",
                        (item_id, _ADMIN_USER_ID)).fetchone()
        if row is None:
            return {"ok": False, "error": "not_found"}
        new = 0 if (row[0] or 0) else 1
        c.execute("UPDATE items SET fav=? WHERE id=? AND user_id=?",
                  (new, item_id, _ADMIN_USER_ID))
        c.commit()
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    finally:
        c.close()
    return {"ok": True, "fav": new}


@app.post("/api/vault/rewrap")
async def api_vault_rewrap(request: Request):
    """Смена мастер-пароля в формате 2: меняется только обёртка DEK.
    Записи не трогаются - DEK остаётся прежним."""
    _require_admin(request)
    import base64 as _b64
    body = await request.json()
    try:
        salt = _b64.b64decode(body.get("salt") or "")
        check = _b64.b64decode(body.get("check") or "")
        dek_master = _b64.b64decode(body.get("dek_master") or "")
    except Exception:
        return {"ok": False, "error": "bad_meta"}
    if len(salt) != 16 or len(check) < 13 or len(dek_master) < 13:
        return {"ok": False, "error": "bad_meta"}
    c = _vault_conn()
    try:
        fmt = c.execute("SELECT fmt FROM meta WHERE user_id=?",
                        (_ADMIN_USER_ID,)).fetchone()
        if not fmt or (fmt[0] or 1) != 2:
            return {"ok": False, "error": "not_fmt2"}
        c.execute("BEGIN")
        c.execute("UPDATE meta SET salt=?, check_blob=?, dek_master=? WHERE user_id=?",
                  (salt, check, dek_master, _ADMIN_USER_ID))
        c.commit()
    except Exception as e:
        try:
            c.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e)[:200]}
    finally:
        c.close()
    return {"ok": True}


@app.post("/api/vault/migrate_v2")
async def api_vault_migrate_v2(request: Request):
    """\u041f\u0435\u0440\u0435\u0432\u043e\u0434 \u043d\u0430 \u0444\u043e\u0440\u043c\u0430\u0442 2: \u0441\u043b\u0443\u0447\u0430\u0439\u043d\u044b\u0439 DEK \u0448\u0438\u0444\u0440\u0443\u0435\u0442 \u0437\u0430\u043f\u0438\u0441\u0438,
    \u0441\u0430\u043c DEK \u0445\u0440\u0430\u043d\u0438\u0442\u0441\u044f \u0434\u0432\u0430\u0436\u0434\u044b \u2014 \u043f\u043e\u0434 \u043c\u0430\u0441\u0442\u0435\u0440-\u043f\u0430\u0440\u043e\u043b\u0435\u043c \u0438 \u043f\u043e\u0434 recovery-\u0441\u0442\u0440\u043e\u043a\u043e\u0439.
    \u0412\u0441\u0451 \u0441\u0447\u0438\u0442\u0430\u0435\u0442\u0441\u044f \u0432 \u0431\u0440\u0430\u0443\u0437\u0435\u0440\u0435, \u0441\u0435\u0440\u0432\u0435\u0440 \u0432\u0438\u0434\u0438\u0442 \u0442\u043e\u043b\u044c\u043a\u043e \u0448\u0438\u0444\u0440\u043e\u0442\u0435\u043a\u0441\u0442."""
    _require_admin(request)
    import base64 as _b64
    body = await request.json()
    try:
        salt = _b64.b64decode(body.get("salt") or "")
        check = _b64.b64decode(body.get("check") or "")
        dek_master = _b64.b64decode(body.get("dek_master") or "")
        dek_recovery = _b64.b64decode(body.get("dek_recovery") or "")
        salt_recovery = _b64.b64decode(body.get("salt_recovery") or "")
    except Exception:
        return {"ok": False, "error": "bad_meta"}
    if (len(salt) != 16 or len(check) < 13 or len(salt_recovery) != 16
            or len(dek_master) < 13 or len(dek_recovery) < 13):
        return {"ok": False, "error": "bad_meta"}
    items = body.get("items")
    if not isinstance(items, list):
        return {"ok": False, "error": "bad_items"}
    rows = []
    for it in items:
        try:
            iid = int(it.get("id"))
            nonce = _b64.b64decode(it.get("nonce") or "")
            blob = _b64.b64decode(it.get("blob") or "")
        except Exception:
            return {"ok": False, "error": "bad_item"}
        if len(nonce) != 12 or not blob:
            return {"ok": False, "error": "bad_item"}
        rows.append((nonce, blob, iid, _ADMIN_USER_ID))
    c = _vault_conn()
    try:
        have = c.execute(
            "SELECT COUNT(*) FROM items WHERE user_id=?",
            (_ADMIN_USER_ID,)).fetchone()[0]
        if have != len(rows):
            return {"ok": False, "error": "count_mismatch",
                    "expected": have, "got": len(rows)}
        c.execute("BEGIN")
        if rows:
            c.executemany(
                "UPDATE items SET nonce=?, blob=? WHERE id=? AND user_id=?", rows)
        c.execute(
            "UPDATE meta SET salt=?, check_blob=?, dek_master=?, "
            "dek_recovery=?, salt_recovery=?, fmt=2 WHERE user_id=?",
            (salt, check, dek_master, dek_recovery, salt_recovery, _ADMIN_USER_ID))
        c.commit()
    except Exception as e:
        try:
            c.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e)[:200]}
    finally:
        c.close()
    return {"ok": True, "migrated": len(rows)}


@app.post("/api/vault/rekey")
async def api_vault_rekey(request: Request):
    """Смена мастер-пароля. Браузер расшифровал всё старым ключом,
    перешифровал новым и прислал сюда. Сервер видит только шифротекст.

    Пишется одной транзакцией. Количество записей сверяется с БД:
    если клиент прислал не все, смена отклоняется целиком."""
    _require_admin(request)
    import base64 as _b64
    body = await request.json()
    try:
        new_salt = _b64.b64decode(body.get("salt") or "")
        new_check = _b64.b64decode(body.get("check") or "")
    except Exception:
        return {"ok": False, "error": "bad_meta"}
    if len(new_salt) != 16 or len(new_check) < 13:
        return {"ok": False, "error": "bad_meta"}
    items = body.get("items")
    if not isinstance(items, list):
        return {"ok": False, "error": "bad_items"}
    rows = []
    for it in items:
        try:
            iid = int(it.get("id"))
            nonce = _b64.b64decode(it.get("nonce") or "")
            blob = _b64.b64decode(it.get("blob") or "")
        except Exception:
            return {"ok": False, "error": "bad_item"}
        if len(nonce) != 12 or not blob:
            return {"ok": False, "error": "bad_item"}
        rows.append((nonce, blob, iid, _ADMIN_USER_ID))
    c = _vault_conn()
    try:
        have = c.execute(
            "SELECT COUNT(*) FROM items WHERE user_id=?",
            (_ADMIN_USER_ID,)).fetchone()[0]
        if have != len(rows):
            return {"ok": False, "error": "count_mismatch",
                    "expected": have, "got": len(rows)}
        c.execute("BEGIN")
        c.executemany(
            "UPDATE items SET nonce=?, blob=? WHERE id=? AND user_id=?", rows)
        c.execute("UPDATE meta SET salt=?, check_blob=? WHERE user_id=?",
                  (new_salt, new_check, _ADMIN_USER_ID))
        c.commit()
    except Exception as e:
        try:
            c.rollback()
        except Exception:
            pass
        return {"ok": False, "error": str(e)[:200]}
    finally:
        c.close()
    return {"ok": True, "rekeyed": len(rows)}


@app.put("/api/vault/item/{item_id}")
async def api_vault_update(item_id: int, request: Request):
    """Обновление записи. Принимает уже зашифрованные браузером данные."""
    _require_admin(request)
    import base64 as _b64
    body = await request.json()
    title = (body.get("title") or "").strip()[:120]
    try:
        nonce = _b64.b64decode(body.get("nonce") or "")
        blob = _b64.b64decode(body.get("blob") or "")
    except Exception:
        return {"ok": False, "error": "bad_base64"}
    if not title or len(nonce) != 12 or not blob:
        return {"ok": False, "error": "bad_request"}
    c = _vault_conn()
    try:
        cur = c.execute(
            "UPDATE items SET title=?, nonce=?, blob=? WHERE id=? AND user_id=?",
            (title, nonce, blob, item_id, _ADMIN_USER_ID))
        c.commit()
        n = cur.rowcount
    finally:
        c.close()
    return {"ok": bool(n)}


# ══════════════ ФАЙЛОВОЕ ХРАНИЛИЩС Е (owner only) ══════════════
import shutil as _sh_storage
import mimetypes as _mime_storage

STORAGE_ROOT = Path("/root/telegram_bot/Data/storage")
STORAGE_RESERVE_MIN = 2 * 1024**3
STORAGE_RESERVE_PCT = 0.15

def _storage_reserve_bytes() -> int:
    total, _u, _f = _sh_storage.disk_usage(str(STORAGE_ROOT.parent))
    return max(STORAGE_RESERVE_MIN, int(total * STORAGE_RESERVE_PCT))

def _storage_free_for_upload() -> int:
    STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
    _t, _u, free = _sh_storage.disk_usage(str(STORAGE_ROOT))
    return max(0, free - _storage_reserve_bytes())

def _storage_resolve(rel: str) -> Path:
    rel = (rel or "").strip().lstrip("/")
    base = STORAGE_ROOT.resolve()
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        raise HTTPException(status_code=400, detail="path traversal")
    return target

def _storage_preview_kind(name: str, mime: str) -> str:
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    if ext in ("jpg","jpeg","png","webp","gif","svg","bmp"): return "image"
    if ext == "pdf": return "pdf"
    if ext in ("txt","md","json","py","log","csv","xml","yml","yaml",
               "js","css","html","ini","sh","conf"): return "text"
    if ext in ("mp4","webm","mov","mkv"): return "video"
    if ext in ("mp3","ogg","wav","m4a","flac"): return "audio"
    return "none"

def _storage_entry(p: Path) -> dict:
    st = p.stat()
    is_dir = p.is_dir()
    mime = "" if is_dir else (_mime_storage.guess_type(p.name)[0] or "application/octet-stream")
    return {
        "name": p.name,
        "rel": str(p.relative_to(STORAGE_ROOT.resolve())),
        "is_dir": is_dir,
        "size": 0 if is_dir else st.st_size,
        "mime": mime,
        "preview": "" if is_dir else _storage_preview_kind(p.name, mime),
        "mtime": datetime.fromtimestamp(st.st_mtime, MSK).strftime("%Y-%m-%d %H:%M"),
    }

def _require_owner(request):
    """403, если вызывающий — не владелец. Storage только для owner."""
    from fastapi import HTTPException
    _st = getattr(request, "state", None)
    _uid = getattr(_st, "uid", None) if _st is not None else None
    if _uid != _ADMIN_USER_ID:
        raise HTTPException(status_code=403, detail="\u0425\u0440\u0430\u043d\u0438\u043b\u0438\u0449\u0435 \u0442\u043e\u043b\u044c\u043a\u043e \u0434\u043b\u044f \u0432\u043b\u0430\u0434\u0435\u043b\u044c\u0446\u0430")


@app.get("/api/storage/quota")
async def api_storage_quota(request: Request = None):
    _require_owner(request)
    total, used, free = _sh_storage.disk_usage(str(STORAGE_ROOT.parent))
    return {"ok": True,
            "free_for_upload": _storage_free_for_upload(),
            "disk_free": free, "disk_total": total,
            "reserve": _storage_reserve_bytes()}

@app.get("/api/storage/list")
async def api_storage_list(path: str = "", request: Request = None):
    _require_owner(request)
    d = _storage_resolve(path)
    if not d.exists() or not d.is_dir():
        return {"ok": False, "error": "not a directory"}
    dirs, files = [], []
    for child in sorted(d.iterdir(), key=lambda x: x.name.lower()):
        e = _storage_entry(child)
        (dirs if e["is_dir"] else files).append(e)
    rel = str(d.relative_to(STORAGE_ROOT.resolve()))
    return {"ok": True, "path": "" if rel == "." else rel,
            "dirs": dirs, "files": files}

@app.post("/api/storage/mkdir")
async def api_storage_mkdir(body: dict, request: Request = None):
    _require_owner(request)
    parent = _storage_resolve(body.get("path", ""))
    name = _safe_filename(body.get("name", ""))
    if not name or name == "file":
        return {"ok": False, "error": "bad name"}
    rel_parent = str(parent.relative_to(STORAGE_ROOT.resolve()))
    target = _storage_resolve(os.path.join(rel_parent, name))
    if target.exists():
        return {"ok": False, "error": "already exists"}
    target.mkdir(parents=True)
    return {"ok": True}

@app.post("/api/storage/upload")
async def api_storage_upload(path: str = "", file: UploadFile = File(...), request: Request = None):
    _require_owner(request)
    d = _storage_resolve(path)
    d.mkdir(parents=True, exist_ok=True)
    name = _safe_filename(file.filename)
    dst = d / name
    if dst.exists():
        stem, ext = os.path.splitext(name)
        i = 1
        while (d / f"{stem}({i}){ext}").exists():
            i += 1
        dst = d / f"{stem}({i}){ext}"
    limit = _storage_free_for_upload()
    written = 0
    CHUNK = 1024 * 1024
    try:
        with open(dst, "wb") as out:
            while True:
                chunk = await file.read(CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > limit:
                    out.close(); dst.unlink(missing_ok=True)
                    return {"ok": False, "error": "disk quota exceeded",
                            "free_for_upload": limit}
                out.write(chunk)
    except Exception as e:
        try: dst.unlink(missing_ok=True)
        except Exception: pass
        return {"ok": False, "error": f"write failed: {e}"}
    return {"ok": True, "entry": _storage_entry(dst)}

@app.get("/api/storage/raw")
async def api_storage_raw(path: str, download: int = 0, request: Request = None):
    _require_owner(request)
    p = _storage_resolve(path)
    if not p.exists() or not p.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    mime = _mime_storage.guess_type(p.name)[0] or "application/octet-stream"
    kw = {"media_type": mime}
    if download:
        kw["filename"] = p.name
    return FileResponse(str(p), **kw)

@app.delete("/api/storage/delete")
async def api_storage_delete(path: str, request: Request = None):
    _require_owner(request)
    p = _storage_resolve(path)
    if p == STORAGE_ROOT.resolve():
        return {"ok": False, "error": "cannot delete root"}
    if not p.exists():
        return {"ok": False, "error": "not found"}
    if p.is_dir():
        _sh_storage.rmtree(p)
    else:
        p.unlink()
    return {"ok": True}

