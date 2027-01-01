from src.sources import promoters, rss_feeds


class DisabledAI:
    text_extraction_available = False

    def extract_events_from_text(self, **kwargs):
        return [], None


class RecordingQuota:
    def __init__(self):
        self.checked = []

    def mark_checked(self, entity_id, source):
        self.checked.append((entity_id, source))


def test_rss_download_failure_does_not_advance_source_cadence(monkeypatch):
    def fail_download(url):
        raise OSError("temporary network failure")

    monkeypatch.setattr(rss_feeds, "parse_feed_url", fail_download)
    quota = RecordingQuota()

    events = rss_feeds.fetch_rss_events(
        {
            "id": "band",
            "name": "Band",
            "sources": {"rss_feeds": ["https://venue.example/feed.xml"]},
        },
        ["GLOBAL"],
        {},
        quota,
        DisabledAI(),
    )

    assert events == []
    assert quota.checked == []


def test_promoter_rss_failure_does_not_advance_promoter_cadence(monkeypatch):
    def fail_download(url):
        raise OSError("temporary network failure")

    monkeypatch.setattr(promoters, "parse_feed_url", fail_download)
    quota = RecordingQuota()
    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "promoter",
            "name": "Promoter",
            "rss_url": "https://promoter.example/feed.xml",
            "url": None,
        }],
        "bands": [{
            "id": "band",
            "name": "Band",
            "active": True,
            "aliases": [],
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
    }

    events = promoters.check_promoters_and_festivals(
        config, {}, quota, DisabledAI()
    )

    assert events == []
    assert quota.checked == []



def test_promoter_scan_reports_each_promoter(capsys):
    quota = RecordingQuota()
    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [
            {"id": "one", "name": "Promoter One", "rss_url": None, "url": None},
            {"id": "two", "name": "Promoter Two", "rss_url": None, "url": None},
        ],
        "bands": [{
            "id": "band",
            "name": "Band",
            "active": True,
            "aliases": [],
            "exclude_keywords": [],
            "watch_regions": ["GLOBAL"],
        }],
    }

    events = promoters.check_promoters_and_festivals(
        config, {}, quota, DisabledAI(), progress=True
    )

    assert events == []
    output = capsys.readouterr().out
    assert "[Promotora 1/2] Promoter One: iniciando" in output
    assert "[Promotora 1/2] Promoter One: OK" in output
    assert "[Promotora 2/2] Promoter Two: iniciando" in output
    assert "[Promotora 2/2] Promoter Two: OK" in output



def test_promoter_scan_exposes_incomplete_state_after_feed_failure(monkeypatch):
    monkeypatch.setattr(
        promoters,
        "parse_feed_url",
        lambda url: (_ for _ in ()).throw(OSError("temporary network failure")),
    )
    state = {}
    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "promoter", "name": "Promoter",
            "rss_url": "https://promoter.example/feed.xml", "url": None,
        }],
        "bands": [{
            "id": "band", "name": "Band", "active": True,
            "aliases": [], "exclude_keywords": [], "watch_regions": ["GLOBAL"],
        }],
    }

    promoters.check_promoters_and_festivals(
        config, state, RecordingQuota(), DisabledAI()
    )

    assert state["_promoters_scan_incomplete"] is True


def test_promoter_scan_exposes_complete_state_when_all_endpoints_succeed():
    state = {}
    config = {
        "defaults": {"watch_regions": ["GLOBAL"]},
        "promoters_and_festivals": [{
            "id": "promoter", "name": "Promoter",
            "rss_url": None, "url": None,
        }],
        "bands": [{
            "id": "band", "name": "Band", "active": True,
            "aliases": [], "exclude_keywords": [], "watch_regions": ["GLOBAL"],
        }],
    }

    promoters.check_promoters_and_festivals(
        config, state, RecordingQuota(), DisabledAI()
    )

    assert state["_promoters_scan_incomplete"] is False
