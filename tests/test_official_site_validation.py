import json

from src.sources.official_site import extract_jsonld_events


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
