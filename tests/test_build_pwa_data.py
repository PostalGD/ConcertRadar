import json
from pathlib import Path

from scripts import build_pwa_data
from scripts import runtime_snapshot


def test_build_pwa_data_exports_only_public_runtime_fields(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    payloads = {
        "bands.json": {"bands": [{"id": "artist-a", "name": "Artist A"}]},
        "events.json": {"events": [{"event_key": "event-a", "band_name": "Artist A", "date_local": "2027-05-01", "city": "Madrid"}]},
        "state.json": {
            "last_run_at": "2027-01-01T12:00:00Z",
            "quotas": {"daily_counts": {"gemini": 3}, "monthly_counts": {}},
            "tour_history": {"artist-a": []},
            "source_health": {"official_site": "ok"},
            "ai_diagnostics": {"attempts": 2},
            "telegram_bot_token": "must-never-be-published",
        },
    }
    for name, value in payloads.items():
        (runtime / name).write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.setattr(runtime_snapshot, "RUNTIME", runtime)
    archive = tmp_path / "runtime.zip"
    runtime_snapshot.export_snapshot(archive)
    output = tmp_path / "public-data"

    result = build_pwa_data.build_pwa_data(archive, output)

    assert result["events"] == 1
    assert result["bands"] == 1
    assert json.loads((output / "events.json").read_text())["events"][0]["event_key"] == "event-a"
    status = json.loads((output / "status.json").read_text())
    assert status["last_run_at"] == "2027-01-01T12:00:00Z"
    assert "telegram_bot_token" not in (output / "status.json").read_text()
    assert (output / "concerts.ics").read_text().startswith("BEGIN:VCALENDAR")
    assert set(p.name for p in output.iterdir()) == {"bands.json", "events.json", "status.json", "concerts.ics"}
