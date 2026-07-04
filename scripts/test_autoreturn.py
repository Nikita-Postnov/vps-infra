import sys, types, tempfile, os, pathlib
import pf_stub as P

PRIMARY = "196.16.5.5"
BACKUP  = "196.16.3.96"

# конфиг: активен ОСНОВНОЙ
CONF_PRIMARY = f"""strict_chain
[ProxyList]
socks5 {PRIMARY} 9468 u p
#FAILOVER socks5 {BACKUP} 9691 u p
"""
# конфиг: активен РЕЗЕРВ (после свапа)
CONF_ON_BACKUP = f"""strict_chain
[ProxyList]
#FAILOVER socks5 {PRIMARY} 9468 u p
socks5 {BACKUP} 9691 u p
"""

def _setup(conf_text, primary_ip=PRIMARY, streak=None):
    d = tempfile.mkdtemp()
    conf = pathlib.Path(d) / "proxychains4.conf"
    conf.write_text(conf_text)
    P.CONF = conf
    anc = pathlib.Path(d) / "primary.txt"
    if primary_ip is not None:
        anc.write_text(primary_ip)
    P.PRIMARY_ANCHOR = str(anc)
    sf = pathlib.Path(d) / "streak"
    if streak is not None:
        sf.write_text(str(streak))
    P.STREAK_FILE = str(sf)
    return conf, sf

def t_on_primary_alive_noop():
    conf, sf = _setup(CONF_PRIMARY, streak=2)
    rc = P.main(_alive=lambda l: True)
    assert rc == 0
    # активен основной → streak сброшен, свапа нет
    assert P._read_streak() == 0
    a, b = P.parse_lines(conf.read_text())
    assert a.split()[1] == PRIMARY  # остался основной

def t_on_backup_primary_dead_no_return():
    conf, sf = _setup(CONF_ON_BACKUP, streak=5)
    # активен резерв, основной ещё МЁРТВ
    rc = P.main(_alive=lambda l: BACKUP in l)  # жив только резерв
    assert rc == 0
    assert P._read_streak() == 0  # основной мёртв → streak сброшен
    a, _ = P.parse_lines(conf.read_text())
    assert a.split()[1] == BACKUP  # остались на резерве

def t_on_backup_primary_alive_streak_grows():
    conf, sf = _setup(CONF_ON_BACKUP, streak=1)
    # активен резерв, основной ОЖИЛ, но streak <3
    rc = P.main(_alive=lambda l: True)
    assert rc == 0
    assert P._read_streak() == 2  # 1→2, ещё не возврат
    a, _ = P.parse_lines(conf.read_text())
    assert a.split()[1] == BACKUP  # пока на резерве (гистерезис)

def t_on_backup_primary_alive_streak_reached_returns():
    conf, sf = _setup(CONF_ON_BACKUP, streak=2)
    calls = {"restart": 0}
    def runner(cmd, **k):
        if cmd[:2] == ["systemctl", "restart"]: calls["restart"] += 1
    rc = P.main(_alive=lambda l: True, _runner=runner)  # streak 2→3 → ВОЗВРАТ
    assert rc == 0
    assert P._read_streak() == 0  # сброшен после возврата
    a, _ = P.parse_lines(conf.read_text())
    assert a.split()[1] == PRIMARY  # ВЕРНУЛИСЬ на основной
    assert calls["restart"] == 1

def t_no_anchor_behaves_legacy():
    conf, sf = _setup(CONF_ON_BACKUP, primary_ip=None, streak=5)
    # нет якоря → не возвращаемся, streak сброшен, остаёмся как есть
    rc = P.main(_alive=lambda l: True)
    assert rc == 0
    a, _ = P.parse_lines(conf.read_text())
    assert a.split()[1] == BACKUP  # без якоря автовозврата нет

def t_failover_forward_still_works():
    # активный мёртв, резерв жив → свап вперёд (существующая логика цела)
    conf, sf = _setup(CONF_PRIMARY, streak=0)
    calls = {"restart": 0}
    def runner(cmd, **k):
        if cmd[:2] == ["systemctl","restart"]: calls["restart"] += 1
    rc = P.main(_alive=lambda l: BACKUP in l, _runner=runner)  # осн мёртв, рез жив
    assert rc == 0
    a, _ = P.parse_lines(conf.read_text())
    assert a.split()[1] == BACKUP  # свапнулись на резерв
    assert calls["restart"] == 1

TESTS=[v for k,v in sorted(globals().items()) if k.startswith("t_")]
if __name__=="__main__":
    p=f=0
    for fn in TESTS:
        try: fn(); print(f"  PASS  {fn.__name__}"); p+=1
        except AssertionError as e: print(f"  FAIL  {fn.__name__}: {e}"); f+=1
        except Exception as e: print(f"  ERR   {fn.__name__}: {type(e).__name__}: {e}"); f+=1
    print(f"\n{p} passed, {f} failed"); sys.exit(1 if f else 0)
