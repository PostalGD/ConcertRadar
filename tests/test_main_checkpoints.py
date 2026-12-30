from src import main


class DummyQuota:
    pass


def _event():
    return {
        "band_id": "band",
        "band_name": "Band",
        "date_local": "2027-07-18",
        "city": "Berlin",
        "country_code": "DE",
        "venue": "Astra Kulturhaus",
        "source_url": "https://example.com/event",
        "ticket_url": "https://example.com/tickets",
        "status": "announced",
        "confidence": 0.9,
    }


def test_checkpoint_persists_valid_events_and_clears_pending_batch(monkeypatch):
    persisted = []
    monkeypatch.setattr(
        main,
        "_save_runtime_snapshot",
        lambda bands_cfg, bands_modified, state, events_data, quota: persisted.append(
            list(events_data["events"])
        ),
    )
    bands_cfg = {"bands": []}
    state = {}
    events_data = {"events": [], "updated_at": None}
    pending = [_event()]

    added, rejected = main._checkpoint_runtime_snapshot(
        bands_cfg, False, state, events_data, DummyQuota(), pending
    )

    assert added == 1
    assert rejected == {}
    assert pending == []
    assert len(events_data["events"]) == 1
    assert events_data["events"][0]["city"] == "Berlin"
    assert persisted and len(persisted[0]) == 1
    assert events_data["updated_at"]


def test_checkpoint_deduplicates_against_previously_persisted_events(monkeypatch):
    monkeypatch.setattr(main, "_save_runtime_snapshot", lambda *args: None)
    existing = _event()
    events_data = {"events": [existing], "updated_at": None}
    pending = [_event()]

    added, rejected = main._checkpoint_runtime_snapshot(
        {"bands": []}, False, {}, events_data, DummyQuota(), pending
    )

    assert added == 0
    assert rejected == {}
    assert pending == []
    assert len(events_data["events"]) == 1
