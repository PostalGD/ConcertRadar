def test_youtube_rss_extracts_concert_and_caches_channel_id(monkeypatch):
    from src.sources import youtube_rss

    channel_id = "UC" + "a" * 22
    band = {
        "id": "test-band",
        "name": "Test Band",
        "aliases": [],
        "exclude_keywords": [],
        "sources": {"youtube_handle": "@testband"},
    }
    state = {}
    calls = []

    class Response:
        status_code = 200
        text = (
            '<link rel="alternate" type="application/rss+xml" '
            f'href="https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}">'
        )

    monkeypatch.setattr(youtube_rss, "request_get", lambda *a, **k: calls.append(a[0]) or Response())
    monkeypatch.setattr(
        youtube_rss,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [{
            "title": "World tour dates announced",
            "summary": "Test Band live in Berlin on 2027-07-18",
            "yt_videoid": "video123",
            "link": "https://www.youtube.com/watch?v=video123",
        }]})(),
    )

    class AI:
        text_extraction_available = True

        def extract_events_from_text(self, **kwargs):
            assert "World tour" in kwargs["raw_text"]
            return ([{
                "date_local": "2027-07-18",
                "city": "Berlin",
                "country_code": "DE",
                "venue": "Festsaal",
                "raw_evidence": "Official tour announcement",
            }], "ollama-qwen3-4b")

    class Quota:
        checked = []

        def mark_checked(self, entity_id, source):
            self.checked.append((entity_id, source))

    quota = Quota()
    events = youtube_rss.fetch_youtube_rss_events(band, ["GLOBAL"], state, quota, AI())

    assert len(events) == 1
    assert events[0]["source_type"] == "youtube_rss"
    assert events[0]["city"] == "Berlin"
    assert state["youtube_channel_ids"]["test-band"]["channel_id"] == channel_id
    assert len(calls) == 1
    assert quota.checked == [("test-band", "youtube_rss")]


def test_youtube_rss_reuses_cached_channel_id_and_skips_duplicate_upload(monkeypatch):
    from src.sources import youtube_rss

    channel_id = "UC" + "b" * 22
    band = {
        "id": "cached-band",
        "name": "Cached Band",
        "exclude_keywords": [],
        "sources": {"youtube_handle": "@cachedband"},
    }
    state = {"youtube_channel_ids": {"cached-band": channel_id}}
    monkeypatch.setattr(
        youtube_rss,
        "request_get",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("handle should be cached")),
    )
    monkeypatch.setattr(
        youtube_rss,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [{
            "title": "European tour announced",
            "summary": "More dates",
            "yt_videoid": "same-video",
            "link": "https://www.youtube.com/watch?v=same-video",
        }]})(),
    )

    class AI:
        text_extraction_available = True

        def extract_events_from_text(self, **kwargs):
            return ([{"date_local": "2027-08-01", "city": "Paris", "country_code": "FR"}], "groq")

    class Quota:
        def mark_checked(self, *args):
            pass

    first = youtube_rss.fetch_youtube_rss_events(band, ["GLOBAL"], state, Quota(), AI())
    second = youtube_rss.fetch_youtube_rss_events(band, ["GLOBAL"], state, Quota(), AI())
    assert len(first) == 1
    assert second == []


def test_youtube_rss_keeps_hashes_and_cadence_pending_when_ai_fails(monkeypatch):
    from src.sources import youtube_rss

    channel_id = "UC" + "c" * 22
    band = {
        "id": "retry-band",
        "name": "Retry Band",
        "exclude_keywords": [],
        "sources": {"youtube_channel_id": channel_id},
    }
    state = {}

    monkeypatch.setattr(
        youtube_rss,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": [{
            "title": "World tour announcement",
            "summary": "Dates coming soon",
            "yt_videoid": "retry-video",
            "link": "https://www.youtube.com/watch?v=retry-video",
        }]})(),
    )

    class AI:
        text_extraction_available = True

        def extract_events_from_text(self, **kwargs):
            return [], None

    class Quota:
        checked = []

        def mark_checked(self, *args):
            self.checked.append(args)

    quota = Quota()
    assert youtube_rss.fetch_youtube_rss_events(band, ["GLOBAL"], state, quota, AI()) == []
    assert state.get("page_hashes", {}) == {}
    assert quota.checked == []
