from src.event_validation import validate_event, validate_events


def base_event():
    return {
        "band_id": "parannoul",
        "band_name": "Parannoul",
        "date_local": "2027-07-18",
        "city": "  Berlin   ",
        "country_code": "de",
        "venue": " Festsaal Kreuzberg ",
        "time_local": "20:30:00",
        "ticket_url": "https://tickets.example/show",
        "source_url": "https://promoter.example/events/show",
        "status": "announced",
        "confidence": 0.97,
    }


def test_validate_event_normalizes_identity_country_time_and_key():
    event = base_event()
    normalized, reason = validate_event(event)

    assert reason is None
    assert normalized["city"] == "Berlin"
    assert normalized["country_code"] == "DE"
    assert normalized["venue"] == "Festsaal Kreuzberg"
    assert normalized["time_local"] == "20:30"
    assert normalized["event_key"] == "parannoul|2027-07-18|berlin|festsaal kreuzberg"
    assert event["city"] == "  Berlin   "  # validation never mutates source objects


def test_validate_event_rejects_impossible_calendar_date():
    event = base_event()
    event["date_local"] = "2027-02-30"

    normalized, reason = validate_event(event)

    assert normalized is None
    assert reason == "invalid_date"


def test_validate_event_rejects_non_iso_date_format():
    event = base_event()
    event["date_local"] = "18/07/2027"

    normalized, reason = validate_event(event)

    assert normalized is None
    assert reason == "invalid_date_format"


def test_validate_event_rejects_placeholder_city_and_missing_band_id():
    event = base_event()
    event["city"] = "Unknown"
    assert validate_event(event) == (None, "missing_city")

    event = base_event()
    event["band_id"] = " "
    assert validate_event(event) == (None, "missing_band_id")


def test_validate_event_normalizes_known_alpha3_country_and_discards_unknown():
    event = base_event()
    event["country_code"] = "ESP"
    normalized, reason = validate_event(event)
    assert reason is None
    assert normalized["country_code"] == "ES"

    event["country_code"] = "not-a-country"
    normalized, reason = validate_event(event)
    assert reason is None
    assert normalized["country_code"] is None


def test_validate_event_keeps_valid_two_letter_country_codes():
    event = base_event()
    event["country_code"] = "GE"  # Georgia is a valid ISO alpha-2 code.
    normalized, reason = validate_event(event)

    assert reason is None
    assert normalized["country_code"] == "GE"


def test_validate_event_discards_invalid_optional_url_and_time_without_rejecting_event():
    event = base_event()
    event["ticket_url"] = "javascript:alert(1)"
    event["source_url"] = "not a url"
    event["time_local"] = "29:75"

    normalized, reason = validate_event(event)

    assert reason is None
    assert normalized["ticket_url"] is None
    assert normalized["source_url"] is None
    assert normalized["time_local"] is None


def test_validate_event_discards_invalid_coordinates_and_price_ranges():
    event = base_event()
    event["venue_lat"] = 120
    event["venue_lon"] = 13
    event["price_min"] = 80
    event["price_max"] = 20

    normalized, reason = validate_event(event)

    assert reason is None
    assert normalized["venue_lat"] is None
    assert normalized["venue_lon"] is None
    assert normalized["price_min"] is None
    assert normalized["price_max"] is None


def test_validate_event_clamps_confidence_and_normalizes_unknown_status():
    event = base_event()
    event["confidence"] = 4
    event["status"] = "something-unrecognized"

    normalized, reason = validate_event(event)

    assert reason is None
    assert normalized["confidence"] == 1.0
    assert normalized["status"] == "announced"


def test_validate_events_returns_rejection_counts_and_keeps_valid_records():
    valid = base_event()
    invalid = base_event()
    invalid["date_local"] = "yesterday"

    accepted, rejected = validate_events([valid, invalid])

    assert len(accepted) == 1
    assert rejected == {"invalid_date_format": 1}


def test_validate_event_preserves_historical_official_site_concerts():
    event = base_event()
    event["date_local"] = "2020-11-05"
    event["source_type"] = "official_site"

    normalized, reason = validate_event(event)

    assert reason is None
    assert normalized["date_local"] == "2020-11-05"


def test_validate_event_normalizes_legacy_sp_country_alias_to_spain():
    event = base_event()
    event["country_code"] = "SP"

    normalized, reason = validate_event(event)

    assert reason is None
    assert normalized["country_code"] == "ES"
