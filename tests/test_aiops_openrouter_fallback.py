"""Резервирование ИИ-провайдера без переключения VPN и без реальных сетевых вызовов."""
import json
from types import SimpleNamespace

import pytest

from test_aiops_incidents import ops  # noqa: F401


def test_groq_403_switches_single_request_to_openrouter(ops, monkeypatch):
    module, *_ = ops
    calls = []
    monkeypatch.setattr(module, "read_file",
                        lambda path: "sk-or-v1-" + "x" * 40
                        if "openrouter" in path else "gsk_" + "x" * 40)

    def fake_run(cmd, **kwargs):
        calls.append((cmd[-1], json.loads(kwargs["input"]), kwargs["env"]))
        if "api.groq.com" in cmd[-1]:
            return SimpleNamespace(returncode=0, stdout=(
                '{"error":{"message":"Access denied. Please check your network settings."}}'
                "\n__NPCORE_HTTP_STATUS__:403"))
        return SimpleNamespace(returncode=0, stdout=(
            '{"choices":[{"message":{"role":"assistant","content":"Готово"}}]}'
            "\n__NPCORE_HTTP_STATUS__:200"))

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    result = module.groq_chat([{"role": "user", "content": "проверка"}], module.TOOLS)
    assert result["content"] == "Готово"
    assert len(calls) == 2
    assert calls[0][0] == "https://api.groq.com/openai/v1/chat/completions"
    assert calls[1][0] == "https://openrouter.ai/api/v1/chat/completions"
    assert calls[1][1]["model"] == "openai/gpt-oss-120b"
    assert calls[1][1]["tools"] == module.TOOLS
    assert all("LD_PRELOAD" not in env for _, _, env in calls)


def test_groq_401_does_not_fall_back(ops, monkeypatch):
    module, *_ = ops
    monkeypatch.setattr(module, "read_file", lambda *_: "valid-test-key")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd[-1])
        return SimpleNamespace(returncode=0, stdout=(
            '{"error":{"message":"Invalid API key"}}'
            "\n__NPCORE_HTTP_STATUS__:401"))

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="HTTP 401"):
        module.groq_chat([{"role": "user", "content": "проверка"}])
    assert calls == ["https://api.groq.com/openai/v1/chat/completions"]


def test_active_fallback_does_not_call_groq(ops, monkeypatch):
    module, *_ = ops
    module.ACTIVE_AI_PROVIDER = "openrouter"
    monkeypatch.setattr(module, "read_file", lambda *_: "test-key")
    urls = []

    def fake_run(cmd, **kwargs):
        urls.append(cmd[-1])
        return SimpleNamespace(returncode=0, stdout=(
            '{"choices":[{"message":{"role":"assistant","content":"OK"}}]}'
            "\n__NPCORE_HTTP_STATUS__:200"))

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module.groq_chat([{"role": "user", "content": "test"}])["content"] == "OK"
    assert urls == ["https://openrouter.ai/api/v1/chat/completions"]


def test_incident_uses_openrouter_when_groq_probe_reports_403(ops, monkeypatch):
    module, run, sent, reports, _ = ops
    used = []
    monkeypatch.setattr(module, "agent",
                        lambda *args: used.append(module.ACTIVE_AI_PROVIDER) or "ИИ-анализ работает")
    facts = {"groq": "403", "openrouter": "200", "ai_provider": "openrouter"}
    run("disk:high", facts=facts)
    run("disk:high", facts=facts)
    assert used == ["openrouter"]
    assert len(sent) == 1 and "ИИ-анализ работает" in sent[0]


def test_403_does_not_disconnect_healthy_telegram(ops, monkeypatch):
    module, *_ = ops
    actions = []
    monkeypatch.setattr(module, "act_vpn_repick", lambda *_: actions.append("repick"))
    module.original_first_aid([{"code": "groq:403"}], {}, [],
                              {"local_adguard": True, "telegram": "302"})
    assert actions == []


def test_manual_repick_rejected_if_telegram_healthy(ops, monkeypatch):
    module, *_ = ops
    module.CONFIRMED = {"groq:403"}
    monkeypatch.setattr(module.network_checks, "proxy_args",
                        lambda **kwargs: ([], True))
    monkeypatch.setattr(module.network_checks, "probe", lambda *args, **kwargs: {
        "groq": "403", "local_adguard": True, "telegram": "302"})
    monkeypatch.setattr(module, "sh", lambda *args, **kwargs:
                        pytest.fail("VPN command must not run"))
    result = module.act_vpn_repick({}, [])
    assert "Telegram работает" in result


def test_openrouter_key_is_redacted(ops):
    module, *_ = ops
    key = "sk-or-v1-" + "a" * 64
    assert key not in module.mask("Authorization: Bearer " + key)
    assert key not in module.mask("Error: " + key)


def test_no_available_provider_skips_agent_even_for_manual_audit(ops, monkeypatch):
    module, run, sent, reports, _ = ops
    monkeypatch.setattr(module, "agent", lambda *args:
                        pytest.fail("AI model must not run without a provider"))
    monkeypatch.setattr(module.sys, "argv", ["ai_ops.py", "--force"])
    run("svc:dashboard", facts={
        "groq": "000", "openrouter": "no-key", "ai_provider": "unavailable"
    })
    assert module.ACTIVE_AI_PROVIDER == "unavailable"
    assert len(reports) == 1
    assert "без ИИ-анализа" in reports[0][4]


def test_legacy_facts_without_key_skip_agent_and_keep_readonly(ops, monkeypatch):
    module, run, sent, reports, _ = ops
    monkeypatch.setattr(module, "agent", lambda *args:
                        pytest.fail("AI model must not run if Groq is down and fallback has no key"))
    monkeypatch.setattr(module.sys, "argv", ["ai_ops.py", "--force"])
    module.STATE_F.write_text('{"pending":["svc:dashboard"],"incident":{"sig":"svc:dashboard"}}')
    original = module.STATE_F.read_text()
    run("svc:dashboard", facts={"groq": "000"})
    assert module.ACTIVE_AI_PROVIDER == "unavailable"
    assert module.STATE_F.read_text() == original
    assert "без ИИ-анализа" in reports[0][4]
