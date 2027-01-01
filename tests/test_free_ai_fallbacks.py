from types import SimpleNamespace

import src.ai_router as ai_router_module
from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager


EVENT_JSON = '[{"date_local":"2027-07-18","city":"Berlin","confidence":0.95,"raw_evidence":"Tour date"}]'


def test_gemini_is_opt_in_and_counts_usage_before_request(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", True)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    state = {}
    quota = QuotaManager(state)
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(url=url, headers=kwargs["headers"], json=kwargs["json"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": EVENT_JSON}]},
            }]},
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    router = FreeAIRouter(quota_manager=quota)

    events, provider = router.extract_events_from_text("Band", "Tour date: Berlin")

    assert provider == "gemini-flash-lite"
    assert events[0]["city"] == "Berlin"
    assert "ollama-qwen3-4b" not in router.get_diagnostics()["provider_errors"]
    assert captured["headers"] == {"x-goog-api-key": "test-key"}
    assert captured["json"]["generationConfig"]["responseMimeType"] == "application/json"
    assert captured["json"]["generationConfig"]["responseJsonSchema"] == ai_router_module._gemini_response_schema()
    assert state["quotas"]["daily_counts"]["gemini"] == 1


def test_gemini_disabled_even_when_key_is_present(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    assert FreeAIRouter(quota_manager=QuotaManager({})).text_extraction_available is False


def test_ollama_empty_result_gets_one_gemini_second_opinion(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    quota = QuotaManager({})
    router = FreeAIRouter(quota_manager=quota)
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: "[]")
    monkeypatch.setattr(router, "_call_gemini_text", lambda prompt: EVENT_JSON)

    events, provider = router.extract_events_from_text("Band", "2027 Tour date: Berlin")

    assert provider == "gemini-flash-lite"
    assert events[0]["city"] == "Berlin"
    diagnostics = router.get_diagnostics()
    assert diagnostics["provider_readiness"]["gemini"] == {
        "enabled": True,
        "key_present": True,
        "quota_available": True,
        "cooldown_active": False,
        "selected": True,
    }
    assert diagnostics["provider_calls"] == {
        "ollama-qwen3-4b": 1,
        "gemini-flash-lite": 1,
    }


def test_ollama_empty_result_does_not_spend_groq_quota_without_cloud_second_opinion(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "CLOUDFLARE_FREE_TIER_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    router = FreeAIRouter(quota_manager=QuotaManager({}))
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: "[]")
    calls = []
    monkeypatch.setattr(router, "_call_groq_text", lambda prompt: calls.append(prompt) or EVENT_JSON)

    events, provider = router.extract_events_from_text("Band", "No confirmed concerts")

    assert events == []
    assert provider == "ollama-qwen3-4b"
    assert calls == []


def test_cloudflare_provider_uses_bounded_free_tier_request(monkeypatch):
    monkeypatch.setattr(ai_router_module, "CLOUDFLARE_FREE_TIER_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-token")
    state = {}
    quota = QuotaManager(state)
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(url=url, headers=kwargs["headers"], json=kwargs["json"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"result": {"response": EVENT_JSON}},
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    router = FreeAIRouter(quota_manager=quota)

    events, provider = router.extract_events_from_text("Band", "Tour date: Berlin")

    assert provider == "cloudflare-glm-4.7-flash"
    assert events[0]["city"] == "Berlin"
    assert "@cf/zai-org/glm-4.7-flash" in captured["url"]
    assert captured["json"]["max_completion_tokens"] == ai_router_module.CLOUDFLARE_MAX_COMPLETION_TOKENS
    assert captured["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert state["quotas"]["daily_counts"]["cloudflare"] == 1



def test_gemini_env_opt_in_is_read_at_call_time(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", False)
    monkeypatch.setenv("GEMINI_FREE_TIER_ENABLED", "true")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    quota = QuotaManager({})
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": EVENT_JSON}]},
            }]},
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    router = FreeAIRouter(quota_manager=quota)

    events, provider = router.extract_events_from_text("Band", "Tour date: Berlin")

    assert provider == "gemini-flash-lite"
    assert events[0]["city"] == "Berlin"
    assert captured["url"].endswith("/gemini-3.5-flash-lite:generateContent")



def test_gemini_schema_converts_nullable_types_to_supported_schema():
    schema = ai_router_module._gemini_response_schema()
    properties = schema["items"]["properties"]

    assert properties["time_local"]["type"] == "string"
    assert properties["time_local"]["nullable"] is True
    assert properties["price_min"]["type"] == "number"
    assert properties["price_min"]["nullable"] is True
    assert "additionalProperties" not in schema["items"]



def test_cloudflare_requires_explicit_opt_in_even_when_credentials_exist(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-token")
    monkeypatch.delenv("CLOUDFLARE_FREE_TIER_ENABLED", raising=False)
    assert ai_router_module._cloudflare_free_tier_enabled() is False

    monkeypatch.setenv("CLOUDFLARE_FREE_TIER_ENABLED", "true")
    assert ai_router_module._cloudflare_free_tier_enabled() is True

    monkeypatch.setenv("CLOUDFLARE_FREE_TIER_ENABLED", "false")
    assert ai_router_module._cloudflare_free_tier_enabled() is False


def test_groq_enable_flag_is_read_at_runtime(monkeypatch):
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", False)
    monkeypatch.setenv("GROQ_FREE_TIER_ENABLED", "true")
    assert ai_router_module._groq_free_tier_enabled() is True



def test_cloudflare_explicit_false_overrides_present_credentials(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-token")
    monkeypatch.setenv("CLOUDFLARE_FREE_TIER_ENABLED", "false")
    assert ai_router_module._cloudflare_free_tier_enabled() is False


def test_cloudflare_credentials_do_not_override_explicit_opt_in_requirement(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_FREE_TIER_ENABLED", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-token")
    assert ai_router_module._cloudflare_free_tier_enabled() is False



def test_cloudflare_extracts_openai_compatible_choices_content(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_FREE_TIER_ENABLED", "true")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-token")
    monkeypatch.setattr(ai_router_module, "CLOUDFLARE_MIN_REQUEST_INTERVAL_SECONDS", 0)
    captured = {}
    payload = {
        "success": True,
        "result": {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": EVENT_JSON,
                    "reasoning": "hidden reasoning should not be used as output",
                }
            }]
        },
    }

    def fake_post(url, **kwargs):
        captured.update(kwargs["json"])
        return SimpleNamespace(status_code=200, json=lambda: payload, text="")

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    router = FreeAIRouter(quota_manager=QuotaManager({}))
    result = router._call_cloudflare_text("extract event")

    assert result == EVENT_JSON
    assert captured["chat_template_kwargs"] == {"enable_thinking": False}
    assert router.get_diagnostics()["last_cloudflare_error"] is None



def test_empty_results_continue_through_selected_fallback_chain(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "CLOUDFLARE_FREE_TIER_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-test")
    monkeypatch.setenv("GROQ_API_KEY", "groq-test")
    monkeypatch.setattr(ai_router_module, "CLOUDFLARE_MIN_REQUEST_INTERVAL_SECONDS", 0)

    quota = QuotaManager({})
    router = FreeAIRouter(quota_manager=quota)
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: calls.append("ollama") or "[]")
    monkeypatch.setattr(router, "_call_gemini_text", lambda prompt: calls.append("gemini") or "[]")
    monkeypatch.setattr(router, "_call_cloudflare_text", lambda prompt: calls.append("cloudflare") or EVENT_JSON)
    monkeypatch.setattr(router, "_call_groq_text", lambda prompt: calls.append("groq") or EVENT_JSON)

    events, provider = router.extract_events_from_text("Band", "Confirmed tour date in Berlin")

    assert provider == "cloudflare-glm-4.7-flash"
    assert events[0]["city"] == "Berlin"
    assert calls == ["ollama", "gemini", "cloudflare"]
    assert router.get_diagnostics()["empty_result_fallbacks"] == 2
