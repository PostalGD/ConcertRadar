from types import SimpleNamespace

import src.ai_router as ai_router_module
from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager


def test_groq_request_is_counted_before_http_call(monkeypatch):
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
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
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    state = {}
    quota = QuotaManager(state)
    state["quotas"]["daily_counts"]["groq"] = 80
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
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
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
    assert state["quotas"]["daily_counts"]["groq"] == 1

 

def test_groq_429_does_not_spend_quota_on_model_fallback(monkeypatch):
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    state = {}
    quota = QuotaManager(state)
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs["json"]["model"])
        return SimpleNamespace(status_code=429, json=lambda: {})

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    router = FreeAIRouter(quota_manager=quota)

    assert router._call_groq_text("extract events") is None
    assert calls == ["openai/gpt-oss-120b"]
    assert state["quotas"]["daily_counts"]["groq"] == 1


def test_groq_quota_is_persisted_before_network_request(monkeypatch):
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    state = {}
    quota = QuotaManager(state)
    persisted = []
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {"choices": [{"message": {"content": "[]"}}]},
        ),
    )
    router = FreeAIRouter(
        quota_manager=quota,
        persist_quota=lambda: persisted.append(state["quotas"]["daily_counts"]["groq"]),
    )

    assert router._call_groq_text("extract events") == "[]"
    assert persisted == [1]


def test_groq_completion_tokens_and_input_are_bounded(monkeypatch):
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    quota = QuotaManager({})
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(kwargs["json"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"choices": [{"message": {"content": "[]"}}]},
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    router = FreeAIRouter(quota_manager=quota)
    router._call_groq_text("x" * 10000)

    assert captured["max_completion_tokens"] == 400
    assert len(captured["messages"][1]["content"]) == ai_router_module.GROQ_MAX_INPUT_CHARS



def test_text_extraction_is_available_only_with_explicit_groq_free_key(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter(quota_manager=QuotaManager({}))
    assert router.text_extraction_available is True

    monkeypatch.delenv("GROQ_API_KEY")
    assert router.text_extraction_available is False


def test_text_extraction_uses_groq_even_while_paid_provider_hard_stop_remains(monkeypatch):
    # This test verifies the Groq fallback in isolation; do not let a locally
    # installed/reachable Ollama instance win the router priority cascade.
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "ZERO_COST_MODE", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter(quota_manager=QuotaManager({}))
    calls = []
    router._call_groq_text = lambda prompt: calls.append(prompt) or '[{"date_local":"2027-07-18","city":"Berlin"}]'

    events, provider = router.extract_events_from_text("Parannoul", "Tour date: Berlin 2027-07-18")
    assert provider == "groq-gpt-oss"
    assert events[0]["city"] == "Berlin"
    assert calls
    assert ai_router_module.ZERO_COST_MODE is True


def test_groq_exhausted_quota_disables_text_extraction_and_skips_wait(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    state = {}
    quota = QuotaManager(state)
    state["quotas"]["daily_counts"]["groq"] = 80
    router = FreeAIRouter(quota_manager=quota)
    import time
    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))
    router._last_groq_request_at = time.monotonic()
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("API must not be called")),
    )

    assert router.text_extraction_available is False
    assert router.extract_events_from_text("Band", "concert announcement") == ([], None)
    assert sleeps == []
