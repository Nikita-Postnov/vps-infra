#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-Ops: самодиагностика и автопочинка инфраструктуры ботов (уровни 1+2).
Таймер раз в 3 мин. Проблема считается реальной, если видна 2 проверки
подряд. Сначала детерминированная «первая помощь», затем ИИ (Groq,
function calling) разбирает логи и может действовать ТОЛЬКО инструментами
из белого списка с жёсткими лимитами. Код не правит.
Флаги: --dry (без действий), --force (аудит даже без проблем),
       --status (показать состояние и выйти).
Пауза: touch /root/ai_ops/PAUSE
"""
import fcntl
import html
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import network_checks

BASE = Path(os.environ.get("NPCORE_AIOPS_DIR", "/root/ai_ops"))
CFG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
STATE_F = BASE / "state.json"
LOG_F = BASE / "ai_ops.log"
PAUSE_F = BASE / "PAUSE"

SOCKS = CFG.get("socks", "127.0.0.1:1081")
CHAT = CFG.get("chat_id")
TOPIC = CFG.get("topic")
MODEL = CFG.get("model", "openai/gpt-oss-120b")
SERVICES = CFG.get("services", ["united_bot", "vk_bot", "dashboard", "tg_userbot", "adguardvpn", "nginx"])
RESTARTABLE = set(CFG.get("restartable", SERVICES))
ERR_THRESHOLD = int(CFG.get("err_threshold", 5))
RESET_THRESHOLD = int(CFG.get("reset_threshold", 3))
COOLDOWN = int(CFG.get("cooldown_sec", 1800))
MAX_ACTIONS_HOUR = int(CFG.get("max_actions_hour", 6))
MAX_RESTARTS_SVC_HOUR = int(CFG.get("max_restarts_per_service_hour", 2))
MAX_LLM_STEPS = int(CFG.get("max_llm_steps", 8))
MAX_LLM_ACTIONS = int(CFG.get("max_llm_actions", 3))

GROQ_KEY_F = "/root/telegram_bot/Data/groq_key.txt"
BOT_TOKEN_F = "/root/telegram_bot/Data/bot_token.txt"
RUN_LOG = "/root/telegram_bot/run.log"

DRY = False
READONLY = False
REPORTS_F = BASE / "reports.jsonl"


# ───────────────────────── утилиты ─────────────────────────
def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg
    print(line, flush=True)
    try:
        if LOG_F.exists() and LOG_F.stat().st_size > 1_000_000:
            LOG_F.write_text("", encoding="utf-8")
        with LOG_F.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def sh(cmd, timeout=40):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        out = p.stdout or ""
        if p.returncode and p.stderr:
            out += "\n" + p.stderr
        return p.returncode, out
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as e:
        return 1, str(e)


def read_file(path):
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except Exception:
        return ""


_MASKS = [
    (re.compile(r"\d{6,12}:[A-Za-z0-9_-]{20,}"), "<BOT_TOKEN>"),
    (re.compile(r"gsk_[A-Za-z0-9]{10,}"), "<GROQ_KEY>"),
    (re.compile(r"(?i)bearer\s+\S+"), "Bearer <KEY>"),
    (re.compile(r"\b[0-9a-f]{32}\b"), "<HEX32>"),
    (re.compile(r"(?i)(password|passwd|secret|token|api_hash)(\s*[=:]\s*)\S+"), r"\1\2<HIDDEN>"),
]


def mask(s):
    s = str(s)
    for rx, rep in _MASKS:
        s = rx.sub(rep, s)
    return s


def load_state():
    try:
        return json.loads(STATE_F.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(st):
    if READONLY:
        return
    try:
        tmp = STATE_F.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(STATE_F)
    except Exception as e:
        log("save_state fail: %s" % e)


# ───────────────────────── детектор ─────────────────────────
_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \| (ERROR|CRITICAL) \| (.*)$")


def recent_errors(window=300):
    _, out = sh("tail -n 800 " + RUN_LOG)
    now = time.time()
    res = []
    for line in out.splitlines():
        m = _TS.match(line.strip())
        if not m:
            continue
        try:
            t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
        except Exception:
            continue
        if now - t <= window:
            res.append(m.group(3)[:220])
    return res


def detect():
    probs, facts = [], {}
    for s in SERVICES:
        _, out = sh("systemctl is-active " + s)
        st = out.strip().splitlines()[0] if out.strip() else "unknown"
        facts["svc:" + s] = st
        if st != "active":
            probs.append({"code": "svc:" + s, "text": "сервис %s: %s" % (s, st)})
    net = network_checks.probe(read_file(GROQ_KEY_F), route=network_checks.proxy_args(fallback=SOCKS))
    facts["vpn"] = ("%s / %s" % (net['country'], net['ip']) if net['ip'] else
                    "выход работает; геолокация недоступна" if net['reachable'] else "нет ответа")
    facts["local_adguard"] = net['local_adguard']
    facts["telegram"], facts["groq"] = net['telegram'], net['groq']
    if not net['reachable']:
        probs.append({"code": "vpn:down", "text": "Нет ответа через активный прокси"})
    else:
        if net['telegram'] == '000':
            probs.append({"code": "tg:down", "text": "Telegram недоступен через активный прокси"})
        if net['groq'] != '200':
            probs.append({"code": "groq:" + net['groq'], "text": "Groq: " + (
                "ключ не задан" if net['groq'] == 'no-key' else "HTTP " + net['groq'])})
    errs = recent_errors(300)
    facts["errors_5min"] = len(errs)
    if len(errs) >= ERR_THRESHOLD:
        probs.append({"code": "errors:spike", "text": "%d ошибок в run.log за 5 мин" % len(errs)})
    _, out = sh("journalctl -u tg_userbot --since '5 min ago' --no-pager -q | grep -c 'Connection reset'")
    try:
        resets = int(out.strip().splitlines()[0])
    except Exception:
        resets = 0
    facts["userbot_resets_5min"] = resets
    if resets >= RESET_THRESHOLD:
        probs.append({"code": "userbot:resets", "text": "userbot: %d разрывов за 5 мин" % resets})
    _, out = sh("df -P / | awk 'NR==2{print $5}'")
    try:
        disk = int(out.strip().rstrip("%"))
    except Exception:
        disk = 0
    facts["disk_pct"] = disk
    if disk >= 90:
        probs.append({"code": "disk:high", "text": "диск заполнен на %d%%" % disk})
    _, out = sh("free -m | awk '/Mem:/{print int($3*100/$2)}'")
    try:
        ram = int(out.strip())
    except Exception:
        ram = 0
    facts["ram_pct"] = ram
    if ram >= 95:
        probs.append({"code": "ram:high", "text": "RAM занята на %d%%" % ram})
    return probs, facts


def fmt_facts(f):
    order = [k for k in f if k.startswith("svc:")] + ["vpn", "telegram", "groq", "errors_5min", "userbot_resets_5min", "disk_pct", "ram_pct"]
    return "\n".join("%s = %s" % (k, f[k]) for k in order if k in f)


# ───────────────────────── действия (с лимитами) ─────────────────────────
def _allowed(state, svc=None):
    now = time.time()
    state["actions"] = [t for t in state.get("actions", []) if now - t < 3600]
    if len(state["actions"]) >= MAX_ACTIONS_HOUR:
        return False, "лимит действий в час исчерпан"
    if svc:
        r = state.setdefault("restarts", {})
        r[svc] = [t for t in r.get(svc, []) if now - t < 3600]
        if len(r[svc]) >= MAX_RESTARTS_SVC_HOUR:
            return False, "лимит рестартов %s в час исчерпан" % svc
    return True, ""


def _mark(state, svc=None):
    now = time.time()
    state.setdefault("actions", []).append(now)
    if svc:
        state.setdefault("restarts", {}).setdefault(svc, []).append(now)


def act_restart(svc, state, actions):
    if svc not in RESTARTABLE:
        return "запрещено: %s не в белом списке" % svc
    ok, why = _allowed(state, svc)
    if not ok:
        return "отказ: " + why
    if DRY:
        actions.append("[dry] restart " + svc)
        return "dry-run: restart %s не выполнен" % svc
    rc, _ = sh("systemctl restart " + svc, timeout=300)
    _mark(state, svc)
    time.sleep(6)
    st = sh("systemctl is-active " + svc)[1].strip()
    actions.append("restart %s → %s" % (svc, st))
    log("action: restart %s rc=%s -> %s" % (svc, rc, st))
    return "restart %s: rc=%s, сейчас %s" % (svc, rc, st)


def act_vpn_repick(state, actions):
    if not network_checks.proxy_args(fallback=SOCKS)[1]:
        return "отказ: активный маршрут не использует локальный AdGuard"
    ok, why = _allowed(state, "vpn_repick")
    if not ok:
        return "отказ: " + why
    if DRY:
        actions.append("[dry] vpn_repick")
        return "dry-run: vpn_repick не выполнен"
    rc, out = sh("bash /root/adguard_groq_connect.sh pick", timeout=260)
    _mark(state, "vpn_repick")
    tail = "\n".join(out.strip().splitlines()[-4:])
    actions.append("vpn_repick → " + (tail.splitlines()[-1] if tail else "rc=%s" % rc))
    log("action: vpn_repick rc=%s" % rc)
    return "vpn_repick rc=%s\n%s" % (rc, tail)


def act_doctor(state, actions):
    ok, why = _allowed(state, "doctor")
    if not ok:
        return "отказ: " + why
    if DRY:
        actions.append("[dry] run_doctor")
        return "dry-run: doctor не выполнен"
    rc, out = sh("curl -s -m 90 -X POST http://127.0.0.1:9102/doctor_fix", timeout=100)
    _mark(state, "doctor")
    actions.append("run_doctor (rc=%s)" % rc)
    log("action: doctor rc=%s" % rc)
    return out[:3000]


LOG_SOURCES = {
    "bot": "tail -n {n} " + RUN_LOG,
    "userbot": "journalctl -u tg_userbot -n {n} --no-pager -q",
    "vk": "journalctl -u vk_bot -n {n} --no-pager -q",
    "dashboard": "journalctl -u dashboard -n {n} --no-pager -q",
    "vpn": "journalctl -u adguardvpn -u adguard-groq-watchdog -n {n} --no-pager -q",
}


# ───────────────────────── ИИ (Groq, function calling) ─────────────────────────
TOOLS = [
    {"type": "function", "function": {
        "name": "read_log", "description": "Последние строки лога источника (секреты замаскированы).",
        "parameters": {"type": "object", "properties": {
            "source": {"type": "string", "enum": sorted(LOG_SOURCES)},
            "lines": {"type": "integer", "minimum": 10, "maximum": 120}},
            "required": ["source"]}}},
    {"type": "function", "function": {
        "name": "selfcheck", "description": "Проверить сервисы, VPN, Telegram, Groq, ошибки, диск, RAM.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "restart_service", "description": "Перезапустить сервис из белого списка. Лимиты применяются автоматически.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "enum": sorted(RESTARTABLE)}}, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "vpn_repick", "description": "Переподключить AdGuard VPN на выходной IP, который пропускает Groq.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "run_doctor", "description": "Запустить Doctor бота: проверка целостности данных и починка.",
        "parameters": {"type": "object", "properties": {}}}},
]

SYSTEM = (
    "Ты — SRE-ассистент личной инфраструктуры Никиты на Debian VPS (Москва).\n"
    "Сервисы: united_bot (Telegram-бот, лог run.log), vk_bot, dashboard (FastAPI :8081, Mini App), "
    "tg_userbot (Telethon, уведомления о входящих ЛС), adguardvpn (AdGuard VPN CLI, SOCKS 127.0.0.1:1081, "
    "выход NL; через него идёт весь трафик к Telegram и Groq; Groq пропускает не все IP AdGuard — это лечит vpn_repick), nginx.\n"
    "Прямой выход сервера — РФ, Telegram и Groq напрямую недоступны.\n"
    "Правила:\n"
    "1) Сначала разберись (read_log, selfcheck), потом действуй.\n"
    "2) Действуй только инструментами и минимально: не более 3 действий за инцидент.\n"
    "3) Если причина внешняя (провайдер, Telegram/Groq лежат у себя) — не перезапускай, просто опиши.\n"
    "4) После действия проверь selfcheck.\n"
    "5) Лимиты применяются автоматически; при отказе не повторяй.\n"
    "6) Итог — краткий отчёт на русском для Telegram, обычным текстом без Markdown и таблиц, строго в формате:\n"
    "🔎 Что случилось: ...\n🧠 Вероятная причина: ...\n🛠 Что сделано: ...\n✋ Вручную: ... (что сделать руками, или «ничего»)\n"
    "Не выдумывай факты — опирайся только на логи и результаты инструментов.\n"
    "Как читать журнал systemd: «Stopping…» и «Deactivated successfully» без ошибок и traceback — "
    "это ШТАТНАЯ остановка (вручную или другим сторожем), а не падение. "
    "Падение — это «Failed», «status=1/FAILURE», «code=killed»/«code=dumped», traceback, OOM.\n"
    "Если по логам причину установить нельзя — так и напиши: «по логам причина не видна». "
    "Журналы затронутых сервисов уже приложены к сообщению — сначала изучи их."
)


def groq_chat(messages, tools=None, tool_choice="auto"):
    body = {"model": MODEL, "messages": messages, "temperature": 0.2, "max_tokens": 1500}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice
    key = read_file(GROQ_KEY_F)
    p = subprocess.run(
        ["curl", "-s", "-m", "90", "--noproxy", ""] + network_checks.proxy_args(fallback=SOCKS)[0] + [
         "-H", "Authorization: Bearer " + key, "-H", "Content-Type: application/json",
         "--data-binary", "@-", "https://api.groq.com/openai/v1/chat/completions"],
        input=json.dumps(body), capture_output=True, text=True, timeout=100,
        env={k: v for k, v in os.environ.items() if k != "LD_PRELOAD"})
    try:
        j = json.loads(p.stdout)
    except Exception:
        raise RuntimeError("Groq: не JSON: " + mask(p.stdout[:200]))
    if "error" in j:
        raise RuntimeError("Groq: " + mask(str(j["error"])[:300]))
    return j["choices"][0]["message"]


# GROQ-RETRY v1: Groq на бесплатном тарифе — 8000 токенов/мин на ВЕСЬ аккаунт (бот тоже
# тратит). При «Rate limit … try again in 2.8s» раньше разбор инцидента просто терялся.
# Теперь ждём столько, сколько просит Groq (+1 с, максимум 30 с), и повторяем до 2 раз.
_groq_chat_raw = groq_chat


def _groq_rl_wait(txt):
    import re as _re
    if "rate limit" not in txt.lower():
        return None
    m = _re.search(r"try again in (?:(\d+)m)?([\d.]+)(ms|s)", txt)
    if not m:
        return 10.0
    sec = float(m.group(2)) / (1000 if m.group(3) == "ms" else 1) + 60 * int(m.group(1) or 0)
    return min(sec + 1, 30.0)


def groq_chat(messages, tools=None, tool_choice="auto"):
    import time as _t
    res = None
    for attempt in range(3):
        try:
            res = _groq_chat_raw(messages, tools, tool_choice)
        except Exception as e:
            w = _groq_rl_wait(str(e)) if attempt < 2 else None
            if w is None:
                raise
            log(f"groq rate limit -> жду {w:.1f} с и повторяю ({attempt + 1}/2)")
            _t.sleep(w)
            continue
        w = _groq_rl_wait(str(res)[:800]) if (attempt < 2 and isinstance(res, dict) and res.get("error")) else None
        if w is None:
            return res
        log(f"groq rate limit -> жду {w:.1f} с и повторяю ({attempt + 1}/2)")
        _t.sleep(w)
    return res


def run_tool(name, args, state, actions, counter):
    mutating = name in ("restart_service", "vpn_repick", "run_doctor")
    if mutating and counter[0] >= MAX_LLM_ACTIONS:
        return "отказ: лимит действий ИИ за инцидент исчерпан"
    if name == "read_log":
        src = args.get("source", "bot")
        n = max(10, min(int(args.get("lines", 60) or 60), 120))
        cmd = LOG_SOURCES.get(src)
        if not cmd:
            return "неизвестный источник"
        return mask(sh(cmd.format(n=n))[1])[-6000:]
    if name == "selfcheck":
        p, f = detect()
        return "Проблемы: " + ("; ".join(x["text"] for x in p) or "нет") + "\n" + fmt_facts(f)
    if mutating:
        counter[0] += 1
    if name == "restart_service":
        return act_restart(str(args.get("name", "")), state, actions)
    if name == "vpn_repick":
        return act_vpn_repick(state, actions)
    if name == "run_doctor":
        return act_doctor(state, actions)
    return "неизвестный инструмент"


def agent(context, state, actions):
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": context}]
    counter = [0]
    for _ in range(MAX_LLM_STEPS):
        m = groq_chat(msgs, TOOLS)
        tcs = m.get("tool_calls") or []
        if not tcs:
            return (m.get("content") or "").strip()
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": tcs})
        for tc in tcs:
            fn = tc.get("function", {})
            try:
                a = json.loads(fn.get("arguments") or "{}")
            except Exception:
                a = {}
            res = run_tool(fn.get("name", ""), a, state, actions, counter)
            log("tool %s(%s) -> %s" % (fn.get("name"), json.dumps(a, ensure_ascii=False), mask(res)[:120].replace("\n", " ")))
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": mask(res)[:6000]})
    m = groq_chat(msgs + [{"role": "user", "content": "Лимит шагов исчерпан. Дай итоговый отчёт в заданном формате без вызова инструментов."}],
                  TOOLS, tool_choice="none")
    return (m.get("content") or "").strip()


def build_context(persisted, actions, probs_now, facts):
    errs = recent_errors(900)
    uniq, seen = [], set()
    for e in reversed(errs):
        k = re.sub(r"\d+", "N", e)[:120]
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
        if len(uniq) >= 15:
            break
    parts = ["Обнаруженные проблемы (подтверждены 2 проверками подряд):"]
    parts += ["- " + p["text"] for p in persisted] if persisted else ["- нет (ручной аудит по запросу)"]
    parts.append("\nАвтоматическая первая помощь уже выполнила:")
    parts += ["- " + a for a in actions] if actions else ["- ничего"]
    parts.append("\nСостояние сейчас:")
    parts.append("Проблемы: " + ("; ".join(p["text"] for p in probs_now) or "нет"))
    parts.append(fmt_facts(facts))
    parts.append("\nУникальные ошибки run.log за 15 мин (новые сверху):")
    parts += ["- " + e for e in uniq] if uniq else ["- нет"]
    def _journal_block(title, cmd, limit=3000):
        _, out = sh(cmd, timeout=20)
        parts.append("\n" + title + ":")
        parts.append(out.strip()[-limit:] or "(пусто)")

    for p in persisted:
        c = p["code"]
        if c.startswith("svc:"):
            s = c[4:]
            _journal_block("Журнал " + s + " (25 строк; строки после «Started» — перезапуск первой помощью)",
                           "journalctl -u " + s + " -n 25 --no-pager -q")
    codes = {p["code"] for p in persisted}
    if "errors:spike" in codes:
        _journal_block("Хвост run.log (40 строк)", "tail -n 40 " + RUN_LOG, 4000)
    if "userbot:resets" in codes:
        _journal_block("Журнал tg_userbot (25 строк)", "journalctl -u tg_userbot -n 25 --no-pager -q")
    if any(c == "vpn:down" or c.startswith("groq:") or c == "tg:down" for c in codes):
        _journal_block("Журнал VPN (20 строк)",
                       "journalctl -u adguardvpn -u adguard-groq-watchdog -n 20 --no-pager -q")
    return mask("\n".join(parts))


# ───────────────────────── первая помощь ─────────────────────────
def first_aid(persisted, state, actions, facts=None):
    codes = {p["code"] for p in persisted}
    local = (facts or {}).get("local_adguard", False)
    if "svc:adguardvpn" in codes or ("vpn:down" in codes and local):
        act_restart("adguardvpn", state, actions)
        return
    for c in sorted(codes):
        if c.startswith("svc:") and c[4:] in RESTARTABLE:
            act_restart(c[4:], state, actions)
    # 401/429/5xx are key/rate/provider failures, not a reason to tear down VPN.
    if local and "groq:403" in codes:
        act_vpn_repick(state, actions)


# ───────────────────────── Telegram ─────────────────────────
def tg_send(text):
    token = read_file(BOT_TOKEN_F)
    if not token or not CHAT:
        log("tg_send: нет токена/чата")
        return False
    args = ["curl", "-s", "-m", "20", "--noproxy", ""] + network_checks.proxy_args(fallback=SOCKS)[0] + [
            "https://api.telegram.org/bot" + token + "/sendMessage",
            "--data-urlencode", "chat_id=%s" % CHAT,
            "--data-urlencode", "text=" + text,
            "--data-urlencode", "parse_mode=HTML",
            "--data-urlencode", "disable_web_page_preview=true"]
    if TOPIC:
        args += ["--data-urlencode", "message_thread_id=%s" % TOPIC]
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=30,
                           env={k: v for k, v in os.environ.items() if k != "LD_PRELOAD"})
    except Exception as e:
        log("tg_send exc: %s" % e)
        return False
    ok = '"ok":true' in p.stdout
    if not ok:
        log("tg_send fail: " + mask(p.stdout[:300]))
    return ok


def compose(persisted, actions, final_probs, report, manual):
    e = html.escape
    lines = ["🤖 <b>AI-Ops: " + ("ручной аудит" if manual and not persisted else "инцидент") + "</b>"]
    if persisted:
        lines.append("<b>Обнаружено:</b>")
        lines += ["• " + e(p["text"]) for p in persisted]
    lines.append("<b>Автодействия:</b>")
    lines += ["• " + e(a) for a in actions] if actions else ["• нет"]
    if final_probs:
        lines.append("<b>Сейчас:</b> ⚠️ " + e("; ".join(p["text"] for p in final_probs)))
    else:
        lines.append("<b>Сейчас:</b> ✅ всё в норме")
    if report:
        lines.append("")
        lines.append(e(report[:2800]))
    if DRY:
        lines.append("\n<i>dry-run: действия не выполнялись</i>")
    return "\n".join(lines)


# ───────────────────────── main ─────────────────────────
def _save_report(sig, persisted, actions, final_probs, report, manual):
    rec = {"ts": int(time.time()), "sig": sig, "manual": bool(manual), "dry": DRY,
           "found": [p["text"] for p in persisted], "actions": list(actions),
           "now": [p["text"] for p in final_probs], "report": mask(report)[:4000]}
    try:
        lines = REPORTS_F.read_text(encoding="utf-8").splitlines() if REPORTS_F.exists() else []
        lines.append(json.dumps(rec, ensure_ascii=False))
        REPORTS_F.write_text("\n".join(lines[-50:]) + "\n", encoding="utf-8")
    except Exception as e:
        log("save_report fail: %s" % e)


def _main():
    global DRY, READONLY
    argv = sys.argv[1:]
    DRY = "--dry" in argv
    force = "--force" in argv
    READONLY = DRY or force
    if "--status" in argv:
        p, f = detect()
        print("Проблемы:", "; ".join(x["text"] for x in p) or "нет")
        print(fmt_facts(f))
        return
    if PAUSE_F.exists() and not force:
        log("paused (есть файл PAUSE)")
        return

    state = load_state()
    probs, facts = detect()
    codes = sorted(p["code"] for p in probs)
    prev = set(state.get("pending", []))
    state["pending"] = codes

    inc = state.get("incident") or {}
    # Migrate legacy signatures; remember each component through the whole outage.
    seen = set(inc.get("seen", inc.get("sig", "").split("|"))) - {"", "manual"}
    if not probs and not force:
        if inc:
            inc["healthy_runs"] = inc.get("healthy_runs", 0) + 1
            state["incident"] = inc
            if inc["healthy_runs"] >= 2:
                tg_send("✅ <b>AI-Ops: всё восстановлено</b>\n" + html.escape(fmt_facts(facts)))
                _save_report("recovered", [], [], [], "Все проблемы устранены (две проверки подряд).", False)
                state["incident"] = None
        save_state(state)
        log("ok")
        return
    if inc:
        inc["healthy_runs"] = 0

    persisted = probs if force else [p for p in probs if p["code"] in prev]
    if not persisted and not force:
        save_state(state)
        log("pending (ждём подтверждения): " + ",".join(codes))
        return

    sig = "|".join(sorted(p["code"] for p in persisted)) or "manual"
    new_codes = {p["code"] for p in persisted} - seen
    # Changing error counts or a temporarily disappearing symptom never resets cooldown.
    if not force and inc and not new_codes and time.time() - inc.get("ts", 0) < COOLDOWN:
        save_state(state)
        log("cooldown: " + sig)
        return

    log("incident: " + sig)
    actions = []
    first_aid(persisted, state, actions, facts)
    if actions and not DRY:
        time.sleep(15)
        probs, facts = detect()

    if facts.get("groq") == "200" and (force or new_codes or actions):
        try:
            report = agent(build_context(persisted, actions, probs, facts), state, actions)
        except Exception as ex:
            report = "(ИИ-анализ не удался: %s)" % mask(ex)
            log("agent fail: %s" % mask(ex))
    else:
        report = "(Groq недоступен — выполнена только автоматическая первая помощь, без ИИ-анализа)"

    if actions and not DRY:
        probs, facts = detect()
    notified = set(inc.get("notified", seen))
    confirmed = {p["code"] for p in persisted}
    retry = confirmed - notified and time.time() - inc.get("notify_attempt", 0) >= COOLDOWN
    notify = force or new_codes or retry
    if notify:
        delivered = tg_send(compose(persisted, actions, probs, report, force))
        if delivered:
            notified.update(confirmed)
    if force or new_codes or actions:
        _save_report(sig, persisted, actions, probs, report, force)
    state["pending"] = sorted(p["code"] for p in probs)
    state["incident"] = {"sig": sig, "ts": time.time(), "seen": sorted(seen | confirmed),
                         "notified": sorted(notified),
                         "notify_attempt": time.time() if notify else inc.get("notify_attempt", 0),
                         "healthy_runs": 0 if probs else 1}
    save_state(state)
    log("done: actions=%d, left=%d" % (len(actions), len(probs)))


def main():
    # Timer and manual audit must not repair/send the same incident concurrently.
    BASE.mkdir(parents=True, exist_ok=True)
    with (BASE / 'run.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log('already running')
            return
        _main()


if __name__ == "__main__":
    main()
