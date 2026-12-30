import src.ai_router as ai_router_module
from src.ai_router import FreeAIRouter, _select_relevant_text


def test_long_page_compaction_keeps_date_passages_near_the_end():
    raw = ("Generic artist biography and unrelated page navigation. " * 150)
    raw += "\n2027-11-18 — Tokyo — Official tour date — Tickets available."
    selected = _select_relevant_text(raw, 6000)

    assert len(selected) <= 6000
    assert "2027-11-18" in selected
    assert "Official tour date" in selected


def test_router_sends_relevant_tail_content_to_local_model(monkeypatch):
    monkeypatch.setattr(ai_router_module, "OLLAMA_ENABLED", True)
    router = FreeAIRouter()
    monkeypatch.setattr(router, "_ollama_available", lambda: True)
    captured = {}
    monkeypatch.setattr(
        router,
        "_call_ollama_text",
        lambda prompt: captured.update(prompt=prompt) or "[]",
    )
    raw = ("Unrelated page text. " * 500)
    raw += "\n2027-11-18 — Tokyo — Official tour date — Tickets available."

    router.extract_events_from_text("Band", raw)

    assert "2027-11-18" in captured["prompt"]
    assert "Official tour date" in captured["prompt"]
