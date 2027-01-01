from types import SimpleNamespace

import src.ai_router as ai_router_module
from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager


def test_ollama_request_uses_root_array_json_schema(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(kwargs["json"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"message": {"content": "[]"}},
        )

    monkeypatch.setattr(ai_router_module.requests, "post", fake_post)

    assert router._call_ollama_text("No concerts announced") == "[]"
    assert captured["format"] == ai_router_module.OLLAMA_EVENT_SCHEMA
    assert captured["format"]["type"] == "array"


def test_invalid_ollama_response_and_groq_fallback_failures_are_counted_once(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter(quota_manager=SimpleNamespace(can_use=lambda provider: True))
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: "{}")

    def fail_groq(prompt):
        router._diagnostics["last_groq_error"] = "GROQ_API_KEY is not configured"
        return None

    monkeypatch.setattr(router, "_call_groq_text", fail_groq)

    events, provider = router.extract_events_from_text("Band", "No tour dates here")

    diagnostics = router.get_diagnostics()
    assert (events, provider) == ([], None)
    assert diagnostics["attempts"] == 1
    assert diagnostics["provider_failures"] == 2
    assert diagnostics["provider_errors"] == {
        "ollama-qwen3-4b": 1,
        "groq-gpt-oss": 1,
    }
    assert diagnostics["last_error"].startswith(
        "ollama-qwen3-4b: invalid JSON response: {}"
    )
    assert diagnostics["last_errors"]["groq-gpt-oss"] == "GROQ_API_KEY is not configured"


def test_valid_empty_array_is_not_a_provider_failure(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    monkeypatch.setattr(router, "_call_ollama_text", lambda prompt: "[]")

    events, provider = router.extract_events_from_text("Band", "No announced concerts")

    diagnostics = router.get_diagnostics()
    assert events == []
    assert provider == "ollama-qwen3-4b"
    assert diagnostics["empty_responses"] == 1
    assert diagnostics["provider_failures"] == 0


def test_groq_http_failure_is_preserved_in_diagnostics(monkeypatch):
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    quota = QuotaManager({})
    monkeypatch.setattr(
        ai_router_module.requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=429,
            text='{"error":"rate limit"}',
            json=lambda: {},
        ),
    )
    router = FreeAIRouter(quota_manager=quota)

    assert router._call_groq_text("extract events") is None
    assert router.get_diagnostics()["last_groq_error"] == (
        'HTTP 429: {"error":"rate limit"}'
    )


def test_long_page_empty_result_gets_two_bounded_local_followup_passes(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    calls = []

    event = {
        "date_local": "2027-07-18",
        "time_local": None,
        "timezone": None,
        "venue": "Astra Kulturhaus",
        "venue_address": None,
        "city": "Berlin",
        "country_code": "DE",
        "status": "announced",
        "price_min": None,
        "price_max": None,
        "currency": None,
        "ticket_url": None,
        "confidence": 0.95,
        "raw_evidence": "Parannoul live in Berlin on July 18, 2027",
    }

    def fake_extract(prompt):
        calls.append(prompt)
        return "[]" if len(calls) == 1 else __import__("json").dumps([event])

    monkeypatch.setattr(router, "_call_ollama_text", fake_extract)
    raw_text = (
        "Unrelated biography and page navigation. " * 220
        + "\\n2027-07-18 — Berlin — Parannoul live at Astra Kulturhaus."
        + (" More unrelated page content. " * 220)
    )

    events, provider = router.extract_events_from_text("Parannoul", raw_text)

    assert len(calls) == 2  # initial compacted pass + first alternate window
    assert provider == "ollama-qwen3-4b"
    assert events[0]["city"] == "Berlin"
    diagnostics = router.get_diagnostics()
    assert diagnostics["followup_passes"] == 1
    assert diagnostics["followup_events_found"] == 1



def test_system_prompt_disambiguates_similar_artist_names():
    prompt = ai_router_module.SYSTEM_PROMPT

    assert "Westside Boogie y A Boogie wit da Hoodie son artistas diferentes" in prompt
    assert "raw_evidence debe reflejar la frase real" in prompt
