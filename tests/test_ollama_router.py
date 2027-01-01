from types import SimpleNamespace

import src.ai_router as ai_router_module
from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager


def test_ollama_probe_detects_local_server(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    calls = []
    monkeypatch.setattr(
        ai_router_module.requests,
        "get",
        lambda url, **kwargs: calls.append((url, kwargs["timeout"])) or SimpleNamespace(status_code=200),
    )
    router = FreeAIRouter()

    assert router._ollama_available() is True
    assert router.text_extraction_available is True
    assert len(calls) == 1


def test_ollama_probe_fails_closed_and_caches_result(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    calls = []
    def fail(url, **kwargs):
        calls.append(url)
        raise ai_router_module.requests.ConnectionError("offline")
    monkeypatch.setattr(ai_router_module.requests, "get", fail)
    router = FreeAIRouter()

    assert router._ollama_available() is False
    assert router._ollama_available() is False
    assert calls == ["http://127.0.0.1:11434/api/tags"]


def test_ollama_request_uses_bounded_local_chat_api(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    captured = {}
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda url, **kwargs: captured.update(url=url, **kwargs) or SimpleNamespace(
            status_code=200,
            json=lambda: {"message": {"content": "[]"}},
        ),
    )

    assert router._call_ollama_text("x" * 10000) == "[]"
    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    assert captured["json"]["model"] == "qwen3.5:4b"
    assert captured["json"]["stream"] is False
    assert len(captured["json"]["messages"][1]["content"]) == ai_router_module.OLLAMA_MAX_INPUT_CHARS
    assert captured["json"]["options"]["num_predict"] == ai_router_module.OLLAMA_MAX_COMPLETION_TOKENS
    assert captured["json"]["options"]["num_ctx"] == ai_router_module.OLLAMA_CONTEXT_TOKENS
    assert captured["json"]["think"] is False
    assert captured["timeout"] == ai_router_module.OLLAMA_REQUEST_TIMEOUT_SECONDS


def test_ollama_is_used_when_groq_is_unavailable(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []
    monkeypatch.setattr(
        router,
        "_call_ollama_text",
        lambda prompt: calls.append(prompt) or '[{"date_local":"2027-07-18","city":"Berlin"}]',
    )

    events, provider = router.extract_events_from_text("Parannoul", "Tour date: Berlin 2027-07-18")

    assert provider == "ollama-qwen3-4b"
    assert events[0]["city"] == "Berlin"
    assert calls


def test_ollama_disabled_does_not_probe_localhost(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(
        ai_router_module.requests,
        "get",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not probe")),
    )
    assert FreeAIRouter().text_extraction_available is False

def test_groq_pacing_respects_free_tier_token_budget():
    # 6 RPM leaves room for the system prompt, 2,500-char input and 400-token output.
    assert ai_router_module.GROQ_MIN_REQUEST_INTERVAL_SECONDS == 10.0


def test_malformed_groq_json_falls_back_to_ollama(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter(quota_manager=SimpleNamespace(can_use=lambda _: True))
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []
    monkeypatch.setattr(router, "_call_groq_text", lambda prompt: "not valid json")
    monkeypatch.setattr(
        router,
        "_call_ollama_text",
        lambda prompt: calls.append(prompt) or '[{"date_local":"2027-07-18","city":"Berlin"}]',
    )

    events, provider = router.extract_events_from_text("Parannoul", "Tour date: Berlin")

    assert provider == "ollama-qwen3-4b"
    assert events[0]["city"] == "Berlin"
    assert calls


def test_ollama_failure_opens_short_circuit_cooldown(monkeypatch):
    import time

    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda *args, **kwargs: (_ for _ in ()).throw(ai_router_module.requests.Timeout("slow")),
    )

    assert router._call_ollama_text("concert announcement") is None
    assert router._ollama_cooldown_until > time.monotonic()


def test_malformed_ollama_json_falls_back_to_groq(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter(quota_manager=SimpleNamespace(can_use=lambda _: True))
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: "not valid json")
    monkeypatch.setattr(router, "_call_groq_text", lambda prompt: '[{"date_local":"2027-07-18","city":"Berlin"}]')

    events, provider = router.extract_events_from_text("Parannoul", "Tour date: Berlin")

    assert provider == "groq-gpt-oss"
    assert events[0]["city"] == "Berlin"



def test_ollama_is_preferred_when_both_free_providers_are_available(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter(quota_manager=SimpleNamespace(can_use=lambda _: True))
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []
    monkeypatch.setattr(
        router,
        "_call_ollama_text",
        lambda prompt: calls.append("ollama") or "[]",
    )
    monkeypatch.setattr(
        router,
        "_call_groq_text",
        lambda prompt: calls.append("groq") or "[]",
    )

    events, provider = router.extract_events_from_text("Band", "Concert announcement")

    assert events == []
    assert provider == "ollama-qwen3-4b"
    assert calls == ["ollama"]

def test_ai_router_tracks_valid_empty_and_event_responses(monkeypatch):
    from src.ai_router import FreeAIRouter

    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: "[]")

    events, provider = router.extract_events_from_text("Band", "tour dates")
    assert events == []
    assert provider == "ollama-qwen3-4b"
    diagnostics = router.get_diagnostics()
    assert diagnostics["attempts"] == 1
    assert diagnostics["empty_responses"] == 1
    assert diagnostics["providers"]["ollama-qwen3-4b"] == 1


def test_ai_router_tracks_unavailable_provider(monkeypatch):
    from src.ai_router import FreeAIRouter

    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: False)
    monkeypatch.setattr("src.ai_router.GROQ_FREE_TIER_ENABLED", False)

    events, provider = router.extract_events_from_text("Band", "tour dates")
    assert events == []
    assert provider is None
    assert router.get_diagnostics()["provider_failures"] == 1

def test_ollama_http_error_is_exposed_in_diagnostics(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=500, text="model runner failed"
        ),
    )

    assert router._call_ollama_text("concert announcement") is None
    assert "HTTP 500" in router.get_diagnostics()["last_ollama_error"]
    assert "model runner failed" in router.get_diagnostics()["last_ollama_error"]


def test_ai_router_reports_malformed_ollama_response(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", False)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: "not-json")

    events, provider = router.extract_events_from_text("Band", "concert announcement")

    assert events == []
    assert provider is None
    assert "invalid JSON response" in router.get_diagnostics()["last_error"]
    assert router.get_diagnostics()["provider_errors"]["ollama-qwen3-4b"] == 1




def test_ollama_retries_once_with_larger_budget_after_length(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "OLLAMA_MAX_COMPLETION_TOKENS", 4096)
    monkeypatch.setattr(ai_router_module, "OLLAMA_RETRY_COMPLETION_TOKENS", 8192)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs["json"]["options"]["num_predict"])
        if len(calls) == 1:
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "message": {"content": "", "thinking": "still reasoning"},
                    "done_reason": "length",
                    "eval_count": 4096,
                },
            )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "message": {"content": '[{"date_local":"2027-07-18","city":"Berlin"}]'},
                "done_reason": "stop",
                "eval_count": 5200,
            },
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    result = router._call_ollama_text("concert announcement")

    assert result == '[{"date_local":"2027-07-18","city":"Berlin"}]'
    assert calls == [4096, 8192]
    assert router.get_diagnostics()["ollama_retries"] == 1
    assert router.get_diagnostics()["ollama_attempts"] == 2


def test_ollama_does_not_retry_valid_empty_array(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs["json"]["options"]["num_predict"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "message": {"content": "[]"},
                "done_reason": "stop",
                "eval_count": 30,
            },
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)
    assert router._call_ollama_text("no events") == "[]"
    assert len(calls) == 1



def test_exhausted_groq_quota_is_not_added_to_provider_cascade(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter(quota_manager=SimpleNamespace(can_use=lambda provider: False))
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: calls.append("ollama") or None)
    monkeypatch.setattr(router, "_call_groq_text", lambda prompt: calls.append("groq") or None)

    events, provider = router.extract_events_from_text("Band", "concert announcement")

    assert events == []
    assert provider is None
    assert calls == ["ollama"]



def test_ollama_invalid_primary_response_uses_installed_fallback_model(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    router._ollama_installed_models = {"qwen3.5:4b", "qwen3:4b-instruct"}
    monkeypatch.setattr(ai_router_module, "_ollama_model", lambda: "qwen3.5:4b")
    calls = []

    def fake_post(url, **kwargs):
        model = kwargs["json"]["model"]
        calls.append(model)
        content = "not-json" if model == "qwen3.5:4b" else (
            '[{"date_local":"2027-07-18","city":"Berlin"}]'
        )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "message": {"content": content},
                "done_reason": "stop",
                "eval_count": 24,
            },
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)

    result = router._call_ollama_text("concert announcement")

    assert result == '[{"date_local":"2027-07-18","city":"Berlin"}]'
    assert calls == ["qwen3.5:4b", "qwen3:4b-instruct"]
    assert router.get_diagnostics()["ollama_model_used"] == "qwen3:4b-instruct"
    assert router.get_diagnostics()["ollama_model_fallbacks"] == 1

    # A successful fallback becomes the preferred model for the rest of the run.
    assert router._call_ollama_text("second concert announcement") == result
    assert calls == ["qwen3.5:4b", "qwen3:4b-instruct", "qwen3:4b-instruct"]


def test_ollama_does_not_attempt_uninstalled_fallback(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    router._ollama_installed_models = {"qwen3.5:4b"}
    monkeypatch.setattr(ai_router_module, "_ollama_model", lambda: "qwen3.5:4b")
    calls = []

    def fake_post(url, **kwargs):
        calls.append(kwargs["json"]["model"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "message": {"content": "not-json"},
                "done_reason": "stop",
            },
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)

    assert router._call_ollama_text("concert announcement") is None
    assert calls == ["qwen3.5:4b"]



def test_ollama_probe_caches_installed_model_names(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(
        ai_router_module.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {"models": [
                {"name": "qwen3.5:4b"},
                {"name": "qwen3:4b-instruct"},
            ]},
        ),
    )
    router = FreeAIRouter()

    assert router._ollama_available() is True
    assert router._ollama_installed_models == {"qwen3.5:4b", "qwen3:4b-instruct"}



def test_ollama_request_timeout_has_safe_default():
    assert ai_router_module.OLLAMA_REQUEST_TIMEOUT_SECONDS == 45.0



def test_ollama_readiness_diagnostics_refresh_after_successful_inference(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "CLOUDFLARE_FREE_TIER_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", False)
    router = FreeAIRouter(quota_manager=QuotaManager({}))
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    def successful_ollama(prompt):
        router._ollama_is_available = True
        return '[{"date_local":"2027-07-18","city":"Berlin","confidence":0.95,"raw_evidence":"Confirmed tour date in Berlin"}]'
    monkeypatch.setattr(router, "_call_ollama_text", successful_ollama)

    events, provider = router.extract_events_from_text("Band", "Confirmed tour date in Berlin")

    assert provider == "ollama-qwen3-4b"
    assert events[0]["city"] == "Berlin"
    readiness = router.get_diagnostics()["provider_readiness"]["ollama"]
    assert readiness["selected"] is True
    assert readiness["available"] is True
