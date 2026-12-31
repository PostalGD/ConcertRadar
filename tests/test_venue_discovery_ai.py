from types import SimpleNamespace

from src.sources import venues


class RecordingQuota:
    def __init__(self):
        self.checked = []

    def mark_checked(self, entity_id, source):
        self.checked.append((entity_id, source))


class FakeAI:
    def __init__(self, provider="gemini-flash-lite"):
        self.provider = provider
        self.calls = []

    def extract_events_from_text(self, **kwargs):
        self.calls.append(kwargs)
        return ([{
            "date_local": "2027-08-12",
            "city": "London",
            "country_code": "GB",
            "venue": "Roundhouse",
            "confidence": 0.96,
            "raw_evidence": "Band live at Roundhouse 12 August 2027",
        }], self.provider)


def _cfg():
    return {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "bands": [{
            "id": "band",
            "name": "The Long Faces",
            "aliases": [],
            "active": True,
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
        "venues": [{
            "id": "roundhouse-london",
            "name": "Roundhouse",
            "country": "GB",
            "city": "London",
            "url": "https://www.roundhouse.org.uk/whats-on/",
            "rss_url": None,
        }],
    }


def test_venue_agenda_uses_ai_when_artist_is_explicitly_present(monkeypatch):
    html = "<html><body>The Long Faces live at Roundhouse on 12 August 2027</body></html>"
    monkeypatch.setattr(venues, "_robots_status", lambda url: "allowed")
    monkeypatch.setattr(
        venues, "request_get",
        lambda *args, **kwargs: SimpleNamespace(status_code=200, text=html),
    )
    monkeypatch.setattr(venues, "_discover_feed_urls", lambda *args: [])
    ai = FakeAI()
    quota = RecordingQuota()

    events = venues.check_venues(_cfg(), {}, quota, ai_router=ai)

    assert len(events) == 1
    assert events[0]["source_type"] == "venue_ai"
    assert events[0]["band_id"] == "band"
    assert events[0]["date_local"] == "2027-08-12"
    assert len(ai.calls) == 1
    assert quota.checked == [("global_venues", "venue_check")]


def test_venue_ai_failure_does_not_cache_page(monkeypatch):
    html = "<html><body>The Long Faces live at Roundhouse on 12 August 2027</body></html>"
    monkeypatch.setattr(venues, "_robots_status", lambda url: "allowed")
    monkeypatch.setattr(
        venues, "request_get",
        lambda *args, **kwargs: SimpleNamespace(status_code=200, text=html),
    )
    monkeypatch.setattr(venues, "_discover_feed_urls", lambda *args: [])
    ai = FakeAI(provider=None)
    state = {}

    assert venues.check_venues(_cfg(), state, RecordingQuota(), ai_router=ai) == []
    assert "venue-jsonld:roundhouse-london:band" not in state["page_hashes"]
    assert state["_venues_scan_incomplete"] is True


def test_seed_venue_merge_preserves_user_entries_and_is_idempotent():
    from src.main import _merge_seed_venues

    runtime = {"venues": [{"id": "my-custom-venue", "name": "My venue", "url": "https://custom.example"}]}
    seed = {"venues": [
        {"id": "my-custom-venue", "name": "Seed version"},
        {"id": "roundhouse-london", "name": "Roundhouse", "url": "https://www.roundhouse.org.uk/whats-on/"},
    ]}

    assert _merge_seed_venues(runtime, seed) is True
    assert _merge_seed_venues(runtime, seed) is False
    assert runtime["venues"] == [
        {"id": "my-custom-venue", "name": "My venue", "url": "https://custom.example"},
        {"id": "roundhouse-london", "name": "Roundhouse", "url": "https://www.roundhouse.org.uk/whats-on/"},
    ]
