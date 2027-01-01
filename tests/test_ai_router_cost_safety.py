import src.ai_router as ai_router_module
from src.quota_manager import QuotaManager
from src.ai_router import FreeAIRouter


def test_text_extraction_requires_configured_provider(monkeypatch):
    monkeypatch.setattr(ai_router_module, "ZERO_COST_MODE", False)
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "GEMINI_FREE_TIER_ENABLED", False)
    monkeypatch.delenv("GEMINI_FREE_TIER_ENABLED", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("MISTRAL_API_KEY", "present")
    monkeypatch.setenv("OPENROUTER_API_KEY", "present")
    monkeypatch.setenv("GEMINI_API_KEY", "present")

    assert FreeAIRouter(quota_manager=QuotaManager({})).text_extraction_available is False

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_FREE_TIER_ENABLED", "true")
    assert FreeAIRouter(quota_manager=QuotaManager({})).text_extraction_available is True


def test_zero_cost_mode_allows_groq_free_and_optional_local_ollama(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "ZERO_COST_MODE", True)
    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", True)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")

    # ZERO_COST_MODE remains the hard stop for paid-risk providers; Groq Free
    # is the sole explicit exception and is independently quota-gated.
    router = FreeAIRouter(quota_manager=QuotaManager({}))
    assert router.text_extraction_available is True
    assert router.extract_events_from_text("Band", "concert announcement") == ([], None)

    monkeypatch.setattr(ai_router_module, "GROQ_FREE_TIER_ENABLED", False)
    assert FreeAIRouter().text_extraction_available is False


def test_text_extraction_does_not_fall_through_to_paid_providers(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(ai_router_module, "ZERO_COST_MODE", False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = FreeAIRouter()
    calls = []

    monkeypatch.setattr(router, "_call_groq_text", lambda prompt: None)
    monkeypatch.setattr(router, "_call_mistral_text", lambda prompt: calls.append("mistral"))
    monkeypatch.setattr(router, "_call_openrouter_text", lambda prompt: calls.append("openrouter"))
    monkeypatch.setattr(router, "_call_cloudflare_text", lambda prompt: calls.append("cloudflare"))
    monkeypatch.setattr(router, "_call_gemini_text", lambda prompt: calls.append("gemini"))

    assert router.extract_events_from_text("Band", "concert announcement") == ([], None)
    assert calls == []
