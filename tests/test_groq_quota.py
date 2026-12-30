from types import SimpleNamespace

import src.ai_router as ai_router_module
from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager


def test_groq_request_is_counted_before_http_call(monkeypatch):
    monkeypatch.setattr(ai_router_module, "ZERO_COST_MODE", False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    state = {}
    quota = QuotaManager(state)
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs["json"]["model"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"choices": [{"message": {"content": "[]"}}]},
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    router = FreeAIRouter(quota_manager=quota)

    assert router._call_groq_text("extract events") == "[]"
    assert state["quotas"]["daily_counts"]["groq"] == 1
    assert calls == ["openai/gpt-oss-120b"]


def test_groq_does_not_call_api_after_internal_daily_limit(monkeypatch):
    monkeypatch.setattr(ai_router_module, "ZERO_COST_MODE", False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    state = {"quotas": {"daily_counts": {"groq": 80}}}
    quota = QuotaManager(state)
    calls = []
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda *args, **kwargs: calls.append("called"),
    )

    router = FreeAIRouter(quota_manager=quota)

    assert router._call_groq_text("extract events") is None
    assert calls == []
    assert state["quotas"]["daily_counts"]["groq"] == 80


def test_groq_failed_http_request_still_consumes_internal_quota(monkeypatch):
    monkeypatch.setattr(ai_router_module, "ZERO_COST_MODE", False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    state = {}
    quota = QuotaManager(state)
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(status_code=429, json=lambda: {}),
    )

    router = FreeAIRouter(quota_manager=quota)

    assert router._call_groq_text("extract events") is None
    assert state["quotas"]["daily_counts"]["groq"] == 2
