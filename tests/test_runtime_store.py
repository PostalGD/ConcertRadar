import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import runtime_snapshot, runtime_store


def _snapshot(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setattr(runtime_snapshot, "RUNTIME", runtime)
    for name, value in {
        "bands.json": {"bands": [{"id": "artist"}]},
        "state.json": {"last_checked": {}},
        "events.json": {"events": [{"event_key": "concert"}]},
    }.items():
        (runtime / name).write_text(json.dumps(value), encoding="utf-8")
    archive = tmp_path / "snapshot.zip"
    runtime_snapshot.export_snapshot(archive)
    return archive


def _response(status, payload):
    return SimpleNamespace(
        status_code=status, ok=200 <= status < 300,
        json=lambda: payload,
    )


def test_runtime_store_upload_creates_then_updates_single_snapshot(tmp_path, monkeypatch):
    archive = _snapshot(tmp_path, monkeypatch)
    monkeypatch.setenv("RADAR_RUNTIME_REPOSITORY", "owner/private-runtime")
    monkeypatch.setenv("RADAR_RUNTIME_TOKEN", "test-token")
    calls = []

    def request(method, url, headers, timeout, **kwargs):
        calls.append((method, url, kwargs))
        if method == "GET":
            return _response(404, {})
        return _response(200, {"commit": {"sha": "commit-123"}})

    monkeypatch.setattr(runtime_store.requests, "request", request)
    assert runtime_store.upload_snapshot(archive) == "commit-123"
    assert [call[0] for call in calls] == ["GET", "PUT"]
    uploaded = base64.b64decode(calls[1][2]["json"]["content"])
    assert uploaded == archive.read_bytes()


def test_runtime_store_upload_uses_existing_blob_sha(tmp_path, monkeypatch):
    archive = _snapshot(tmp_path, monkeypatch)
    monkeypatch.setenv("RADAR_RUNTIME_REPOSITORY", "owner/private-runtime")
    monkeypatch.setenv("RADAR_RUNTIME_TOKEN", "test-token")
    calls = []

    def request(method, url, headers, timeout, **kwargs):
        calls.append((method, kwargs))
        if method == "GET":
            return _response(200, {"type": "file", "sha": "old-blob"})
        return _response(200, {"commit": {"sha": "commit-456"}})

    monkeypatch.setattr(runtime_store.requests, "request", request)
    assert runtime_store.upload_snapshot(archive) == "commit-456"
    assert calls[1][1]["json"]["sha"] == "old-blob"


def test_runtime_store_download_validates_before_replacing_destination(tmp_path, monkeypatch):
    archive = _snapshot(tmp_path, monkeypatch)
    monkeypatch.setenv("RADAR_RUNTIME_REPOSITORY", "owner/private-runtime")
    monkeypatch.setenv("RADAR_RUNTIME_TOKEN", "test-token")
    payload = base64.b64encode(archive.read_bytes()).decode()

    monkeypatch.setattr(
        runtime_store.requests, "request",
        lambda *args, **kwargs: _response(200, {
            "type": "file", "size": archive.stat().st_size, "content": payload,
        }),
    )
    destination = tmp_path / "download.zip"
    assert runtime_store.download_snapshot(destination) is True
    assert destination.read_bytes() == archive.read_bytes()


def test_runtime_store_missing_credentials_fails_closed(monkeypatch):
    monkeypatch.delenv("RADAR_RUNTIME_REPOSITORY", raising=False)
    monkeypatch.delenv("RADAR_RUNTIME_TOKEN", raising=False)
    with pytest.raises(runtime_store.RuntimeStoreError, match="RADAR_RUNTIME_REPOSITORY"):
        runtime_store._configuration()


def test_runtime_store_does_not_replace_destination_with_invalid_remote_data(tmp_path, monkeypatch):
    monkeypatch.setenv("RADAR_RUNTIME_REPOSITORY", "owner/private-runtime")
    monkeypatch.setenv("RADAR_RUNTIME_TOKEN", "test-token")
    destination = tmp_path / "download.zip"
    destination.write_bytes(b"previous-safe-file")
    bad = base64.b64encode(b"not a zip archive").decode()
    monkeypatch.setattr(
        runtime_store.requests, "request",
        lambda *args, **kwargs: _response(200, {
            "type": "file", "size": 18, "content": bad,
        }),
    )
    with pytest.raises(Exception):
        runtime_store.download_snapshot(destination)
    assert destination.read_bytes() == b"previous-safe-file"


def test_runtime_store_cli_imports_when_invoked_by_file_path():
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "scripts/runtime_store.py", "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Transferencia del snapshot runtime" in result.stdout
