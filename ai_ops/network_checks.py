"""Bounded probes through the active proxy, without inherited proxychains."""
import ipaddress
import json
import os
import subprocess
from pathlib import Path


def proxy_args(conf=Path('/etc/proxychains4.conf'), fallback='127.0.0.1:1086'):
    try:
        lines = conf.read_text(encoding='utf-8').splitlines()
    except OSError:
        lines = []
    for line in lines:
        parts = line.split('#', 1)[0].split()
        if len(parts) < 3 or parts[0] not in ('socks5', 'socks5h', 'socks4', 'http'):
            continue
        host, port = parts[1:3]
        if not port.isdigit() or not 0 < int(port) <= 65535:
            continue
        if ':' in host and not host.startswith('['):
            host = '[' + host + ']'
        scheme = {'socks5': 'socks5h', 'socks5h': 'socks5h', 'socks4': 'socks4a', 'http': 'http'}[parts[0]]
        args = ['--proxy', f'{scheme}://{host}:{port}']
        if len(parts) >= 5:
            args += ['--proxy-user', parts[3] + ':' + parts[4]]
        return args, parts[1] in ('127.0.0.1', 'localhost', '::1') and port == '1081'
    return ['--proxy', 'socks5h://' + fallback], fallback in ('127.0.0.1:1081', 'localhost:1081')


def curl(url, *, code=False, key='', timeout=8, route=None):
    args = ['curl', '--silent', '--max-time', str(timeout), '--noproxy', '']
    args += route if route is not None else proxy_args()[0]
    if code:
        args += ['--output', '/dev/null', '--write-out', '%{http_code}']
    if key:
        args += ['--header', 'Authorization: Bearer ' + key]
    args.append(url)
    # Explicit --proxy already routes the request. LD_PRELOAD would proxy twice.
    env = {k: v for k, v in os.environ.items() if k != 'LD_PRELOAD'}
    try:
        result = subprocess.run(args, check=False, capture_output=True, text=True, timeout=timeout + 2, env=env)
        value = result.stdout.strip() if result.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        value = ''
    if code:
        return value if len(value) == 3 and value.isdigit() else '000'
    return value


def probe(key='', route=None, openrouter_key=''):
    args, local = proxy_args() if route is None else route
    telegram = curl('https://api.telegram.org', code=True, route=args)
    groq = curl('https://api.groq.com/openai/v1/models', code=True, key=key, timeout=12, route=args) if key else 'no-key'
    openrouter = curl('https://openrouter.ai/api/v1/key', code=True, key=openrouter_key, timeout=12, route=args) if openrouter_key else 'no-key'
    country, ip = None, None
    for url in ('https://ipinfo.io/json', 'https://ipwho.is/'):
        try:
            data = json.loads(curl(url, timeout=5, route=args))
            address = ipaddress.ip_address(data.get('ip', ''))
            candidate = data.get('country_code') or data.get('country')
            if address.is_global and isinstance(candidate, str) and candidate:
                country, ip = candidate, str(address)
                break
        except (ValueError, TypeError, AttributeError):
            pass
    # A blocked geolocation service says nothing about Telegram/Groq connectivity.
    reachable = bool(ip) or telegram != '000' or groq not in ('000', 'no-key') or openrouter == '200'
    return {'telegram': telegram, 'groq': groq, 'openrouter': openrouter,
            'country': country, 'ip': ip,
            'reachable': reachable, 'local_adguard': local}
