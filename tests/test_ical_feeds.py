from src.sources.ical_feeds import (
    _parse_ical_datetime,
    _unfold_ical_lines,
    fetch_ical_events,
    parse_ical_events,
)


BAND = {
    "id": "band",
    "name": "Example Band",
    "aliases": ["EB"],
    "exclude_keywords": ["tribute"],
}


def calendar_event(
    summary="Example Band live",
    start="20271203",
    location="Berlin, DE",
    extra="",
):
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        f"SUMMARY:{summary}\r\n"
        f"DTSTART:{start}\r\n"
        f"LOCATION:{location}\r\n"
        "X-VENUE:Columbiahalle\r\n"
        "URL:https://tickets.example/berlin\r\n"
        f"{extra}"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def test_parse_ical_all_day_event():
    events = parse_ical_events(calendar_event(), BAND, ["GLOBAL"], "https://example.test/calendar.ics")

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-12-03"
    assert events[0]["time_local"] is None
    assert events[0]["city"] == "Berlin"
    assert events[0]["country_code"] == "DE"
    assert events[0]["venue"] == "Columbiahalle"
    assert events[0]["ticket_url"] == "https://tickets.example/berlin"


def test_parse_ical_utc_datetime_preserves_time():
    events = parse_ical_events(
        calendar_event(start="20271203T193000Z"),
        BAND,
        ["GLOBAL"],
        "https://example.test/calendar.ics",
    )

    assert events[0]["date_local"] == "2027-12-03"
    assert events[0]["time_local"] == "19:30"
    assert events[0]["timezone"] == "UTC"


def test_parse_ical_rejects_invalid_date():
    events = parse_ical_events(
        calendar_event(start="20270230"),
        BAND,
        ["GLOBAL"],
        "https://example.test/calendar.ics",
    )

    assert events == []


def test_parse_ical_rejects_event_without_start():
    text = "BEGIN:VEVENT\nSUMMARY:Example Band live\nLOCATION:Berlin, DE\nEND:VEVENT"
    assert parse_ical_events(text, BAND, ["GLOBAL"], "https://example.test/calendar.ics") == []


def test_parse_ical_matches_band_alias():
    events = parse_ical_events(
        calendar_event(summary="EB live in Germany"),
        BAND,
        ["GLOBAL"],
        "https://example.test/calendar.ics",
    )
    assert len(events) == 1


def test_parse_ical_excludes_configured_false_positive_keyword():
    events = parse_ical_events(
        calendar_event(summary="Example Band tribute night"),
        BAND,
        ["GLOBAL"],
        "https://example.test/calendar.ics",
    )
    assert events == []


def test_parse_ical_rejects_unmatched_band():
    events = parse_ical_events(
        calendar_event(summary="Another Artist live"),
        BAND,
        ["GLOBAL"],
        "https://example.test/calendar.ics",
    )
    assert events == []


def test_parse_ical_rejects_event_outside_watched_region():
    events = parse_ical_events(
        calendar_event(location="Tokyo, JP"),
        BAND,
        ["EUROPE"],
        "https://example.test/calendar.ics",
    )
    assert events == []


def test_parse_ical_preserves_cancelled_status():
    events = parse_ical_events(
        calendar_event(extra="STATUS:CANCELLED\r\n"),
        BAND,
        ["GLOBAL"],
        "https://example.test/calendar.ics",
    )
    assert events[0]["status"] == "cancelled"


def test_unfold_ical_continuation_lines():
    lines = _unfold_ical_lines("SUMMARY:Example Band\r\n live in Berlin\r\n")
    assert lines[0] == "SUMMARY:Example Bandlive in Berlin"


def test_parse_ical_datetime_rejects_invalid_time():
    assert _parse_ical_datetime("20271203T256000") is None


def test_fetch_ical_events_deduplicates_urls_and_skips_unchanged_content(monkeypatch):
    from src.sources import ical_feeds

    response = type("Response", (), {
        "text": calendar_event(),
        "raise_for_status": lambda self: None,
    })()
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return response

    monkeypatch.setattr(ical_feeds.requests, "get", fake_get)
    band = {
        **BAND,
        "sources": {
            "ical_feeds": [
                "https://example.test/calendar.ics",
                "https://example.test/calendar.ics",
            ]
        },
    }
    state = {}

    first = fetch_ical_events(band, ["GLOBAL"], state)
    second = fetch_ical_events(band, ["GLOBAL"], state)

    assert len(first) == 1
    assert second == []
    assert calls == ["https://example.test/calendar.ics"] * 2
    assert len(state["page_hashes"]) == 1


def test_fetch_ical_events_skips_non_http_urls():
    band = {**BAND, "sources": {"ical_feeds": ["file:///tmp/calendar.ics", "javascript:alert(1)"]}}
    assert fetch_ical_events(band, ["GLOBAL"], {}) == []

def test_fetch_ical_events_does_not_mark_failed_download_as_checked(monkeypatch):
    from requests import RequestException
    from src.sources import ical_feeds

    def fail_get(url, **kwargs):
        raise RequestException("temporary network failure")

    monkeypatch.setattr(ical_feeds.requests, "get", fail_get)

    class DummyQuota:
        def __init__(self):
            self.checked = []

        def mark_checked(self, band_id, source):
            self.checked.append((band_id, source))

    quota = DummyQuota()
    band = {**BAND, "sources": {"ical_feeds": ["https://example.test/calendar.ics"]}}

    assert fetch_ical_events(band, ["GLOBAL"], {}, quota) == []
    assert quota.checked == []


def test_fetch_ical_events_marks_successful_empty_calendar_as_checked(monkeypatch):
    from src.sources import ical_feeds

    response = type("Response", (), {
        "text": "BEGIN:VCALENDAR\\r\\nVERSION:2.0\\r\\nEND:VCALENDAR\\r\\n",
        "raise_for_status": lambda self: None,
    })()
    monkeypatch.setattr(ical_feeds.requests, "get", lambda *args, **kwargs: response)

    class DummyQuota:
        def __init__(self):
            self.checked = []

        def mark_checked(self, band_id, source):
            self.checked.append((band_id, source))

    quota = DummyQuota()
    band = {**BAND, "sources": {"ical_feeds": ["https://example.test/calendar.ics"]}}

    assert fetch_ical_events(band, ["GLOBAL"], {}, quota) == []
    assert quota.checked == [("band", "ical")]

