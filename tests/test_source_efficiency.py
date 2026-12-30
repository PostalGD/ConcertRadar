def test_google_news_fallback_is_skipped_without_text_provider(monkeypatch):
    from src.sources import rss_feeds

    calls = []
    monkeypatch.setattr(
        rss_feeds.feedparser,
        "parse",
        lambda url: calls.append(url) or type("Feed", (), {"entries": []})(),
    )

    class DisabledAI:
        text_extraction_available = False

        def extract_events_from_text(self, **kwargs):
            return [], None

    class DummyQuota:
        def mark_checked(self, entity_id, source):
            pass

    events = rss_feeds.fetch_rss_events(
        {"id": "band", "name": "Band", "sources": {}},
        ["GLOBAL"],
        {},
        DummyQuota(),
        DisabledAI(),
    )

    assert events == []
    assert calls == []


def test_configured_rss_feed_still_runs_without_text_provider(monkeypatch):
    from src.sources import rss_feeds

    calls = []
    monkeypatch.setattr(
        rss_feeds,
        "_process_rss_url",
        lambda url, band, regions, state, ai, feed=None: calls.append(url) or [],
    )
    # Stub concurrent HTTP download; this test targets configured-feed routing.
    monkeypatch.setattr(
        rss_feeds,
        "parse_feed_url",
        lambda url: type("Feed", (), {"entries": []})(),
    )

    class DisabledAI:
        text_extraction_available = False

    class DummyQuota:
        def mark_checked(self, entity_id, source):
            pass

    rss_feeds.fetch_rss_events(
        {
            "id": "band",
            "name": "Band",
            "sources": {"rss_feeds": ["https://venue.example/feed"]},
        },
        ["GLOBAL"],
        {},
        DummyQuota(),
        DisabledAI(),
    )

    assert calls == ["https://venue.example/feed"]


def test_bluesky_is_not_fetched_without_text_provider(monkeypatch):
    from src.sources import social_and_video

    calls = []
    monkeypatch.setattr(
        social_and_video,
        "request_get",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    class DisabledAI:
        text_extraction_available = False

    events = social_and_video.fetch_bluesky_events(
        {
            "id": "band",
            "name": "Band",
            "sources": {"bluesky_handle": "band.example"},
        },
        ["GLOBAL"],
        {},
        object(),
        DisabledAI(),
    )

    assert events == []
    assert calls == []
