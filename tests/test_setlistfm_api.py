from types import SimpleNamespace

import src.sources.web_search_and_ids as search_module
from src.quota_manager import QuotaManager


def test_setlistfm_uses_musicbrainz_mbid_and_records_history(monkeypatch):
    monkeypatch.setenv("SETLISTFM_API_KEY", "test-token")
    captured = {}

    def fake_get(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"setlist": [{
                "eventDate": "18-07-2025",
                "venue": {
                    "name": "Arena",
                    "city": {"name": "Berlin", "country": {"code": "DE"}},
                },
                "tour": {"name": "Summer Tour"},
                "url": "https://www.setlist.fm/setlist/example",
            }]},
        )

    monkeypatch.setattr(search_module.requests, "get", fake_get)
    state = {}
    quota = QuotaManager(state)
    band = {"id": "band", "name": "Band", "external_ids": {"musicbrainz_mbid": "artist-mbid"}}

    changed = search_module.enrich_setlistfm_history(band, state, quota)

    assert changed is True
    assert captured["url"].endswith("/artist/artist-mbid/setlists")
    assert captured["headers"]["x-api-key"] == "test-token"
    assert captured["headers"]["Accept"] == "application/json"
    assert state["tour_history"]["band"][0]["date"] == "2025-07-18"
    assert state["tour_history"]["band"][0]["country_code"] == "DE"
    assert quota.get_summary()["daily"]["setlistfm"] == "1/50"
    assert quota.state["last_checked"]["band"]["setlistfm"]


def test_setlistfm_failed_response_does_not_mark_source_checked(monkeypatch):
    monkeypatch.setenv("SETLISTFM_API_KEY", "test-token")
    monkeypatch.setattr(
        search_module.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(status_code=503),
    )
    quota = QuotaManager({})
    band = {"id": "band", "external_ids": {"musicbrainz_mbid": "artist-mbid"}}

    assert search_module.enrich_setlistfm_history(band, {}, quota) is False
    assert "band" not in quota.state["last_checked"]
    assert quota.get_summary()["daily"]["setlistfm"] == "1/50"


def test_setlistfm_does_not_request_without_remaining_budget(monkeypatch):
    monkeypatch.setenv("SETLISTFM_API_KEY", "test-token")
    calls = []
    monkeypatch.setattr(
        search_module.requests,
        "get",
        lambda *args, **kwargs: calls.append(args) or SimpleNamespace(status_code=200, json=lambda: {}),
    )
    state = {"quotas": {"daily_counts": {"setlistfm": 50}}}
    quota = QuotaManager(state)
    band = {"id": "band", "external_ids": {"musicbrainz_mbid": "artist-mbid"}}

    assert search_module.enrich_setlistfm_history(band, {}, quota) is False
    assert calls == []
