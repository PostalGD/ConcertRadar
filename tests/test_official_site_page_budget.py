from types import SimpleNamespace

import src.sources.official_site as official


class DummyAI:
    def extract_events_from_text(self, **kwargs):
        return [], None

    def extract_events_from_poster(self, *args, **kwargs):
        return [], None


class DummyQuota:
    def __init__(self):
        self.checked = []

    def mark_checked(self, band_id, source):
        self.checked.append((band_id, source))


def test_official_site_scan_caps_total_pages_per_band(monkeypatch):
    links = "".join(
        f'<a href="/tour-{index}">Tour dates {index}</a>'
        for index in range(20)
    )
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        body = f"<html><body>{links}</body></html>" if url == "https://band.example" else "<html><body>Biography</body></html>"
        return SimpleNamespace(status_code=200, text=body)

    monkeypatch.setattr(official, "_robots_status", lambda url: "allowed")
    monkeypatch.setattr(official, "request_get", fake_get)
    quota = DummyQuota()

    events = official.check_official_site(
        {"id": "band", "name": "Band", "sources": {"official_url": "https://band.example"}},
        ["GLOBAL"], {}, quota, DummyAI(),
    )

    assert events == []
    assert len(calls) == 8
    assert len(set(calls)) == 8
    assert quota.checked == [("band", "official_site")]



def test_official_site_caps_ai_calls_and_rotates_remaining_pages(monkeypatch):
    class TrackingAI(DummyAI):
        def __init__(self):
            self.calls = []

        def extract_events_from_text(self, **kwargs):
            self.calls.append(kwargs["raw_text"])
            return [], "test-provider"

    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            status_code=200,
            text="<html><body>Tour dates and upcoming concerts 2027. "
                 "No event table here.</body></html>",
        )

    monkeypatch.setattr(official, "_robots_status", lambda url: "allowed")
    monkeypatch.setattr(official, "request_get", fake_get)
    band = {
        "id": "band",
        "name": "Band",
        "sources": {
            "official_url": "https://band.example",
            "tour_path_hints": ["/tour", "/shows", "/events", "/live"],
        },
    }
    state = {}
    ai = TrackingAI()

    official.check_official_site(band, ["GLOBAL"], state, DummyQuota(), ai)

    assert len(calls) == 5
    assert len(ai.calls) == 2
    assert state["_official_site_scan_incomplete"] is True
    assert state["_official_site_ai_cursor:band"] == 2

    # The next incomplete scan rotates to other pages instead of starving them.
    ai.calls.clear()
    official.check_official_site(band, ["GLOBAL"], state, DummyQuota(), ai)
    assert len(ai.calls) == 2
