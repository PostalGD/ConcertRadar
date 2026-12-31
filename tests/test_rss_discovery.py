from types import SimpleNamespace

import src.sources.rss_feeds as rss


class DummyAI:
    text_extraction_available = True

    def extract_events_from_text(self, **kwargs):
        return [], "test-provider"


class DummyQuota:
    def __init__(self):
        self.checked = []

    def mark_checked(self, band_id, source):
        self.checked.append((band_id, source))


def test_zero_event_discovery_scans_three_google_news_locales(monkeypatch):
    urls = []

    def fake_parse(url):
        urls.append(url)
        return SimpleNamespace(entries=[])

    monkeypatch.setattr(rss, "parse_feed_url", fake_parse)
    quota = DummyQuota()
    band = {"id": "band", "name": "Band Name", "aliases": ["Alias One"]}

    result = rss.fetch_rss_events(
        band, ["GLOBAL"], {}, quota, DummyAI(), discovery_mode=True
    )

    assert result == []
    assert len(urls) == 3
    assert len(set(urls)) == 3
    assert all("Band+Name" in url or "Band%20Name" in url for url in urls)
    assert all("Alias+One" in url or "Alias%20One" in url for url in urls)
    assert quota.checked == [("band", "rss")]


def test_bands_with_existing_events_keep_single_locale_scan(monkeypatch):
    urls = []

    def fake_parse(url):
        urls.append(url)
        return SimpleNamespace(entries=[])

    monkeypatch.setattr(rss, "parse_feed_url", fake_parse)
    quota = DummyQuota()
    band = {"id": "band", "name": "Band Name", "aliases": ["Alias One"]}

    rss.fetch_rss_events(
        band, ["GLOBAL"], {}, quota, DummyAI(), discovery_mode=False
    )

    assert len(urls) == 1

def test_zero_event_discovery_adds_aliases_to_custom_news_query(monkeypatch):
    urls = []

    def fake_parse(url):
        urls.append(url)
        return SimpleNamespace(entries=[])

    monkeypatch.setattr(rss, "parse_feed_url", fake_parse)
    quota = DummyQuota()
    band = {
        "id": "band",
        "name": "Stage Name",
        "aliases": ["Japanese Name", "Old Name"],
        "sources": {
            "google_news_query": '"Stage Name" (tour OR concert OR tickets)'
        },
    }

    rss.fetch_rss_events(
        band, ["GLOBAL"], {}, quota, DummyAI(), discovery_mode=True
    )

    assert len(urls) == 3
    assert all("Japanese+Name" in url or "Japanese%20Name" in url for url in urls)
    assert all("Old+Name" in url or "Old%20Name" in url for url in urls)
    assert all("tickets" in url for url in urls)

