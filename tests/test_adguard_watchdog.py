"""VPN watchdog: preserve deployed ensure_safe behavior and test without actual network/restarts."""
import os
import pathlib
import subprocess
import time

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "adguard_groq_connect.sh"

CURL = r'''#!/bin/bash
url="${@: -1}"; fmt=""
while [ $# -gt 0 ]; do
  case "$1" in
    -w) fmt="$2"; shift 2;;
    -o) shift 2;;
    *) shift;;
  esac
done
case "$url" in
  *api.groq.com*)
    echo invoked >> "$SC/groq.calls"
    code=$(cat "$SC/groq")
    fmt=${fmt//%\{http_code\}/$code}
    fmt=${fmt//%\{time_total\}/0.4}
    printf "%s" "$fmt";;
  *ipinfo.io*) cat "$SC/ip";;
  *api.telegram.org*)
    n=$(cat "$SC/tg.n" 2>/dev/null || echo 0)
    n=$((n+1)); echo "$n" > "$SC/tg.n"
    code=$(sed -n "${n}p" "$SC/tg.seq")
    [ -n "$code" ] || code=$(tail -1 "$SC/tg.seq")
    fmt=${fmt//%\{http_code\}/$code}
    printf "%s" "$fmt";;
esac
'''

CLI = r'''#!/bin/bash
echo "$*" >> "$SC/cli.log"
[ -f "$SC/tg.after" ] && cp "$SC/tg.after" "$SC/tg.seq"
'''

def run(tmp_path, *, telegram="302", groq="403", last_reconnect=None,
        reconnect_recovers=False, lock_busy=False, okip="84.17.46.76"):
    tmp_path.mkdir(exist_ok=True)
    sc = tmp_path / "scenario"
    sc.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, content in (
        ("curl", CURL),
        ("cli", CLI),
        ("sleep", "#!/bin/sh\nexit 0\n"),
    ):
        target = bin_dir / name
        target.write_text(content, encoding="utf-8")
        target.chmod(0o755)
    if lock_busy:
        target = bin_dir / "flock"
        target.write_text("#!/bin/sh\nexit 1\n")
        target.chmod(0o755)
    (sc / "tg.seq").write_text("\n".join(telegram if isinstance(telegram, list) else [telegram]) + "\n")
    (sc / "groq").write_text(groq)
    (sc / "ip").write_text("154.47.21.17")
    if reconnect_recovers:
        (sc / "tg.after").write_text("302\n")
    state = tmp_path / "state"
    state.mkdir()
    (state / "okip").write_text(okip)
    (state / "strikes").write_text("12")
    (state / "key").write_text("fake")
    if last_reconnect is not None:
        (state / "last_reconnect").write_text(str(last_reconnect))
    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        SC=str(sc),
        ADG_CLI=str(bin_dir / "cli"),
        ADG_KEY_FILE=str(state / "key"),
        ADG_STATE=str(state / "best"),
        ADG_OKIP=str(state / "okip"),
        ADG_STRIKES=str(state / "strikes"),
        ADG_LOCK_FILE=str(state / "watchdog.lock"),
        ADG_RECONNECT_TS=str(state / "last_reconnect"),
    )
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True,
                            text=True, timeout=30)
    cli = (sc / "cli.log").read_text() if (sc / "cli.log").exists() else ""
    return result, cli, sc, state


def test_groq_403_with_healthy_telegram_does_not_reconnect(tmp_path):
    result, cli, sc, state = run(tmp_path, telegram="302", groq="403")
    assert result.returncode == 0
    assert "Telegram работает (HTTP=302): VPN не переключаю" in result.stdout
    assert cli == ""
    assert not (sc / "groq.calls").exists()
    assert (state / "okip").read_text() == "84.17.46.76"


def test_repeated_groq_403_does_not_clear_safety_state_or_reconnect(tmp_path):
    result, cli, _, state = run(tmp_path, telegram="200", groq="403")
    assert result.returncode == 0 and cli == ""
    assert (state / "strikes").read_text() == "12"
    assert not (state / "last_reconnect").exists()


def test_second_telegram_probe_recovers_without_reconnection(tmp_path):
    result, cli, _, state = run(tmp_path, telegram=["000", "302"])
    assert result.returncode == 0
    assert "Telegram восстановился: VPN не переключаю" in result.stdout
    assert cli == ""
    assert not (state / "last_reconnect").exists()


def test_groq_failure_with_both_telegram_probes_down_recovers_once(tmp_path):
    result, cli, sc, state = run(tmp_path, telegram="000", reconnect_recovers=True)
    assert result.returncode == 0
    assert "одна попытка восстановления" in result.stdout
    assert "Telegram восстановлен: HTTP=302" in result.stdout
    assert cli.count("connect -l Netherlands") == 1
    assert (state / "last_reconnect").exists()
    assert not (sc / "groq.calls").exists()


def test_cooldown_prevents_repeated_reconnection(tmp_path):
    result, cli, _, state = run(tmp_path, telegram="000",
                                last_reconnect=int(time.time()))
    assert result.returncode == 1
    assert "интервал 10 минут" in result.stdout
    assert cli == ""
    assert (state / "last_reconnect").exists()


def test_lock_contention_prevents_reconnection(tmp_path):
    result, cli, _, state = run(tmp_path, telegram="000", lock_busy=True)
    assert result.returncode == 0
    assert "Восстановление VPN уже выполняется" in result.stdout
    assert cli == ""
    assert not (state / "last_reconnect").exists()


def test_failed_single_reconnect_is_reported_without_retry(tmp_path):
    result, cli, _, _ = run(tmp_path, telegram="000", reconnect_recovers=False)
    assert result.returncode == 1
    assert "Восстановление не подтверждено" in result.stdout
    assert cli.count("connect -l Netherlands") == 1
