"""Checks use the selected route, remote DNS and no inherited proxychains."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai_ops"))
import network_checks as N


def test_active_proxy_and_credentials(tmp_path):
    conf = tmp_path / 'proxy.conf'
    conf.write_text('[ProxyList]\n#FAILOVER socks5 127.0.0.1 1081\nsocks5 203.0.113.10 1080 user pass\n')
    args, local = N.proxy_args(conf)
    assert args == ['--proxy', 'socks5h://203.0.113.10:1080', '--proxy-user', 'user:pass']
    assert not local
    conf.write_text('socks5 127.0.0.1 1081\n')
    assert N.proxy_args(conf)[1]


def test_missing_config_falls_back(tmp_path):
    assert N.proxy_args(tmp_path / 'missing')[0] == ['--proxy', 'socks5h://127.0.0.1:1081']


def test_curl_clean_environment_remote_dns_and_timeout(monkeypatch):
    seen = []
    monkeypatch.setenv('LD_PRELOAD', 'libproxychains.so')
    def run(args, **kwargs):
        seen.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout='200')
    monkeypatch.setattr(N.subprocess, 'run', run)
    route = ['--proxy', 'socks5h://127.0.0.1:1081']
    assert N.curl('https://example.com', code=True, key='secret', route=route) == '200'
    args, kwargs = seen[0]
    assert args[args.index('--proxy') + 1].startswith('socks5h:')
    assert 'LD_PRELOAD' not in kwargs['env'] and kwargs['timeout'] == 10
    assert args[-1] == 'https://example.com'


def test_failed_curl_does_not_treat_partial_stdout_as_response(monkeypatch):
    monkeypatch.setattr(N.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=7, stdout='200'))
    assert N.curl('https://example.com', code=True) == '000'


def test_ipinfo_outage_does_not_mean_proxy_outage(monkeypatch):
    responses = {'https://api.telegram.org': '302', 'https://api.groq.com/openai/v1/models': '403'}
    monkeypatch.setattr(N, 'curl', lambda url, **kw: responses.get(url, ''))
    result = N.probe('key')
    assert result['reachable'] and result['ip'] is None and result['groq'] == '403'


def test_geolocation_fallback(monkeypatch):
    monkeypatch.setattr(N, 'curl', lambda url, **kw: (
        '{"ip":"1.1.1.1", "country_code":"NL"}' if 'ipwho' in url else '000'))
    result = N.probe('key')
    assert result['country'] == 'NL' and result['reachable']


def test_all_endpoints_dead(monkeypatch):
    monkeypatch.setattr(N, 'curl', lambda *a, **kw: '000')
    assert not N.probe('key')['reachable']


def test_openrouter_auth_probe_uses_active_route(monkeypatch):
    calls = []
    route = ['--proxy', 'socks5h://127.0.0.1:1081']
    def fake_curl(url, **kw):
        calls.append((url, kw))
        if url.endswith('/api/v1/key'):
            return '200'
        if url == 'https://api.telegram.org':
            return '302'
        if url.endswith('/openai/v1/models'):
            return '403'
        return ''
    monkeypatch.setattr(N, 'curl', fake_curl)
    result = N.probe('groq-key', route=(route, True), openrouter_key='router-key')
    assert result['groq'] == '403'
    assert result['openrouter'] == '200'
    assert result['reachable']
    assert any(url.endswith('/api/v1/key') and kw['route'] == route
               and kw['key'] == 'router-key' for url, kw in calls)
