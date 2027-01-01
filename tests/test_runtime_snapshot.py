import json
import zipfile
from pathlib import Path

import pytest

from scripts import runtime_snapshot as snapshot


def _runtime(tmp_path, monkeypatch):
    runtime = tmp_path / "data" / "runtime"
    runtime.mkdir(parents=True)
    monkeypatch.setattr(snapshot, "RUNTIME", runtime)
    monkeypatch.setattr(snapshot, "PUBLICATION_LOCK", runtime / ".publication.lock")
    monkeypatch.setattr(snapshot, "PUBLICATION_JOURNAL", runtime / ".publication-journal.json")
    payloads = {
        "bands.json": {"bands": [{"id": "artist-a"}], "venues": []},
        "state.json": {"last_checked": {"artist-a": {"official_site": "2027-01-01T00:00:00Z"}}},
        "events.json": {"events": [{"event_key": "event-a"}], "updated_at": None},
    }
    for name, value in payloads.items():
        (runtime / name).write_text(json.dumps(value), encoding="utf-8")
    return runtime


def test_snapshot_round_trip_validates_integrity_and_restores_atomically(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    archive = tmp_path / "radar-backup.zip"
    snapshot.export_snapshot(archive)
    manifest, payloads = snapshot.inspect_snapshot(archive)
    assert manifest["format"] == "radar-runtime-snapshot"
    assert json.loads(payloads["events.json"])["events"][0]["event_key"] == "event-a"

    # Existing runtime is never overwritten by default.
    with pytest.raises(FileExistsError):
        snapshot.restore_snapshot(archive, apply=True)

    result = snapshot.restore_snapshot(archive, replace=True, apply=False)
    assert result["valid"] is True
    assert result["applied"] is False
    assert json.loads((runtime / "events.json").read_text())["events"][0]["event_key"] == "event-a"

    # Replace with a different snapshot only when explicitly requested.
    for name, value in {
        "bands.json": {"bands": [{"id": "artist-b"}]},
        "state.json": {"marker": "new"},
        "events.json": {"events": [{"event_key": "event-b"}]},
    }.items():
        (runtime / name).write_text(json.dumps(value), encoding="utf-8")
    result = snapshot.restore_snapshot(archive, replace=True, apply=True)
    assert result["applied"] is True
    assert json.loads((runtime / "events.json").read_text())["events"][0]["event_key"] == "event-a"
    assert not (runtime / ".publication-journal.json").exists()


def test_snapshot_detects_tampered_payload(tmp_path, monkeypatch):
    _runtime(tmp_path, monkeypatch)
    archive = tmp_path / "backup.zip"
    snapshot.export_snapshot(archive)
    rewritten = tmp_path / "tampered.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(rewritten, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "runtime/events.json":
                data = data.replace(b"event-a", b"event-b")
            target.writestr(info.filename, data)
    with pytest.raises(ValueError, match="Integridad incorrecta"):
        snapshot.inspect_snapshot(rewritten)


def test_snapshot_rejects_unexpected_archive_paths(tmp_path, monkeypatch):
    _runtime(tmp_path, monkeypatch)
    archive = tmp_path / "backup.zip"
    snapshot.export_snapshot(archive)
    malicious = tmp_path / "malicious.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(malicious, "w") as target:
        for info in source.infolist():
            target.writestr(info.filename, source.read(info.filename))
        target.writestr("../outside.json", "{}")
    with pytest.raises(ValueError, match="rutas o archivos inesperados"):
        snapshot.inspect_snapshot(malicious)


def test_snapshot_export_fails_closed_when_runtime_file_is_missing(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    (runtime / "state.json").unlink()
    with pytest.raises(FileNotFoundError, match="state.json"):
        snapshot.export_snapshot(tmp_path / "backup.zip")


def test_snapshot_export_recovers_pending_publication_before_reading(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path, monkeypatch)
    staged = runtime / ".events.json.pending.stage"
    staged.write_text(json.dumps({"events": [{"event_key": "new-generation"}]}), encoding="utf-8")
    target = runtime / "events.json"
    journal = runtime / ".publication-journal.json"
    journal.write_text(json.dumps({
        "version": 1,
        "entries": [{"target": str(target.resolve()), "staged": str(staged.resolve())}],
    }), encoding="utf-8")

    archive = tmp_path / "recovered.zip"
    snapshot.export_snapshot(archive)
    _, payloads = snapshot.inspect_snapshot(archive)

    assert json.loads(payloads["events.json"])["events"][0]["event_key"] == "new-generation"
    assert not journal.exists()
    assert not staged.exists()


def test_snapshot_export_waits_for_publication_lock(tmp_path, monkeypatch):
    import threading
    import time
    from src.persistence import publication_lock

    runtime = _runtime(tmp_path, monkeypatch)
    lock_path = runtime / ".publication.lock"
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    errors = []

    def hold_lock():
        with publication_lock(lock_path):
            entered.set()
            release.wait(timeout=3)

    def export():
        try:
            snapshot.export_snapshot(tmp_path / "concurrent.zip")
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert entered.wait(timeout=2)
    exporter = threading.Thread(target=export)
    exporter.start()
    time.sleep(0.1)
    assert not finished.is_set()
    release.set()
    holder.join(timeout=2)
    exporter.join(timeout=2)

    assert finished.is_set()
    assert not errors
