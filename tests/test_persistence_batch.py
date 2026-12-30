import json
from pathlib import Path

import pytest

from src.persistence import commit_file_batch, recover_file_batch


def test_batch_commit_replaces_all_targets(tmp_path):
    first = tmp_path / "data" / "state.json"
    second = tmp_path / "web" / "events.json"
    journal = tmp_path / "data" / ".journal.json"

    commit_file_batch({first: b'{"ok": 1}', second: b'{"events": []}'}, journal)

    assert json.loads(first.read_text(encoding="utf-8")) == {"ok": 1}
    assert json.loads(second.read_text(encoding="utf-8")) == {"events": []}
    assert not journal.exists()
    assert not list(tmp_path.rglob("*.stage"))


def test_recovery_rolls_forward_after_interrupted_replace(tmp_path, monkeypatch):
    first = tmp_path / "state.json"
    second = tmp_path / "events.json"
    journal = tmp_path / ".journal.json"
    first.write_bytes(b'old-state')
    second.write_bytes(b'old-events')

    # Simulate a process stopping after the first target has been replaced.
    import src.persistence as persistence
    real_replace = persistence.os.replace
    replaced = []

    def fail_on_second_stage(source, destination):
        source_path = Path(source)
        destination_path = Path(destination)
        if source_path.suffix == ".stage" and destination_path == second:
            raise OSError("simulated process interruption")
        result = real_replace(source, destination)
        if source_path.suffix == ".stage":
            replaced.append(destination_path)
        return result

    monkeypatch.setattr(persistence.os, "replace", fail_on_second_stage)
    with pytest.raises(OSError, match="simulated process interruption"):
        commit_file_batch({first: b'new-state', second: b'new-events'}, journal)

    assert first.read_bytes() == b'new-state'
    assert second.read_bytes() == b'old-events'
    assert journal.exists()
    assert replaced == [first]

    monkeypatch.setattr(persistence.os, "replace", real_replace)
    assert recover_file_batch(journal) is True
    assert first.read_bytes() == b'new-state'
    assert second.read_bytes() == b'new-events'
    assert not journal.exists()


def test_recovery_is_idempotent_when_no_journal_exists(tmp_path):
    assert recover_file_batch(tmp_path / "missing.json") is False


def test_corrupt_journal_fails_closed_without_touching_targets(tmp_path):
    target = tmp_path / "events.json"
    target.write_bytes(b'previous-data')
    journal = tmp_path / ".journal.json"
    journal.write_text("{broken", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Cannot safely recover"):
        recover_file_batch(journal)

    assert target.read_bytes() == b'previous-data'
    assert journal.exists()


def test_missing_stage_and_target_stops_recovery_without_deleting_journal(tmp_path):
    journal = tmp_path / ".journal.json"
    journal.write_text(json.dumps({
        "version": 1,
        "entries": [{
            "target": str(tmp_path / "missing-target.json"),
            "staged": str(tmp_path / ".missing.stage"),
        }],
    }), encoding="utf-8")

    with pytest.raises(RuntimeError, match="neither staged file nor target exists"):
        recover_file_batch(journal)

    assert journal.exists()


def test_batch_rejects_non_bytes_before_publishing(tmp_path):
    target = tmp_path / "state.json"
    target.write_bytes(b'previous')
    journal = tmp_path / ".journal.json"

    with pytest.raises(TypeError, match="must be bytes"):
        commit_file_batch({target: "not-bytes"}, journal)

    assert target.read_bytes() == b'previous'
    assert not journal.exists()
