import json
from types import SimpleNamespace

from src.sources.official_site import extract_jsonld_events, extract_tabular_tour_events, _parse_explicit_date, check_official_site


def _html(event):
    return '<script type="application/ld+json">' + json.dumps(event) + '</script>'


def _event(name, start_date, country="Germany"):
    return {
        "@type": "MusicEvent",
        "name": name,
        "startDate": start_date,
        "performer": {"name": "Tracked Band"},
        "location": {
            "name": "Example Venue",
            "address": {
                "addressLocality": "Nuremberg",
                "addressCountry": country,
            },
        },
    }


def _band():
    return {"id": "tracked-band", "name": "Tracked Band"}


def test_jsonld_rejects_explicit_name_date_conflicting_with_start_date():
    html = _html(_event("20270604 Rock im Park", "2026-10-23T15:58:00"))

    assert extract_jsonld_events(html, _band(), "https://band.example/live") == []


def test_jsonld_accepts_matching_explicit_name_date():
    html = _html(_event("20270605 Rock im Park", "2027-06-05T15:00:00"))

    events = extract_jsonld_events(html, _band(), "https://band.example/live")

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-06-05"


def test_jsonld_normalizes_country_names_and_alpha3_codes():
    for country in ("Germany", "DEU", "DE"):
        html = _html(_event("Tracked Band live", "2027-06-05", country))
        events = extract_jsonld_events(html, _band(), "https://band.example/live")
        assert len(events) == 1
        assert events[0]["country_code"] == "DE"


def test_jsonld_does_not_guess_unknown_country_codes():
    html = _html(_event("Tracked Band live", "2027-06-05", "Somewhere Unknown"))

    events = extract_jsonld_events(html, _band(), "https://band.example/live")

    assert len(events) == 1
    assert events[0]["country_code"] is None


def test_jsonld_supports_type_arrays_and_nested_graphs():
    event = _event("Tracked Band live", "2027-06-05")
    event["@type"] = ["MusicEvent", "Event"]
    html = _html({
        "@context": "https://schema.org",
        "@graph": [{
            "@type": "WebPage",
            "@graph": [event],
        }],
    })

    events = extract_jsonld_events(html, _band(), "https://band.example/live")

    assert len(events) == 1
    assert events[0]["date_local"] == "2027-06-05"


def test_jsonld_does_not_attribute_another_performers_event_to_tracked_band():
    event = _event("Other band live", "2027-06-05")
    event["performer"] = {"@type": "MusicGroup", "name": "Other Band"}

    events = extract_jsonld_events(
        _html([event]),
        _band(),
        "https://band.example/live",
    )

    assert events == []


def test_jsonld_keeps_event_when_performer_is_not_provided():
    event = _event("Tracked Band live", "2027-06-05")
    event.pop("performer")

    events = extract_jsonld_events(
        _html(event),
        _band(),
        "https://band.example/live",
    )

    assert len(events) == 1


def test_explicit_date_parser_supports_numeric_and_english_spanish_month_dates():
    assert _parse_explicit_date("2027-07-18") == "2027-07-18"
    assert _parse_explicit_date("18.07.2027") == "2027-07-18"
    assert _parse_explicit_date("18 Jul 2027") == "2027-07-18"
    assert _parse_explicit_date("July 18, 2027") == "2027-07-18"
    assert _parse_explicit_date("18 julio 2027") == "2027-07-18"
    assert _parse_explicit_date("18 Jul") is None
    assert _parse_explicit_date("2027-02-30") is None


def test_tour_table_extracts_explicit_date_city_and_venue_without_ai():
    html = """
    <table>
      <thead><tr><th>Date</th><th>City</th><th>Venue</th></tr></thead>
      <tbody>
        <tr><td>18 Jul 2027</td><td>Berlin</td><td>Astra Kulturhaus</td></tr>
        <tr><td>22.07.2027</td><td>Paris</td><td>Le Trabendo</td></tr>
      </tbody>
    </table>
    """

    events = extract_tabular_tour_events(
        html, _band(), "https://band.example/tour"
    )

    assert [(event["date_local"], event["city"], event["venue"]) for event in events] == [
        ("2027-07-18", "Berlin", "Astra Kulturhaus"),
        ("2027-07-22", "Paris", "Le Trabendo"),
    ]
    assert all(event["source_type"] == "official_site_table" for event in events)
    assert all(event["confidence"] == 0.88 for event in events)


def test_tour_table_requires_explicit_place_and_does_not_infer_year():
    html = """
    <table>
      <tr><th>Date</th><th>City</th><th>Venue</th></tr>
      <tr><td>18 Jul</td><td>Berlin</td><td>Astra Kulturhaus</td></tr>
      <tr><td>2027-07-18</td><td></td><td>Astra Kulturhaus</td></tr>
    </table>
    """

    assert extract_tabular_tour_events(
        html, _band(), "https://band.example/tour"
    ) == []


def test_generic_news_table_is_not_mistaken_for_a_tour_table():
    html = """
    <table>
      <tr><th>Date</th><th>City</th><th>Headline</th></tr>
      <tr><td>2027-07-18</td><td>Berlin</td><td>Local news</td></tr>
    </table>
    """

    assert extract_tabular_tour_events(
        html, _band(), "https://band.example/news"
    ) == []


def test_official_site_scan_collects_table_events_even_without_ai_keywords(monkeypatch):
    from src.sources import official_site

    html = """
    <html><body>
      <table>
        <tr><th>Date</th><th>City</th><th>Venue</th></tr>
        <tr><td>2027-07-18</td><td>Berlin</td><td>Astra Kulturhaus</td></tr>
      </table>
    </body></html>
    """
    monkeypatch.setattr(official_site, "_robots_status", lambda url: "allowed")
    monkeypatch.setattr(
        official_site,
        "request_get",
        lambda *args, **kwargs: SimpleNamespace(status_code=200, text=html),
    )

    class Quota:
        def mark_checked(self, band_id, source):
            self.checked = (band_id, source)

    events = check_official_site(
        {**_band(), "sources": {"official_url": "https://band.example/"}},
        ["GLOBAL"],
        {},
        Quota(),
        None,
    )

    assert len(events) == 1
    assert events[0]["city"] == "Berlin"
    assert events[0]["source_type"] == "official_site_table"



def test_embedded_next_data_schema_events_are_extracted_without_javascript():
    import json
    from src.sources.official_site import extract_embedded_events

    payload = {"props": {"pageProps": {"events": [{
        "@type": "MusicEvent", "name": "Tracked Band live",
        "startDate": "2027-07-18T19:00:00",
        "performer": {"name": "Tracked Band"},
        "location": {"name": "Astra Kulturhaus", "address": {
            "addressLocality": "Berlin", "addressCountry": "DE"
        }},
    }]}}}
    html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(payload) + '</script>'
    events = extract_embedded_events(html, _band(), "https://band.example/tour")
    assert len(events) == 1
    assert events[0]["date_local"] == "2027-07-18"
    assert events[0]["city"] == "Berlin"


def test_embedded_json_without_schema_event_type_is_not_promoted():
    from src.sources.official_site import extract_embedded_events

    html = '<script type="application/json">{"date":"2027-07-18","city":"Berlin"}</script>'
    assert extract_embedded_events(html, _band(), "https://band.example/") == []



def test_official_page_with_dates_is_not_acknowledged_after_empty_ai_result(monkeypatch):
    from src.sources import official_site

    html = '<html><body>Tour dates: 2027-07-18 Berlin</body></html>'
    monkeypatch.setattr(official_site, "_robots_status", lambda url: "allowed")
    monkeypatch.setattr(official_site, "request_get", lambda *a, **k: SimpleNamespace(status_code=200, text=html))

    class Router:
        def extract_events_from_text(self, **kwargs):
            return [], "ollama-qwen3-4b"

    class Quota:
        def mark_checked(self, *args):
            pass

    state = {}
    events = check_official_site(
        {**_band(), "sources": {"official_url": "https://band.example/"}},
        ["GLOBAL"], state, Quota(), Router(),
    )
    assert events == []
    assert "https://band.example/" not in state.get("page_hashes", {})
    assert state["_official_site_ai_empty_with_date_signals"] == 1
