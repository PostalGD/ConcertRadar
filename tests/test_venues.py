from types import SimpleNamespace

from src.sources import venues


class RecordingQuota:
    def __init__(self):
        self.checked = []

    def mark_checked(self, entity_id, source):
        self.checked.append((entity_id, source))


class FeedAI:
    pass


def _config():
    return {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "bands": [{
            "id": "parannoul",
            "name": "Parannoul",
            "aliases": ["파란노을"],
            "active": True,
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
        "venues": [{
            "id": "venue-berlin",
            "name": "Example Hall",
            "country": "DE",
            "city": "Berlin",
            "url": None,
            "rss_url": "https://venue.example/calendar.xml",
        }],
    }


def test_venue_feed_extracts_only_explicit_event_date(monkeypatch):
    monkeypatch.setattr(venues, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(venues, "parse_feed_url", lambda url: SimpleNamespace(entries=[{
        "title": "Parannoul live in Berlin",
        "summary": "Tour announcement",
        "date_local": "2027-07-18",
        "link": "https://venue.example/parannoul",
    }]))
    quota = RecordingQuota()

    events = venues.check_venues(_config(), {}, quota)

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-07-18"
    assert events[0]["city"] == "Berlin"
    assert events[0]["country_code"] == "DE"
    assert events[0]["venue"] == "Example Hall"
    assert events[0]["source_type"] == "venue_rss"
    assert quota.checked == [("global_venues", "venue_check")]


def test_venue_feed_does_not_use_article_publication_date(monkeypatch):
    monkeypatch.setattr(venues, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(venues, "parse_feed_url", lambda url: SimpleNamespace(entries=[{
        "title": "Parannoul announces a tour",
        "summary": "Published today",
        "published": "2027-07-18",
        "link": "https://venue.example/news",
    }]))
    quota = RecordingQuota()

    events = venues.check_venues(_config(), {}, quota)

    assert events == []
    assert quota.checked == [("global_venues", "venue_check")]


def test_venue_feed_failure_keeps_global_cadence_due(monkeypatch):
    monkeypatch.setattr(venues, "check_robots_txt", lambda url: True)

    def fail(url):
        raise OSError("temporary network failure")

    monkeypatch.setattr(venues, "parse_feed_url", fail)
    quota = RecordingQuota()

    events = venues.check_venues(_config(), {}, quota)

    assert events == []
    assert quota.checked == []


def test_venue_feed_hash_prevents_reprocessing(monkeypatch):
    monkeypatch.setattr(venues, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(venues, "parse_feed_url", lambda url: SimpleNamespace(entries=[{
        "title": "Parannoul live in Berlin",
        "date_local": "2027-07-18",
        "link": "https://venue.example/parannoul",
    }]))
    quota = RecordingQuota()
    state = {}

    first = venues.check_venues(_config(), state, quota)
    second = venues.check_venues(_config(), state, quota)

    assert len(first) == 1
    assert second == []

def test_blocked_venue_page_does_not_skip_separately_configured_feed(monkeypatch):
    monkeypatch.setattr(
        venues, "check_robots_txt",
        lambda url: url.endswith("calendar.xml"),
    )
    monkeypatch.setattr(venues, "request_get", lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("blocked venue page must not be fetched")
    ))
    monkeypatch.setattr(venues, "parse_feed_url", lambda url: SimpleNamespace(entries=[{
        "title": "Parannoul live in Berlin",
        "date_local": "2027-07-18",
        "link": "https://venue.example/parannoul",
    }]))
    config = _config()
    config["venues"][0]["url"] = "https://venue.example/"
    quota = RecordingQuota()

    events = venues.check_venues(config, {}, quota)

    assert len(events) == 1
    assert quota.checked == [("global_venues", "venue_check")]

def test_venue_jsonld_is_cached_per_band_and_classified(monkeypatch):
    html = """
    <script type="application/ld+json">
    {
      "@type": "MusicEvent",
      "name": "Parannoul live",
      "startDate": "2027-07-18T20:00:00+02:00",
      "performer": {"name": "Parannoul"},
      "location": {
        "name": "Example Hall",
        "address": {"addressLocality": "Berlin", "addressCountry": "DE"}
      }
    }
    </script>
    """
    class Response:
        status_code = 200
        text = html

    monkeypatch.setattr(venues, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(venues, "request_get", lambda *args, **kwargs: Response())
    monkeypatch.setattr(venues, "_discover_feed_urls", lambda *args: [])

    config = _config()
    config["venues"][0]["rss_url"] = None
    config["venues"][0]["url"] = "https://venue.example/"
    state = {}
    quota = RecordingQuota()

    first = venues.check_venues(config, state, quota)
    second = venues.check_venues(config, state, quota)

    assert len(first) == 1
    assert first[0]["source_type"] == "venue_jsonld"
    assert second == []
    assert state["page_hashes"]["venue-jsonld:venue-berlin:parannoul"]
    assert quota.checked == [
        ("global_venues", "venue_check"),
        ("global_venues", "venue_check"),
    ]


def test_venue_jsonld_cache_is_independent_for_each_band(monkeypatch):
    html = """
    <script type="application/ld+json">
    {
      "@type": "MusicEvent",
      "name": "Parannoul live",
      "startDate": "2027-07-18",
      "performer": {"name": "Parannoul"},
      "location": {
        "address": {"addressLocality": "Berlin", "addressCountry": "DE"}
      }
    }
    </script>
    """
    class Response:
        status_code = 200
        text = html

    monkeypatch.setattr(venues, "check_robots_txt", lambda url: True)
    monkeypatch.setattr(venues, "request_get", lambda *args, **kwargs: Response())
    monkeypatch.setattr(venues, "_discover_feed_urls", lambda *args: [])

    config = _config()
    config["venues"][0]["rss_url"] = None
    config["venues"][0]["url"] = "https://venue.example/"
    config["bands"].append({
        "id": "second-band",
        "name": "Another Band",
        "aliases": [],
        "active": True,
        "exclude_keywords": [],
        "watch_regions": ["GLOBAL"],
    })
    state = {"page_hashes": {"venue-jsonld:venue-berlin:parannoul": "old-hash"}}

    events = venues.check_venues(config, state, RecordingQuota())

    assert len(events) == 1
    assert "venue-jsonld:venue-berlin:second-band" in state["page_hashes"]

def test_venue_scan_exposes_partial_failure_to_source_health(monkeypatch):
    monkeypatch.setattr(venues, "check_robots_txt", lambda url: True)

    def fail(url):
        raise OSError("calendar unavailable")

    monkeypatch.setattr(venues, "parse_feed_url", fail)
    state = {}
    quota = RecordingQuota()

    assert venues.check_venues(_config(), state, quota) == []
    assert state["_venues_scan_incomplete"] is True
    assert quota.checked == []

