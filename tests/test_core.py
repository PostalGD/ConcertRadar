from src.utils import deduplicate_and_merge_events, make_event_key
from src.quota_manager import QuotaManager


def event(**overrides):
    base = {
        "event_key": make_event_key("band", "2027-06-10", "Madrid"),
        "band_id": "band", "band_name": "Band", "date_local": "2027-06-10",
        "city": "Madrid", "venue": None, "status": "announced", "notified": False,
    }
    base.update(overrides)
    return base


def test_merge_updates_status_and_details_without_duplicate():
    old = event()
    incoming = event(status="cancelled", venue="Sala A", ticket_url="https://tickets.example")
    merged, new = deduplicate_and_merge_events([old], [incoming])
    assert len(merged) == 1
    assert new == []
    assert merged[0]["status"] == "cancelled"
    assert merged[0]["venue"] == "Sala A"
    assert merged[0]["ticket_url"] == "https://tickets.example"


def test_legacy_event_key_is_migrated_when_venue_becomes_known():
    old = event()
    incoming = event(venue="Sala A")
    merged, _ = deduplicate_and_merge_events([old], [incoming])
    assert len(merged) == 1
    assert merged[0]["event_key"].endswith("|sala a")


def test_cancelled_status_is_not_downgraded_by_stale_announcement():
    old = event(status="cancelled")
    incoming = event(status="announced")
    merged, _ = deduplicate_and_merge_events([old], [incoming])
    assert merged[0]["status"] == "cancelled"


def test_unknown_quota_service_fails_closed():
    manager = QuotaManager({})
    assert manager.can_use("unregistered_provider") is False


def test_musicbrainz_lookup_is_due_again_after_seven_days():
    from datetime import datetime, timedelta, timezone

    state = {
        "last_checked": {
            "band": {
                "musicbrainz_mbid": (datetime.now(timezone.utc) - timedelta(hours=167)).strftime("%Y-%m-%dT%H:%M:%SZ")
            }
        }
    }
    manager = QuotaManager(state)

    assert manager.is_due_for_check("band", "musicbrainz_mbid", 168) is False

    state["last_checked"]["band"]["musicbrainz_mbid"] = (datetime.now(timezone.utc) - timedelta(hours=169)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert manager.is_due_for_check("band", "musicbrainz_mbid", 168) is True


def test_musicbrainz_lookup_is_due_when_never_attempted():
    manager = QuotaManager({})
    assert manager.is_due_for_check("new-band", "musicbrainz_mbid", 168) is True


def test_rss_extracts_explicit_structured_event_without_ai(monkeypatch):
    from src.sources import rss_feeds

    entry = {
        "title": "Band announces concert tour",
        "summary": "Live dates and tickets",
        "link": "https://example.test/event",
        "event_date": "2027-06-10",
        "event_city": "Berlin",
        "event_country": "DE",
        "event_venue": "Columbiahalle",
        "event_time": "20:30",
    }
    monkeypatch.setattr(rss_feeds, "parse_feed_url", lambda url: type("Feed", (), {"entries": [entry]})())

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    state = {}
    events = rss_feeds._process_rss_url(
        "https://example.test/feed",
        {"id": "band", "name": "Band"},
        ["EUROPE"],
        state,
        DisabledAI(),
    )

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-06-10"
    assert events[0]["city"] == "Berlin"
    assert events[0]["country_code"] == "DE"
    assert events[0]["venue"] == "Columbiahalle"
    assert events[0]["time_local"] == "20:30"
    assert events[0]["source_type"] == "rss"
    assert state["page_hashes"]


def test_rss_does_not_use_article_publication_date_as_event_date(monkeypatch):
    from src.sources import rss_feeds

    entry = {
        "title": "Band announces concert tour",
        "summary": "Live dates and tickets",
        "link": "https://example.test/article",
        "published": "2027-06-01",
        "city": "Berlin",
    }
    monkeypatch.setattr(rss_feeds, "parse_feed_url", lambda url: type("Feed", (), {"entries": [entry]})())

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    state = {}
    events = rss_feeds._process_rss_url(
        "https://example.test/feed",
        {"id": "band", "name": "Band"},
        ["GLOBAL"],
        state,
        DisabledAI(),
    )

    assert events == []
    assert state.get("page_hashes", {}) == {}


def test_rss_accepts_explicit_event_fields_without_tour_keywords(monkeypatch):
    from src.sources import rss_feeds

    entry = {
        "title": "Summer programme",
        "summary": "An announcement from the venue",
        "link": "https://example.test/structured-event",
        "event_date": "2027-07-14",
        "event_city": "Osaka",
        "event_country": "JP",
    }
    monkeypatch.setattr(
        rss_feeds,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [entry]})(),
    )

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    state = {}
    events = rss_feeds._process_rss_url(
        "https://example.test/feed",
        {"id": "band", "name": "Band"},
        ["GLOBAL"],
        state,
        DisabledAI(),
    )

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-07-14"
    assert events[0]["city"] == "Osaka"
    assert events[0]["country_code"] == "JP"
    assert state["page_hashes"]


def test_fetch_rss_events_supports_multiple_configured_feeds_and_deduplicates(monkeypatch):
    from src.sources import rss_feeds

    called = []

    def fake_process(url, band, watch_regions, state, ai_router, feed=None):
        called.append(url)
        return []

    monkeypatch.setattr(rss_feeds, "_process_rss_url", fake_process)
    # The downloader now runs concurrently before deterministic processing.
    # Stub the network boundary as well as the processor to keep this a unit test.
    monkeypatch.setattr(
        rss_feeds,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": []})(),
    )

    class DummyQuota:
        checked = []

        def mark_checked(self, band_id, source):
            self.checked.append((band_id, source))

    quota = DummyQuota()
    band = {
        "id": "band",
        "name": "Band",
        "sources": {
            "google_alerts_rss": "https://example.test/alerts",
            "rss_feeds": [
                "https://example.test/venue",
                "https://example.test/festival",
                "https://example.test/venue",
                "",
                None,
                42,
            ],
            "google_news_query": '"Band" concert',
        },
    }

    class AvailableAI:
        text_extraction_available = True

    events = rss_feeds.fetch_rss_events(
        band,
        ["GLOBAL"],
        {},
        quota,
        AvailableAI(),
    )

    assert events == []
    assert called == [
        "https://example.test/alerts",
        "https://example.test/venue",
        "https://example.test/festival",
        rss_feeds._google_news_locale_for_band("band") and (
            "https://news.google.com/rss/search?q=%22Band%22+concert&hl="
            + rss_feeds._google_news_locale_for_band("band")[0]
            + "&gl=" + rss_feeds._google_news_locale_for_band("band")[1]
            + "&ceid=" + rss_feeds._google_news_locale_for_band("band")[1]
            + ":" + rss_feeds._google_news_locale_for_band("band")[0]
        ),
    ]
    assert quota.checked == [("band", "rss")]


def test_promoter_rss_extracts_structured_event_without_ai(monkeypatch):
    from src.sources import promoters

    entry = {
        "title": "Band live at the venue",
        "summary": "Summer programme",
        "link": "https://example.test/promoter-event",
        "event_date": "2027-08-21",
        "event_city": "Santander",
        "event_country": "ES",
        "event_venue": "Escenario Santander",
        "event_time": "21:00",
    }
    monkeypatch.setattr(
        promoters,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [entry]})(),
    )

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def mark_checked(self, band_id, source):
            pass

    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "local-promoter",
            "name": "Local Promoter",
            "country": "ES",
            "rss_url": "https://example.test/feed",
            "url": None,
        }],
        "bands": [{
            "id": "band",
            "name": "Band",
            "aliases": [],
            "active": True,
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
    }

    state = {}
    events = promoters.check_promoters_and_festivals(
        config, state, DummyQuota(), DisabledAI()
    )

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-08-21"
    assert events[0]["city"] == "Santander"
    assert events[0]["country_code"] == "ES"
    assert events[0]["venue"] == "Escenario Santander"
    assert events[0]["time_local"] == "21:00"
    assert events[0]["source_type"] == "promoter_rss"

    # A successfully parsed item is not downloaded/processed again next run.
    second_run = promoters.check_promoters_and_festivals(
        config, state, DummyQuota(), DisabledAI()
    )
    assert second_run == []


def test_promoter_without_configured_endpoint_does_not_duplicate_global_news_scan(monkeypatch):
    from src.sources import promoters

    calls = []
    monkeypatch.setattr(promoters, "parse_feed_url", lambda url: calls.append(url))

    class DisabledAI:
        text_extraction_available = True

        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def mark_checked(self, entity_id, source):
            pass

    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "global-promoter", "name": "Global Promoter",
            "country": "US", "url": None, "rss_url": None,
        }],
        "bands": [{
            "id": "band", "name": "Band", "active": True,
            "aliases": [], "exclude_keywords": [], "watch_regions": ["GLOBAL"],
        }],
    }

    events = promoters.check_promoters_and_festivals(
        config, {}, DummyQuota(), DisabledAI()
    )

    assert events == []
    assert calls == []


def test_promoter_site_is_retried_when_ai_extraction_is_unavailable(monkeypatch):
    from src.sources import promoters

    class Response:
        status_code = 200
        text = "<html><body>Band announces concert tour dates</body></html>"

    monkeypatch.setattr(promoters, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(promoters, "request_get", lambda *args, **kwargs: Response())

    class DummyQuota:
        def mark_checked(self, band_id, source):
            pass

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    class AvailableAI:
        def extract_events_from_text(self, **kwargs):
            return [], "test-provider"

    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "site-promoter",
            "name": "Site Promoter",
            "url": "https://example.test",
            "rss_url": None,
        }],
        "bands": [{
            "id": "band",
            "name": "Band",
            "aliases": [],
            "active": True,
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
    }
    state = {}

    promoters.check_promoters_and_festivals(config, state, DummyQuota(), DisabledAI())
    assert "promoter:site-promoter:https://example.test" not in state.get("page_hashes", {})

    promoters.check_promoters_and_festivals(config, state, DummyQuota(), AvailableAI())
    assert "promoter:site-promoter:https://example.test" in state["page_hashes"]


def test_promoter_rss_hashes_are_isolated_per_band(monkeypatch):
    from src.sources import promoters

    entry = {
        "title": "Band One and Band Two announce concert dates",
        "summary": "Summer live programme",
        "link": "https://example.test/shared-event",
        "event_date": "2027-09-12",
        "event_city": "Madrid",
        "event_country": "ES",
    }
    monkeypatch.setattr(
        promoters,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [entry]})(),
    )

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def mark_checked(self, band_id, source):
            pass

    bands = [
        {"id": "one", "name": "Band One", "aliases": [], "active": True,
         "exclude_keywords": [], "watch_regions": ["GLOBAL"]},
        {"id": "two", "name": "Band Two", "aliases": [], "active": True,
         "exclude_keywords": [], "watch_regions": ["GLOBAL"]},
    ]
    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "shared-promoter", "name": "Shared Promoter",
            "country": "ES", "rss_url": "https://example.test/feed", "url": None,
        }],
        "bands": bands,
    }
    state = {}

    events = promoters.check_promoters_and_festivals(
        config, state, DummyQuota(), DisabledAI()
    )

    assert {item["band_id"] for item in events} == {"one", "two"}
    hashes = state["page_hashes"]
    assert any(key.startswith("promoter-rss:shared-promoter:one:") for key in hashes)
    assert any(key.startswith("promoter-rss:shared-promoter:two:") for key in hashes)


def test_promoter_rss_reprocesses_changed_content_at_same_url(monkeypatch):
    from src.sources import promoters

    entry = {
        "title": "Band live at the venue",
        "summary": "First announcement",
        "link": "https://example.test/same-event",
        "event_date": "2027-09-12",
        "event_city": "Madrid",
        "event_country": "ES",
    }
    monkeypatch.setattr(
        promoters,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [entry]})(),
    )

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def mark_checked(self, band_id, source):
            pass

    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "content-promoter", "name": "Content Promoter",
            "country": "ES", "rss_url": "https://example.test/feed", "url": None,
        }],
        "bands": [{
            "id": "band", "name": "Band", "aliases": [], "active": True,
            "exclude_keywords": [], "watch_regions": ["GLOBAL"],
        }],
    }
    state = {}
    first = promoters.check_promoters_and_festivals(
        config, state, DummyQuota(), DisabledAI()
    )
    assert len(first) == 1

    entry["summary"] = "Updated announcement with new ticket information"
    entry["event_date"] = "2027-09-13"
    second = promoters.check_promoters_and_festivals(
        config, state, DummyQuota(), DisabledAI()
    )

    assert len(second) == 1
    assert second[0]["date_local"] == "2027-09-13"


def test_rss_reprocesses_changed_content_at_same_url(monkeypatch):
    from src.sources import rss_feeds

    entry = {
        "title": "Band live announcement",
        "summary": "First date announcement",
        "link": "https://example.test/stable-link",
        "event_date": "2027-10-04",
        "event_city": "Paris",
        "event_country": "FR",
    }
    monkeypatch.setattr(
        rss_feeds,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [entry]})(),
    )

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    state = {}
    band = {"id": "band", "name": "Band", "exclude_keywords": []}
    first = rss_feeds._process_rss_url(
        "https://example.test/feed", band, ["GLOBAL"], state, DisabledAI()
    )
    assert len(first) == 1
    assert first[0]["date_local"] == "2027-10-04"

    entry["summary"] = "Updated date and ticket announcement"
    entry["event_date"] = "2027-10-05"
    second = rss_feeds._process_rss_url(
        "https://example.test/feed", band, ["GLOBAL"], state, DisabledAI()
    )

    assert len(second) == 1
    assert second[0]["date_local"] == "2027-10-05"


def test_rss_without_ai_only_marks_individually_parsed_entries(monkeypatch):
    from src.sources import rss_feeds

    structured = {
        "title": "Band announces concert in Berlin",
        "summary": "Confirmed live date",
        "link": "https://example.test/berlin",
        "event_date": "2027-11-02",
        "event_city": "Berlin",
        "event_country": "DE",
    }
    unstructured = {
        "title": "Band announces concert tour dates",
        "summary": "More cities to be announced",
        "link": "https://example.test/tour",
    }
    monkeypatch.setattr(
        rss_feeds,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [structured, unstructured]})(),
    )

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

    state = {}
    band = {"id": "band", "name": "Band", "exclude_keywords": []}
    first = rss_feeds._process_rss_url(
        "https://example.test/feed", band, ["GLOBAL"], state, DisabledAI()
    )

    assert len(first) == 1
    assert len(state["page_hashes"]) == 1
    assert rss_feeds._rss_entry_hash(
        "band", structured, structured["link"]
    ) in state["page_hashes"]
    assert rss_feeds._rss_entry_hash(
        "band", unstructured, unstructured["link"]
    ) not in state["page_hashes"]

    class AvailableAI:
        def __init__(self):
            self.raw_text = None

        def extract_events_from_text(self, **kwargs):
            self.raw_text = kwargs["raw_text"]
            return [], "test-provider"

    ai = AvailableAI()
    second = rss_feeds._process_rss_url(
        "https://example.test/feed", band, ["GLOBAL"], state, ai
    )

    assert second == []
    assert "Band announces concert tour dates" in ai.raw_text
    assert "Band announces concert in Berlin" not in ai.raw_text
    assert len(state["page_hashes"]) == 2

def test_promoter_structured_event_normalizes_and_preserves_explicit_fields():
    from src.sources.promoters import _extract_structured_promoter_event

    event = _extract_structured_promoter_event(
        {
            "event_date": "2027-12-03",
            "event_city": "  Tokyo  ",
            "event_country": "jp",
            "event_venue": "Zepp Shinjuku",
            "event_time": "19:30",
            "ticket_url": "https://tickets.example/tokyo",
        },
        {"id": "band", "name": "Band"},
        {"id": "prom", "name": "Promoter", "country": "ES"},
        "https://promoter.example/item",
        "Band live in Tokyo",
        ["GLOBAL"],
    )

    assert event is not None
    assert event["date_local"] == "2027-12-03"
    assert event["city"] == "Tokyo"
    assert event["country_code"] == "JP"
    assert event["venue"] == "Zepp Shinjuku"
    assert event["time_local"] == "19:30"
    assert event["ticket_url"] == "https://tickets.example/tokyo"
    assert event["source_type"] == "promoter_rss"


def test_promoter_structured_event_rejects_invalid_date():
    from src.sources.promoters import _extract_structured_promoter_event

    event = _extract_structured_promoter_event(
        {"event_date": "2027-02-30", "event_city": "Madrid"},
        {"id": "band", "name": "Band"},
        {"id": "prom", "name": "Promoter"},
        "https://promoter.example/item",
        "Band concert",
        ["GLOBAL"],
    )

    assert event is None


def test_promoter_structured_event_rejects_blank_city():
    from src.sources.promoters import _extract_structured_promoter_event

    event = _extract_structured_promoter_event(
        {"event_date": "2027-12-03", "event_city": "   "},
        {"id": "band", "name": "Band"},
        {"id": "prom", "name": "Promoter"},
        "https://promoter.example/item",
        "Band concert",
        ["GLOBAL"],
    )

    assert event is None


def test_promoter_structured_event_rejects_out_of_region_country():
    from src.sources.promoters import _extract_structured_promoter_event

    event = _extract_structured_promoter_event(
        {"event_date": "2027-12-03", "event_city": "Tokyo", "event_country": "JP"},
        {"id": "band", "name": "Band"},
        {"id": "prom", "name": "Promoter", "country": "ES"},
        "https://promoter.example/item",
        "Band concert",
        ["EUROPE"],
    )

    assert event is None


def test_promoter_structured_event_discards_malformed_country_code():
    from src.sources.promoters import _extract_structured_promoter_event

    event = _extract_structured_promoter_event(
        {"event_date": "2027-12-03", "event_city": "Madrid", "event_country": "ESP"},
        {"id": "band", "name": "Band"},
        {"id": "prom", "name": "Promoter"},
        "https://promoter.example/item",
        "Band concert",
        ["GLOBAL"],
    )

    assert event is not None
    assert event["country_code"] is None



def test_promoter_jsonld_extracts_only_events_with_explicit_band_performer():
    from src.sources.promoters import _extract_promoter_jsonld_events

    html = """
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "MusicEvent",
      "name": "Summer concert",
      "startDate": "2027-07-18T20:00:00+02:00",
      "performer": {"@type": "MusicGroup", "name": "Tracked Band"},
      "location": {
        "@type": "Place",
        "name": "Sala Example",
        "address": {
          "@type": "PostalAddress",
          "addressLocality": "Madrid",
          "addressCountry": "ES"
        }
      },
      "offers": {"url": "https://tickets.example/show"}
    }
    </script>
    <script type="application/ld+json">
    {
      "@type": "MusicEvent",
      "name": "Another artist",
      "startDate": "2027-07-19",
      "performer": {"name": "Unrelated Band"},
      "location": {"name": "Other venue", "address": {"addressLocality": "Paris", "addressCountry": "FR"}}
    }
    </script>
    """

    events = _extract_promoter_jsonld_events(
        html,
        {"id": "tracked", "name": "Tracked Band", "aliases": [], "exclude_keywords": []},
        {"id": "promoter", "name": "Example Promoter"},
        "https://promoter.example/events",
        ["GLOBAL"],
    )

    assert len(events) == 1
    assert events[0]["band_id"] == "tracked"
    assert events[0]["date_local"] == "2027-07-18"
    assert events[0]["city"] == "Madrid"
    assert events[0]["country_code"] == "ES"
    assert events[0]["venue"] == "Sala Example"
    assert events[0]["ticket_url"] == "https://tickets.example/show"
    assert events[0]["source_type"] == "promoter_jsonld"


def test_promoter_jsonld_accepts_band_alias_and_rejects_out_of_region():
    from src.sources.promoters import _extract_promoter_jsonld_events

    html = """
    <script type="application/ld+json">
    {
      "@type": "MusicEvent",
      "name": "Live show",
      "startDate": "2027-08-02",
      "performer": {"name": "Former Name"},
      "location": {"address": {"addressLocality": "Tokyo", "addressCountry": "JP"}}
    }
    </script>
    """

    events = _extract_promoter_jsonld_events(
        html,
        {"id": "tracked", "name": "Tracked Band", "aliases": ["Former Name"], "exclude_keywords": []},
        {"id": "promoter", "name": "Example Promoter"},
        "https://promoter.example/events",
        ["EUROPE"],
    )

    assert events == []


def test_promoter_site_uses_jsonld_without_ai_provider(monkeypatch):
    from src.sources import promoters

    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@type": "MusicEvent",
      "name": "Tracked Band live",
      "startDate": "2027-10-11T19:30:00+02:00",
      "performer": {"name": "Tracked Band"},
      "location": {
        "name": "Sala Example",
        "address": {"addressLocality": "Barcelona", "addressCountry": "ES"}
      }
    }
    </script>
    </head><body><h1>Upcoming concerts</h1></body></html>
    """

    class Response:
        status_code = 200
        text = html

    monkeypatch.setattr(promoters, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(promoters, "request_get", lambda *args, **kwargs: Response())

    class DisabledAI:
        text_extraction_available = False

        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def mark_checked(self, entity_id, source):
            pass

    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "jsonld-promoter",
            "name": "JSON-LD Promoter",
            "url": "https://promoter.example/events",
            "rss_url": None,
        }],
        "bands": [{
            "id": "tracked",
            "name": "Tracked Band",
            "aliases": [],
            "active": True,
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
    }
    state = {}

    events = promoters.check_promoters_and_festivals(
        config, state, DummyQuota(), DisabledAI()
    )

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-10-11"
    assert events[0]["time_local"] == "19:30"
    assert events[0]["city"] == "Barcelona"
    assert events[0]["country_code"] == "ES"
    assert events[0]["source_type"] == "promoter_jsonld"
    assert "promoter:jsonld-promoter:https://promoter.example/events" in state["page_hashes"]


def test_runtime_paths_are_separated_from_versioned_seed_config():
    from src import main

    assert main.BANDS_SEED_PATH == main.BASE_DIR / "config" / "bands.json"
    assert main.BANDS_PATH == main.RUNTIME_DATA_DIR / "bands.json"
    assert main.STATE_PATH.parent == main.RUNTIME_DATA_DIR
    assert main.EVENTS_PATH.parent == main.RUNTIME_DATA_DIR
    assert main.RUNTIME_DATA_DIR == main.BASE_DIR / "data" / "runtime"

def test_promoter_discovers_only_explicit_rss_and_atom_alternate_links():
    from src.sources.promoters import _discover_feed_urls

    html = """
    <html><head>
      <link rel="alternate" type="application/rss+xml; charset=utf-8" href="/news/feed.xml">
      <link rel="alternate" type="application/atom+xml" href="https://feeds.example/events.atom">
      <link rel="alternate" type="text/html" href="/not-a-feed">
      <link rel="stylesheet" type="application/rss+xml" href="/not-alternate.xml">
      <link rel="alternate" type="application/rss+xml" href="javascript:alert(1)">
      <link rel="alternate" type="application/rss+xml" href="/news/feed.xml">
    </head></html>
    """

    assert _discover_feed_urls(html, "https://promoter.example/events") == [
        "https://promoter.example/news/feed.xml",
        "https://feeds.example/events.atom",
    ]


def test_promoter_feed_discovery_rejects_non_http_urls():
    from src.sources.promoters import _discover_feed_urls

    html = '<link rel="alternate" type="application/rss+xml" href="//">'
    assert _discover_feed_urls(html, "https://promoter.example") == []


def test_promoter_site_discovers_and_ingests_advertised_rss_feed(monkeypatch):
    from src.sources import promoters

    class PageResponse:
        status_code = 200
        text = '''
        <html><head>
          <link rel="alternate" type="application/rss+xml" href="/feeds/events.xml">
        </head><body>Official promoter events</body></html>
        '''

    entry = {
        "title": "Parannoul live in Berlin",
        "summary": "Summer programme",
        "link": "https://promoter.example/events/parannoul-berlin",
        "event_date": "2027-07-18",
        "event_city": "Berlin",
        "event_country": "DE",
        "event_venue": "Festsaal Kreuzberg",
    }
    feed_urls = []

    monkeypatch.setattr(promoters, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(
        promoters,
        "request_get",
        lambda *args, **kwargs: PageResponse(),
    )

    def fake_parse(url):
        feed_urls.append(url)
        return type("Feed", (), {"entries": [entry]})()

    monkeypatch.setattr(promoters, "parse_feed_url", fake_parse)

    class DisabledAI:
        text_extraction_available = False

        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def mark_checked(self, entity_id, source):
            pass

    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "promoter",
            "name": "Promoter",
            "country": "DE",
            "url": "https://promoter.example",
            "rss_url": None,
        }],
        "bands": [{
            "id": "parannoul",
            "name": "Parannoul",
            "aliases": [],
            "active": True,
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
    }
    state = {}

    events = promoters.check_promoters_and_festivals(
        config, state, DummyQuota(), DisabledAI()
    )

    assert feed_urls == ["https://promoter.example/feeds/events.xml"]
    assert len(events) == 1
    assert events[0]["band_id"] == "parannoul"
    assert events[0]["date_local"] == "2027-07-18"
    assert events[0]["city"] == "Berlin"
    assert events[0]["venue"] == "Festsaal Kreuzberg"
    assert events[0]["source_type"] == "promoter_discovered_rss"
    assert any(key.startswith("promoter-discovered-rss:") for key in state["page_hashes"])


def test_source_is_due_force_bypasses_cooldown_without_mutating_quota():
    from src.main import _source_is_due

    class CoolingQuota:
        def is_due_for_check(self, entity_id, source, interval_hours):
            return False

    quota = CoolingQuota()
    assert _source_is_due(quota, "band", "rss", 24, force=False) is False
    assert _source_is_due(quota, "band", "rss", 24, force=True) is True



def test_google_news_locale_rotation_covers_seven_regions_deterministically():
    from src.sources.rss_feeds import GOOGLE_NEWS_LOCALES, _google_news_locale_for_band

    selected = {
        _google_news_locale_for_band("band", day_number=day)
        for day in range(7)
    }
    assert selected == set(GOOGLE_NEWS_LOCALES)
    assert _google_news_locale_for_band("band", day_number=42) == _google_news_locale_for_band(
        "band", day_number=42
    )
    assert _google_news_locale_for_band("band-a", day_number=42) != _google_news_locale_for_band(
        "band-b", day_number=42
    )



def test_tour_keyword_detection_supports_non_english_announcements():
    from src.utils import has_tour_keywords

    assert has_tour_keywords("Die Band kündigt ein Konzert in Berlin an")
    assert has_tour_keywords("東京公演の日程が発表されました")
    assert has_tour_keywords("월드 투어 일정 공개")
    assert has_tour_keywords("Annonce de tournée européenne")



def test_rss_downloads_configured_feeds_concurrently(monkeypatch):
    from threading import Barrier, Lock
    from src.sources import rss_feeds

    barrier = Barrier(2, timeout=2)
    lock = Lock()
    completed = []

    def fake_parse(url):
        barrier.wait()
        with lock:
            completed.append(url)
        return type("Feed", (), {"entries": []})()

    monkeypatch.setattr(rss_feeds, "parse_feed_url", fake_parse)

    class DisabledAI:
        text_extraction_available = False

        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def __init__(self):
            self.checked = []

        def mark_checked(self, entity_id, source):
            self.checked.append((entity_id, source))

    band = {
        "id": "band",
        "name": "Band",
        "sources": {
            "rss_feeds": [
                "https://one.example/feed.xml",
                "https://two.example/feed.xml",
            ]
        },
    }
    quota = DummyQuota()
    events = rss_feeds.fetch_rss_events(band, ["GLOBAL"], {}, quota, DisabledAI())

    assert events == []
    assert set(completed) == {
        "https://one.example/feed.xml",
        "https://two.example/feed.xml",
    }
    assert quota.checked == [("band", "rss")]



def test_official_tour_pages_are_fetched_concurrently(monkeypatch):
    from threading import Barrier, Lock
    from src.sources import official_site

    barrier = Barrier(2, timeout=2)
    lock = Lock()
    fetched = []

    class Response:
        status_code = 200

        def __init__(self, text):
            self.text = text

    def fake_get(url, **kwargs):
        barrier.wait()
        with lock:
            fetched.append(url)
        return Response("<html><body>Artist biography and contact details</body></html>")

    monkeypatch.setattr(official_site, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(official_site, "request_get", fake_get)

    class DummyAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

        def extract_events_from_poster(self, *args, **kwargs):
            return [], None

    class DummyQuota:
        def __init__(self):
            self.checked = []

        def mark_checked(self, entity_id, source):
            self.checked.append((entity_id, source))

    band = {
        "id": "band",
        "name": "Band",
        "aliases": [],
        "exclude_keywords": [],
        "sources": {
            "official_url": "https://band.example/",
            "tour_path_hints": ["/tour"],
        },
    }
    quota = DummyQuota()
    events = official_site.check_official_site(
        band, ["GLOBAL"], {}, quota, DummyAI()
    )

    assert events == []
    assert set(fetched) == {
        "https://band.example/",
        "https://band.example/tour",
    }
    assert quota.checked == [("band", "official_site")]


def test_run_source_persists_completed_empty_result(monkeypatch):
    from src.main import _run_source

    state = {}
    result = _run_source("RSS", lambda: [], False, state, "band", "rss")

    assert result == []
    record = state["source_health"]["band"]["rss"]
    assert record["status"] == "completed"
    assert record["events_found"] == 0
    assert record["last_attempt_at"]
    assert record["last_success_at"]
    assert record["last_error"] is None


def test_run_source_records_error_and_allows_crawl_to_continue():
    from src.main import _run_source

    state = {}

    def fail():
        raise TimeoutError("feed timed out")

    result = _run_source("RSS", fail, False, state, "band", "rss")

    assert result == []
    record = state["source_health"]["band"]["rss"]
    assert record["status"] == "error"
    assert record["last_error"] == "TimeoutError: feed timed out"
    assert record["last_attempt_at"]
    assert record["duration_seconds"] >= 0


def test_run_source_marks_global_promoter_scan_incomplete_on_error():
    from src.main import _run_source

    state = {}

    def fail():
        raise TimeoutError("promoter timed out")

    assert _run_source("Promoters", fail, False, state, "global", "promoters") == []
    assert state["_promoters_scan_incomplete"] is True

def test_runtime_snapshot_publishes_source_health_to_state_and_pwa(monkeypatch):
    import json
    from src import main

    captured = {}

    def fake_commit(files, journal_path):
        captured.update(files)

    monkeypatch.setattr(main, "commit_file_batch", fake_commit)
    state = {
        "source_health": {
            "band": {
                "rss": {
                    "status": "error",
                    "last_error": "TimeoutError: feed timed out",
                }
            }
        }
    }
    events_data = {"events": []}

    main._save_runtime_snapshot(
        {"defaults": {}, "bands": []},
        False,
        state,
        events_data,
        type("Quota", (), {"get_summary": lambda self: {}})(),
    )

    persisted_state = json.loads(captured[main.STATE_PATH].decode("utf-8"))
    published_status = json.loads(
        captured[main.WEB_DATA_DIR / "status.json"].decode("utf-8")
    )
    assert persisted_state["source_health"] == state["source_health"]
    assert published_status["source_health"] == state["source_health"]

def test_official_site_retries_when_one_tour_page_fails(monkeypatch):
    from src.sources import official_site

    class Response:
        status_code = 200
        text = "<html><body>No tour dates</body></html>"

    def fake_get(url, **kwargs):
        if url.endswith("/tour"):
            raise TimeoutError("tour page unavailable")
        return Response()

    monkeypatch.setattr(official_site, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(official_site, "request_get", fake_get)

    class DisabledAI:
        def extract_events_from_text(self, **kwargs):
            return [], None

        def extract_events_from_poster(self, *args, **kwargs):
            return [], None

    class DummyQuota:
        def __init__(self):
            self.checked = []

        def mark_checked(self, entity_id, source):
            self.checked.append((entity_id, source))

    band = {
        "id": "band",
        "name": "Band",
        "aliases": [],
        "exclude_keywords": [],
        "sources": {
            "official_url": "https://band.example/",
            "tour_path_hints": ["/tour"],
        },
    }
    state = {}
    quota = DummyQuota()

    assert official_site.check_official_site(
        band, ["GLOBAL"], state, quota, DisabledAI()
    ) == []
    assert state["_official_site_scan_incomplete"] is True
    assert quota.checked == []

def test_run_source_records_partial_status_and_preserves_last_success():
    from src.main import _run_source

    state = {
        "_venues_scan_incomplete": True,
        "source_health": {
            "global": {
                "venues": {
                    "last_success_at": "2026-12-29T12:00:00+00:00"
                }
            }
        },
    }

    result = _run_source(
        "Venues", lambda: [], False, state, "global", "venues"
    )

    record = state["source_health"]["global"]["venues"]
    assert result == []
    assert record["status"] == "partial"
    assert record["last_success_at"] == "2026-12-29T12:00:00+00:00"
    assert "endpoints failed" in record["last_error"]

