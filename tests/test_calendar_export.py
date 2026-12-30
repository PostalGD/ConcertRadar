from src.utils import export_ics_calendar, render_ics_calendar


def unfold_ical(text):
    return text.replace("\r\n ", "").split("\r\n")


def test_export_ics_writes_all_day_event_and_escapes_text(tmp_path):
    target = tmp_path / "calendar" / "concerts.ics"
    event = {
        "event_key": "band|2027-06-10|madrid",
        "band_name": "A, B; C",
        "date_local": "2027-06-10",
        "city": "Madrid",
        "venue": "Sala Uno",
        "country_code": "ES",
        "status": "announced",
        "price_text": "20 EUR",
        "ticket_url": "https://tickets.example/event",
    }

    export_ics_calendar([event], target)

    text = target.read_bytes().decode("utf-8")
    lines = unfold_ical(text)
    assert text.startswith("BEGIN:VCALENDAR\r\n")
    assert "BEGIN:VEVENT" in lines
    assert "DTSTART;VALUE=DATE:20270610" in lines
    assert r"SUMMARY:A\, B\; C" in lines
    assert r"LOCATION:Sala Uno\, Madrid\, ES" in lines
    assert "END:VCALENDAR" in lines


def test_export_ics_preserves_local_time_without_assuming_timezone(tmp_path):
    target = tmp_path / "concerts.ics"

    export_ics_calendar([{
        "event_key": "band|2027-06-10|madrid",
        "band_name": "Band",
        "date_local": "2027-06-10",
        "time_local": "20:30",
        "timezone": None,
        "city": "Madrid",
    }], target)

    assert "DTSTART:20270610T203000\r\n" in target.read_bytes().decode("utf-8")


def test_export_ics_skips_invalid_dates_and_times(tmp_path):
    target = tmp_path / "concerts.ics"

    export_ics_calendar([
        {"band_name": "Bad date", "date_local": "not-a-date"},
        {"band_name": "Bad time", "date_local": "2027-06-10", "time_local": "25:90"},
        {"band_name": "Good event", "date_local": "2027-06-11"},
    ], target)

    text = target.read_bytes().decode("utf-8")
    assert "SUMMARY:Good event" in text
    assert "SUMMARY:Bad date" not in text
    assert "SUMMARY:Bad time" not in text


def test_export_ics_folds_long_utf8_lines_at_75_octets(tmp_path):
    target = tmp_path / "concerts.ics"
    long_name = "東京" * 60

    export_ics_calendar([{
        "event_key": "long-event",
        "band_name": long_name,
        "date_local": "2027-06-10",
    }], target)

    physical_lines = target.read_bytes().split(b"\r\n")
    summary_lines = []
    collecting = False
    for line in physical_lines:
        if line.startswith(b"SUMMARY:"):
            collecting = True
        elif collecting and line.startswith(b" "):
            pass
        elif collecting:
            break
        if collecting:
            summary_lines.append(line)

    assert len(summary_lines) > 1
    assert all(len(line) <= 75 for line in physical_lines if line)


def test_render_ics_calendar_returns_rfc5545_crlf_text():
    content = render_ics_calendar([{
        "event_key": "band|2027-06-10|madrid",
        "band_name": "Band",
        "date_local": "2027-06-10",
    }])

    assert content.startswith("BEGIN:VCALENDAR\r\n")
    assert content.endswith("END:VCALENDAR\r\n")
    assert "\\n" not in content.replace("\r\n", "")
