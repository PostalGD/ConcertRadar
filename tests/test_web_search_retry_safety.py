from types import SimpleNamespace

import src.sources.web_search_and_ids as search_sources


class DummyQuota:
    def __init__(self):
        self.usage = {}
        self.checked = []

    def can_use(self, service, amount=1):
        return self.usage.get(service, 0) + amount <= 1000

    def record_usage(self, service, amount=1):
        self.usage[service] = self.usage.get(service, 0) + amount

    def mark_checked(self, entity_id, source):
        self.checked.append((entity_id, source))


class FailedAI:
    def extract_events_from_text(self, **kwargs):
        return [], None


class EmptySuccessAI:
    def extract_events_from_text(self, **kwargs):
        return [], "ollama-qwen3-4b"


def test_tavily_does_not_advance_cadence_when_ai_extraction_fails(monkeypatch):
    monkeypatch.setenv("TAVILY_FREE_TIER_ENABLED", "true")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    captured = {}

    def fake_post(url, **kwargs):
        captured.update(url=url, headers=kwargs["headers"])
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"results": [{
                "title": "2027 tour dates announced",
                "url": "https://band.example/tour",
                "content": "Live dates and tickets",
            }]},
        )

    monkeypatch.setattr(search_sources.requests, "post", fake_post)
    quota = DummyQuota()

    events = search_sources.fetch_tavily_events(
        {"id": "band", "name": "Band"}, ["GLOBAL"], quota, FailedAI()
    )

    assert events == []
    assert captured["headers"] == {"Authorization": "Bearer test-key"}
    assert quota.usage["tavily"] == 1
    assert quota.checked == []


def test_tavily_successful_empty_search_advances_cadence(monkeypatch):
    monkeypatch.setenv("TAVILY_FREE_TIER_ENABLED", "true")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    monkeypatch.setattr(
        search_sources.requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(status_code=200, json=lambda: {"results": []}),
    )
    quota = DummyQuota()

    events = search_sources.fetch_tavily_events(
        {"id": "band", "name": "Band"}, ["GLOBAL"], quota, FailedAI()
    )

    assert events == []
    assert quota.checked == [("band", "tavily")]


def test_serpapi_refuses_paid_plan_before_search(monkeypatch):
    monkeypatch.setenv("SERPAPI_FREE_TIER_ENABLED", "true")
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "account_status": "Active",
                "plan_name": "Starter",
                "plan_monthly_price": 25,
                "total_searches_left": 1000,
            },
        )

    monkeypatch.setattr(search_sources.requests, "get", fake_get)
    quota = DummyQuota()

    events = search_sources.fetch_serpapi_events(
        {"id": "band", "name": "Band"}, ["GLOBAL"], quota, EmptySuccessAI()
    )

    assert events == []
    assert calls == ["https://serpapi.com/account.json"]
    assert quota.usage.get("serpapi", 0) == 0
    assert quota.checked == []


def test_serpapi_free_plan_search_is_not_acknowledged_on_ai_failure(monkeypatch):
    monkeypatch.setenv("SERPAPI_FREE_TIER_ENABLED", "true")
    monkeypatch.setenv("SERPAPI_API_KEY", "test-key")
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        if url.endswith("/account.json"):
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "account_status": "Active",
                    "plan_name": "Free",
                    "plan_monthly_price": 0,
                    "total_searches_left": 200,
                },
            )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"organic_results": [{
                "title": "2027 tour dates",
                "link": "https://band.example/tour",
                "snippet": "Live shows and tickets",
            }]},
        )

    monkeypatch.setattr(search_sources.requests, "get", fake_get)
    quota = DummyQuota()

    events = search_sources.fetch_serpapi_events(
        {"id": "band", "name": "Band"}, ["GLOBAL"], quota, FailedAI()
    )

    assert events == []
    assert calls == [
        "https://serpapi.com/account.json",
        "https://serpapi.com/search.json",
    ]
    assert quota.usage["serpapi"] == 1
    assert quota.checked == []
