import sys, types
import proxy_failover as pf

# конфиг: активный основной + резервный с маркером
CONF_PRIMARY = """strict_chain
proxy_dns
remote_dns_subnet 224
tcp_read_time_out 15000
tcp_connect_time_out 8000
[ProxyList]
socks5 196.16.5.5 9468 user1 pass1
#FAILOVER socks5 91.79.43.52 2398 user2 pass2
"""

# конфиг после свапа: активен резерв, основной под маркером
CONF_BACKUP = """strict_chain
proxy_dns
remote_dns_subnet 224
tcp_read_time_out 15000
tcp_connect_time_out 8000
[ProxyList]
#FAILOVER socks5 196.16.5.5 9468 user1 pass1
socks5 91.79.43.52 2398 user2 pass2
"""

def t_parse_primary_active():
    a, b = pf.parse_lines(CONF_PRIMARY)
    assert a == "socks5 196.16.5.5 9468 user1 pass1", a
    assert b == "socks5 91.79.43.52 2398 user2 pass2", b

def t_parse_backup_active():
    a, b = pf.parse_lines(CONF_BACKUP)
    assert a == "socks5 91.79.43.52 2398 user2 pass2", a
    assert b == "socks5 196.16.5.5 9468 user1 pass1", b

def t_proxy_parts_with_creds():
    typ, ip, port, u, p = pf.proxy_parts("socks5 1.2.3.4 1080 bob secret")
    assert (typ, ip, port, u, p) == ("socks5", "1.2.3.4", "1080", "bob", "secret")

def t_proxy_parts_no_creds():
    typ, ip, port, u, p = pf.proxy_parts("socks5 1.2.3.4 1080")
    assert (u, p) == (None, None)

def t_build_curl_has_auth():
    cmd = pf.build_curl("socks5 1.2.3.4 1080 bob secret")
    assert "--proxy" in cmd and "socks5h://1.2.3.4:1080" in cmd
    assert "--proxy-user" in cmd and "bob:secret" in cmd
    assert cmd[-1] == pf.TEST_URL

def t_build_curl_no_auth():
    cmd = pf.build_curl("socks5 1.2.3.4 1080")
    assert "--proxy-user" not in cmd

def t_swap_primary_to_backup():
    out = pf.swap_conf(CONF_PRIMARY)
    a, b = pf.parse_lines(out)
    assert a == "socks5 91.79.43.52 2398 user2 pass2", f"active={a}"
    assert b == "socks5 196.16.5.5 9468 user1 pass1", f"backup={b}"

def t_swap_is_reversible():
    once = pf.swap_conf(CONF_PRIMARY)
    twice = pf.swap_conf(once)
    a1, b1 = pf.parse_lines(CONF_PRIMARY)
    a2, b2 = pf.parse_lines(twice)
    assert (a1, b1) == (a2, b2), "двойной свап должен вернуть исходное"

def t_swap_preserves_other_lines():
    out = pf.swap_conf(CONF_PRIMARY)
    for keep in ["strict_chain", "proxy_dns", "remote_dns_subnet 224",
                 "tcp_read_time_out 15000", "[ProxyList]"]:
        assert keep in out, f"потеряна строка: {keep}"

def t_alive_true_on_probe_ok():
    fake = types.SimpleNamespace(returncode=0, stdout="OK\n", stderr="")
    assert pf.alive("socks5 1.2.3.4 1080", _runner=lambda *a, **k: fake) is True

def t_alive_false_on_probe_refused():
    fake = types.SimpleNamespace(returncode=1, stdout="", stderr="ConnectionRefusedError")
    assert pf.alive("socks5 1.2.3.4 1080", _runner=lambda *a, **k: fake) is False

def t_alive_strips_ld_preload():
    """проверка запускается с env без LD_PRELOAD — иначе python обёрнут proxychains."""
    seen = {}
    def runner(cmd, *a, **k):
        seen["env"] = k.get("env", {})
        return types.SimpleNamespace(returncode=0, stdout="OK", stderr="")
    import os
    os.environ["LD_PRELOAD"] = "/usr/lib/x86_64-linux-gnu/libproxychains.so.4"
    pf.alive("socks5 1.2.3.4 1080", _runner=runner)
    assert "LD_PRELOAD" not in seen["env"], "LD_PRELOAD должен быть удалён из env проверки"

# --- main-логика через мок alive и мок CONF ---
def _patch_conf(tmp_text):
    import pathlib
    class FakePath:
        def __init__(self, txt): self._t = txt; self.written = None; self.name="proxychains4.conf"
        def read_text(self): return self._t
        def write_text(self, t): self.written = t
        def with_name(self, n): return pathlib.Path("/tmp/"+n)
    fp = FakePath(tmp_text)
    pf.CONF = fp
    return fp

def t_main_active_alive_noop():
    fp = _patch_conf(CONF_PRIMARY)
    rc = pf.main(_alive=lambda line: True, _runner=lambda *a, **k: None)
    assert rc == 0 and fp.written is None, "живой активный → без свапа"

def t_main_active_dead_backup_alive_swaps():
    fp = _patch_conf(CONF_PRIMARY)
    calls = {"restart": 0}
    def runner(cmd, *a, **k):
        if cmd[:2] == ["systemctl", "restart"]: calls["restart"] += 1
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    # active мёртв, backup жив
    def alive(line):
        return "91.79.43.52" in line
    # подменим shutil.copy2, чтобы не трогать fs
    import shutil as _sh; _sh.copy2 = lambda *a, **k: None
    rc = pf.main(_alive=alive, _runner=runner)
    assert rc == 0
    assert fp.written is not None, "должен переписать конфиг"
    a, b = pf.parse_lines(fp.written)
    assert a == "socks5 91.79.43.52 2398 user2 pass2", f"после свапа active={a}"
    assert calls["restart"] == 1, "должен рестартнуть united_bot"

def t_main_both_dead_no_swap():
    fp = _patch_conf(CONF_PRIMARY)
    rc = pf.main(_alive=lambda line: False, _runner=lambda *a, **k: None)
    assert rc == 1 and fp.written is None, "оба мертвы → не свапаем"

TESTS = [v for k,v in sorted(globals().items()) if k.startswith("t_")]
if __name__ == "__main__":
    p=f=0
    for fn in TESTS:
        try: fn(); print(f"  PASS  {fn.__name__}"); p+=1
        except AssertionError as e: print(f"  FAIL  {fn.__name__}: {e}"); f+=1
        except Exception as e: print(f"  ERR   {fn.__name__}: {type(e).__name__}: {e}"); f+=1
    print(f"\nИтог: {p} passed, {f} failed")
    sys.exit(1 if f else 0)
