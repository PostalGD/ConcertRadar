from types import SimpleNamespace

import src.sources.web_search_and_ids as search_module
from src.quota_manager import QuotaManager


def test_tinysearch_uses_current_tinyfish_api_contract(monkeypatch):
    monkeypatch.setenv("TINYFISH_API_KEY", "test-token")
    captured = {}

    def fake_get(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "results": [{
                    "title": "Band announces 2027 tour dates",
                    "url": "https://example.test/tour",
                    "snippet": "Confirmed live concert dates in Tokyo.",
                }]
            },
        )

    monkeypatch.setattr(search_module.requests, "get", fake_get)

    class DummyAI:
        def __init__(self):
            self.text = None

        def extract_events_from_text(self, **kwargs):
            self.text = kwargs["raw_text"]
            return [], "test-provider"

    state = {}
    quota = QuotaManager(state)
    ai = DummyAI()
    band = {"id": "band", "name": "Band"}

    events = search_module.fetch_tinysearch_events(
        band, ["GLOBAL"], quota, ai
    )

    assert events == []
    assert captured["url"] == "https://api.search.tinyfish.ai"
    assert captured["headers"] == {"X-API-Key": "test-token"}
    assert captured["params"]["query"].startswith('"Band"')
    assert captured["params"]["location"]
    assert captured["params"]["language"]
    assert "Confirmed live concert dates in Tokyo." in ai.text
    assert quota.get_summary()["daily"]["tinyfetch"] == "1/900"
    assert quota.state["last_checked"]["band"]["tinysearch"]
