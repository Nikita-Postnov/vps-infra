"""Сторож VPN для Groq (scripts/adguard_groq_connect.sh, WATCHDOG v2) на подменённых curl и adguardvpn-cli.

  • туннель пропал посреди проверки — НЕ «OK» (раньше: «OK groq=200 lat=0.0001s ip=»);
  • AdGuard сам сменил IP на тот, что Groq не пускает, — переподключение сразу, без второй проверки;
  • 403 на прежнем IP при живом Telegram — как раньше, ждём вторую проверку (не рвём связь бота зря);
  • обычный OK запоминает IP, на котором Groq пропускает.
"""
import os
import pathlib
import subprocess
import time

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "adguard_groq_connect.sh"

CURL = r'''#!/bin/bash
# подмена curl: ответы по сценарию из $SC/* ; каждый вызов к Groq берёт следующую строку из groq.seq
url="${@: -1}"; out=""; fmt=""
while [ $# -gt 0 ]; do case "$1" in -w) fmt="$2"; shift 2;; -o) out="$2"; shift 2;; *) shift;; esac; done
case "$url" in
  *api.groq.com*)
    n=$(cat "$SC/groq.n" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "$SC/groq.n"
    line=$(sed -n "${n}p" "$SC/groq.seq"); [ -z "$line" ] && line=$(tail -1 "$SC/groq.seq")
    code=${line%% *}; t=${line##* }
    fmt=${fmt//%\{http_code\}/$code}; fmt=${fmt//%\{time_total\}/$t}; printf "%s" "$fmt";;
  *ipinfo.io*) cat "$SC/ip" 2>/dev/null;;
  *api.telegram.org*) fmt=${fmt//%\{http_code\}/$(cat "$SC/tg")}; printf "%s" "$fmt";;
esac
'''

CLI = r'''#!/bin/bash
echo "$*" >> "$SC/cli.log"
# переподключение даёт новый IP (если задан) — следующий из ip.next
[ -f "$SC/ip.next" ] && { head -1 "$SC/ip.next" > "$SC/ip"; sed -i 1d "$SC/ip.next"; }
'''


def run(tmp, groq, ip="1.1.1.1", tg="302", okip=None, strikes=None, ip_next=None, reconnect_ts=None):
    sc = tmp / "sc"
    sc.mkdir()
    bin_ = tmp / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text(CURL)
    (bin_ / "curl").chmod(0o755)
    (bin_ / "cli").write_text(CLI)
    (bin_ / "cli").chmod(0o755)
    (bin_ / "sleep").write_text("#!/bin/bash\n")
    (bin_ / "sleep").chmod(0o755)
    (sc / "groq.seq").write_text("\n".join(groq) + "\n")
    (sc / "ip").write_text(ip)
    (sc / "tg").write_text(tg)
    if ip_next:
        (sc / "ip.next").write_text("\n".join(ip_next) + "\n")
    st = tmp / "st"
    st.mkdir()
    if okip:
        (st / "okip").write_text(okip)
    if strikes:
        (st / "strikes").write_text(str(strikes))
    (st / "key").write_text("k")
    if reconnect_ts is not None:
        (st / "reconnect").write_text(str(reconnect_ts))
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", SC=str(sc), ADG_CLI=str(bin_ / "cli"),
               ADG_STATE=str(st / "best"), ADG_OKIP=str(st / "okip"), ADG_STRIKES=str(st / "strikes"),
               ADG_KEY_FILE=str(st / "key"), ADG_RECONNECT_TS=str(st / "reconnect"))
    r = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    cli = (sc / "cli.log").read_text() if (sc / "cli.log").exists() else ""
    return r.stdout + r.stderr, cli, st



def test_telegram_healthy_never_rotates_for_groq_403(tmp_path):
    out, cli, _ = run(tmp_path, ["403 0.3"], tg="302")
    assert "Telegram доступен через VPN" in out and cli == ""


def test_telegram_healthy_never_rotates_for_groq_timeout(tmp_path):
    out, cli, _ = run(tmp_path, ["000 15.0"], tg="302")
    assert "Telegram доступен через VPN" in out and cli == ""


def test_telegram_down_but_groq_healthy_does_not_rotate(tmp_path):
    out, cli, _ = run(tmp_path, ["200 0.3"], tg="000")
    assert "Groq отвечает" in out and cli == ""


def test_both_down_attempt_one_reconnect_without_automatic_pick(tmp_path):
    out, cli, _ = run(tmp_path, ["000 0.3"], tg="000")
    assert cli.count("connect -l Netherlands") == 1
    assert "массовый подбор IP автоматически не запускаю" in out


def test_recent_reconnect_blocks_more_disruption(tmp_path):
    out, cli, _ = run(tmp_path, ["000 0.3"], tg="000", reconnect_ts=int(time.time()))
    assert "менее 10 минут" in out and cli == ""
