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



def test_curated_arctic_live_source_override_preserves_runtime_band_settings():
    from src.main import _apply_curated_source_overrides

    runtime = {
        "bands": [{
            "id": "arctic-monkeys",
            "name": "Arctic Monkeys",
            "priority": "high",
            "sources": {
                "official_url": "https://arcticmonkeys.com",
                "tour_path_hints": ["/tour", "/shows"],
                "youtube_handle": "@arcticmonkeys",
            },
        }]
    }
    seed = {"bands": [{"id": "arctic-monkeys"}]}

    changed, changed_ids = _apply_curated_source_overrides(runtime, seed)
    assert changed is True
    assert changed_ids == {"arctic-monkeys"}
    band = runtime["bands"][0]
    assert band["sources"]["official_url"] == "https://www.arcticmonkeys.com/pages/live"
    assert band["sources"]["tour_path_hints"] == []
    assert band["sources"]["youtube_handle"] == "@arcticmonkeys"
    assert band["priority"] == "high"



def test_merge_seed_promoters_adds_new_sources_without_overwriting_runtime_edits():
    runtime = {
        "promoters_and_festivals": [
            {"id": "existing", "name": "User edited name", "url": "https://custom.example"}
        ]
    }
    seed = {
        "promoters_and_festivals": [
            {"id": "existing", "name": "Seed name", "url": "https://seed.example"},
            {"id": "new-promoter", "name": "New promoter", "url": "https://new.example"},
        ]
    }

    changed = main._merge_seed_promoters(runtime, seed)

    assert changed is True
    assert runtime["promoters_and_festivals"] == [
        {"id": "existing", "name": "User edited name", "url": "https://custom.example"},
        {"id": "new-promoter", "name": "New promoter", "url": "https://new.example"},
    ]


def test_merge_seed_promoters_is_idempotent():
    runtime = {"promoters_and_festivals": []}
    seed = {"promoters_and_festivals": [
        {"id": "new-promoter", "name": "New promoter", "url": "https://new.example"}
    ]}

    assert main._merge_seed_promoters(runtime, seed) is True
    assert main._merge_seed_promoters(runtime, seed) is False
    assert len(runtime["promoters_and_festivals"]) == 1
