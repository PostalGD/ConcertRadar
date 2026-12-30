from src.main import _run_source


def test_run_source_reports_event_count_and_elapsed_time(capsys):
    events = [{"event_key": "one"}, {"event_key": "two"}]

    result = _run_source("RSS/Atom", lambda: events, progress=True)

    assert result == events
    output = capsys.readouterr().out
    assert "RSS/Atom: consultando..." in output
    assert "RSS/Atom: 2 eventos" in output


def test_run_source_is_silent_when_progress_is_disabled(capsys):
    events = [{"event_key": "one"}]

    result = _run_source("iCalendar", lambda: events, progress=False)

    assert result == events
    assert capsys.readouterr().out == ""



def test_run_lookup_reports_identifier_not_event_count(capsys):
    from src.main import _run_lookup

    result = _run_lookup("MusicBrainz", lambda: "mbid-123", progress=True)

    assert result == "mbid-123"
    output = capsys.readouterr().out
    assert "MusicBrainz: identificador encontrado" in output
    assert "eventos" not in output


def test_run_lookup_reports_missing_identifier(capsys):
    from src.main import _run_lookup

    result = _run_lookup("MusicBrainz", lambda: None, progress=True)

    assert result is None
    assert "MusicBrainz: sin coincidencia" in capsys.readouterr().out
