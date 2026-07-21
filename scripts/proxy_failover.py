#!/usr/bin/env python3
"""
proxy_failover.py — приоритетный failover SOCKS5 для proxychains (Telegram-канал).

Модель: в [ProxyList] две строки — активная и резервная с маркером '#FAILOVER '.
Ровно одна активна (strict_chain, одиночный хоп). Скрипт проверяет активный прокси
через curl к api.telegram.org; если мёртв, а резервный жив — свапает маркер
и рестартит united_bot. Приоритет основного: как только основной оживёт и окажется
активным — остаёмся на нём; свап происходит только когда активный мёртв.

Cron: */2 * * * * /usr/bin/python3 /root/vps-infra/scripts/proxy_failover.py >> /var/log/proxy_failover.log 2>&1

Формат строк прокси (как в proxychains): 'socks5 IP PORT [USER PASS]'.
Креды живут только в конфиге на сервере — скрипт их читает, никуда не пишет наружу.
"""
from __future__ import annotations
import re
import subprocess
import sys
import shutil
import time
from datetime import datetime
from pathlib import Path

CONF = Path("/etc/proxychains4.conf")
TEST_URL = "https://api.telegram.org"
CURL_TIMEOUT = 8
RESTART_CMD = ["systemctl", "restart", "united_bot"]
PRIMARY_ANCHOR = "/etc/proxychains_primary.txt"  # IP истинного основного (не мигрирует)
STREAK_FILE = "/tmp/proxy_primary_ok_streak"     # гистерезис автовозврата
RETURN_STREAK = 3  # основной должен быть жив N циклов подряд до возврата
MARKER = "#FAILOVER "  # префикс для НЕактивной (резервной) socks-строки

_SOCKS_RE = re.compile(r'^\s*(socks[45]|http)\s+\S+', re.I)
_ACTIVE_RE = re.compile(r'^\s*(socks[45]|http)\s+(.+?)\s*$', re.I)
_BACKUP_RE = re.compile(r'^\s*' + re.escape(MARKER) + r'(socks[45]|http)\s+(.+?)\s*$', re.I)


def _log(msg: str) -> None:
    print(f"{datetime.now().isoformat(timespec='seconds')} | {msg}", flush=True)


def parse_lines(conf_text: str):
    """Возвращает (active_line_stripped, backup_line_stripped) — тела строк без маркера.
    active — раскомментированная socks/http; backup — строка с префиксом MARKER."""
    active = None
    backup = None
    for line in conf_text.splitlines():
        mb = _BACKUP_RE.match(line)
        if mb:
            backup = f"{mb.group(1)} {mb.group(2)}".strip()
            continue
        ma = _ACTIVE_RE.match(line)
        if ma and not line.lstrip().startswith("#"):
            active = f"{ma.group(1)} {ma.group(2)}".strip()
    return active, backup


def proxy_parts(proxy_line: str):
    """'socks5 IP PORT USER PASS' → (type, ip, port, user|None, passwd|None)."""
    p = proxy_line.split()
    typ, ip, port = p[0], p[1], p[2]
    user = p[3] if len(p) >= 4 else None
    passwd = p[4] if len(p) >= 5 else None
    return typ, ip, port, user, passwd


def build_curl(proxy_line: str):
    typ, ip, port, user, passwd = proxy_parts(proxy_line)
    scheme = "socks5h" if typ.lower().startswith("socks") else "http"
    cmd = ["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
           "--max-time", str(CURL_TIMEOUT),
           "--proxy", f"{scheme}://{ip}:{port}"]
    if user and passwd:
        cmd += ["--proxy-user", f"{user}:{passwd}"]
    cmd.append(TEST_URL)
    return cmd


# Мини-скрипт TCP-проверки, запускаемый в ЧИСТОМ окружении (без LD_PRELOAD).
_TCP_PROBE = (
    "import socket,sys;"
    "s=socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=float(sys.argv[3]));"
    "s.close();print('OK')"
)


def alive(proxy_line: str, _runner=subprocess.run) -> bool:
    """Прокси жив, если его TCP-порт принимает прямое соединение.

    ВАЖНО: в этом окружении curl И python обёрнуты proxychains (глобальный
    LD_PRELOAD), поэтому любой сетевой вызов из шелла заворачивается через
    активный прокси → проверить прокси 'напрямую' изнутри нельзя (получается
    коннект к прокси через тот же прокси → refused). Решение: запускаем TCP-probe
    в subprocess с окружением БЕЗ LD_PRELOAD — тогда socket идёт напрямую к IP:PORT.
    """
    import os
    _typ, ip, port, _u, _p = proxy_parts(proxy_line)
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    try:
        r = _runner(
            ["python3", "-c", _TCP_PROBE, ip, str(port), str(CURL_TIMEOUT)],
            capture_output=True, text=True, env=env,
        )
    except Exception as e:
        _log(f"probe exception {ip}:{port}: {e}")
        return False
    ok = r.returncode == 0 and "OK" in (r.stdout or "")
    if not ok:
        _log(f"tcp probe fail {ip}:{port}: rc={r.returncode} {(r.stderr or '').strip()[:120]}")
    return ok


def swap_conf(conf_text: str) -> str:
    """Меняет местами активную и резервную socks/http строки (переставляет MARKER)."""
    out = []
    for line in conf_text.splitlines():
        if _BACKUP_RE.match(line):
            # резерв → делаем активным (снять маркер)
            out.append(line.replace(MARKER, "", 1).lstrip())
        elif _ACTIVE_RE.match(line) and not line.lstrip().startswith("#"):
            # активный → делаем резервным (добавить маркер)
            out.append(MARKER + line.lstrip())
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if conf_text.endswith("\n") else "")


def _primary_ip():
    """IP истинного основного из якоря; None если якоря нет (→ legacy-поведение)."""
    try:
        return open(PRIMARY_ANCHOR).read().strip()
    except Exception:
        return None


def _read_streak() -> int:
    try:
        return int(open(STREAK_FILE).read().strip())
    except Exception:
        return 0


def _write_streak(n: int) -> None:
    try:
        open(STREAK_FILE, "w").write(str(n))
    except Exception:
        pass


_OWNER_ID = 507121583
_TOKEN_PATH = "/root/telegram_bot/Data/bot_token.txt"


def _read_token():
    try:
        return open(_TOKEN_PATH).read().strip()
    except Exception:
        return None


def _notify_owner(text: str, _opener=None) -> bool:
    """Алерт владельцу через TG. urllib идёт через proxychains → активный (живой)
    прокси после свапа. Fail-safe: ошибка логируется, не пробрасывается."""
    import urllib.request
    import urllib.parse
    if _opener is None:
        _opener = urllib.request.urlopen
    try:
        token = _read_token()
        if not token:
            _log("notify_owner: нет токена")
            return False
        data = urllib.parse.urlencode({"chat_id": _OWNER_ID, "text": text}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        _opener(req, timeout=10)
        return True
    except Exception as e:
        _log(f"notify_owner failed: {e}")
        # Telegram недоступен (обычно как раз потому, что прокси лёг) —
        # шлём в VK, он ходит напрямую.
        try:
            import sys as _s
            if "/root/telegram_bot" not in _s.path:
                _s.path.insert(0, "/root/telegram_bot")
            from cross_notify import send_vk_message_sync as _vk
            if _vk(text):
                _log("notify_owner: доставлено через VK")
                return True
        except Exception as _ve:
            _log(f"notify_owner VK fallback failed: {_ve}")
        return False


def main(_alive=alive, _runner=subprocess.run) -> int:
    conf = CONF.read_text()
    active, backup = parse_lines(conf)
    if not active:
        _log("нет активной socks-строки в конфиге — abort")
        return 2
    if not backup:
        _log("нет резервной строки (#FAILOVER ...) — failover невозможен, abort")
        return 2

    if _alive(active):
        # активный жив. Проверяем автовозврат: если сейчас на РЕЗЕРВЕ, а истинный
        # основной ожил RETURN_STREAK циклов подряд — свап назад (гистерезис).
        primary_ip = _primary_ip()
        active_is_primary = bool(primary_ip) and active.split()[1] == primary_ip
        if active_is_primary or not primary_ip:
            _write_streak(0)  # на основном (или якорь не задан) — сброс счётчика
            return 0
        # активен резерв — истинный основной это backup (под #FAILOVER)
        if backup and backup.split()[1] == primary_ip and _alive(backup):
            streak = _read_streak() + 1
            _write_streak(streak)
            if streak >= RETURN_STREAK:
                bak = CONF.with_name(CONF.name + f".bak.{time.strftime('%Y%m%d_%H%M%S')}")
                shutil.copy2(CONF, bak)
                CONF.write_text(swap_conf(conf))
                _write_streak(0)
                _log(f"вернулись на основной → {primary_ip} (streak={streak}, бэкап: {bak.name})")
                _notify_owner(f"✅ Прокси: основной восстановлен, вернулся на {primary_ip}")
                try:
                    _runner(RESTART_CMD, check=False)
                except Exception as e:
                    _log(f"restart united_bot exception: {e}")
            else:
                _log(f"основной {primary_ip} жив, streak={streak}/{RETURN_STREAK} — ждём")
        else:
            _write_streak(0)  # основной ещё мёртв — сброс streak
        return 0

    _log(f"активный прокси мёртв: {active.split()[1]}")
    if not _alive(backup):
        _log(f"резервный тоже мёртв: {backup.split()[1]} — VK-канал работает напрямую")
        # Счётчик подряд идущих циклов, когда мертвы оба.
        # Крон раз в 2 мин => 30 циклов ≈ 1 час.
        _both_file = Path("/run/proxy_both_dead")
        try:
            n = int(_both_file.read_text().strip()) if _both_file.exists() else 0
        except Exception:
            n = 0
        n += 1
        try:
            _both_file.write_text(str(n))
        except Exception:
            pass
        # Алертим на 30-м цикле и далее каждые 30 (раз в час), не чаще.
        if n >= 30 and n % 30 == 0:
            _notify_owner(
                f"🔴 Оба прокси мертвы уже ~{n * 2 // 60} ч\n"
                f"основной: {active.split()[1]}\n"
                f"резерв: {backup.split()[1]}\n\n"
                f"Telegram-бот недоступен. VK работает напрямую."
            )
        return 1
    _both_file = Path("/run/proxy_both_dead")
    try:
        if _both_file.exists():
            _both_file.unlink()
    except Exception:
        pass

    # свап + бэкап конфига + рестарт
    bak = CONF.with_name(CONF.name + f".bak.{time.strftime('%Y%m%d_%H%M%S')}")
    shutil.copy2(CONF, bak)
    CONF.write_text(swap_conf(conf))
    _log(f"switched → {backup.split()[1]} (бэкап: {bak.name})")
    _notify_owner(f"⚠️ Прокси: основной мёртв, переключился на резерв {backup.split()[1]}")
    try:
        _runner(RESTART_CMD, check=False)
    except Exception as e:
        _log(f"restart united_bot exception: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
