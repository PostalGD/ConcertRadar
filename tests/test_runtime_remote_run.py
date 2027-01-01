import os
from subprocess import TimeoutExpired

import pytest

from scripts import runtime_remote_run


def _manifest(event_hash="new-events", state_hash="new-state", bands_hash="new-bands"):
    return {"files": {
        "events.json": {"sha256": event_hash},
        "state.json": {"sha256": state_hash},
        "bands.json": {"sha256": bands_hash},
    }}


def _configure(monkeypatch, return_code=0, export_manifest=None):
    monkeypatch.setenv("GITHUB_REPOSITORY", "PostalGD/ConcertRadar")
    monkeypatch.setenv("GITHUB_RUN_ID", "test-run-1")
    monkeypatch.setenv("RADAR_REMOTE_CHECKPOINT_SECONDS", "60")
    payloads = {"events.json": b'{"events": []}', "bands.json": b'{"bands": []}'}
    remote_manifest = _manifest("old-events", "old-state", "old-bands")
    monkeypatch.setattr(runtime_remote_run.runtime_store, "acquire_lock", lambda owner, run: "lock-sha")
    monkeypatch.setattr(runtime_remote_run.runtime_store, "download_snapshot", lambda destination: True)
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "inspect_snapshot", lambda path: (remote_manifest, payloads))
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "restore_snapshot", lambda *a, **k: {"valid": True})
    exports = []
    def export(destination):
        exports.append(destination)
        return export_manifest or _manifest()
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "export_snapshot", export)
    uploads = []
    monkeypatch.setattr(runtime_remote_run.runtime_store, "upload_snapshot", lambda *a, **k: (uploads.append(a[1] if len(a) > 1 else k.get("message")) or "private-commit"))
    released = []
    monkeypatch.setattr(runtime_remote_run.runtime_store, "release_lock", lambda sha, run: released.append((sha, run)))

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            self.wait_calls = 0
        def wait(self, timeout=None):
            self.wait_calls += 1
            if self.wait_calls == 1:
                raise TimeoutExpired("radar", timeout)
            return return_code

    monkeypatch.setattr(runtime_remote_run.subprocess, "Popen", FakeProcess)
    return exports, uploads, released


def test_remote_run_refuses_to_start_without_remote_snapshot(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime_remote_run.runtime_store, "acquire_lock", lambda owner, run: "lock-sha")
    monkeypatch.setattr(runtime_remote_run.runtime_store, "download_snapshot", lambda destination: False)
    monkeypatch.setattr(runtime_remote_run.runtime_store, "release_lock", lambda sha, run: calls.append((sha, run)))
    monkeypatch.setattr(runtime_remote_run.subprocess, "Popen", lambda *a, **k: pytest.fail("crawler must not start"))
    assert runtime_remote_run.main() == 2
    assert calls == [("lock-sha", os.getenv("GITHUB_RUN_ID", "local"))]


def test_remote_run_publishes_changed_intermediate_checkpoint(monkeypatch):
    exports, uploads, released = _configure(monkeypatch)
    assert runtime_remote_run.main() == 0
    assert len(exports) == 2  # intermediate checkpoint plus final unchanged check
    assert len(uploads) == 1
    assert "intermedio" in uploads[0]
    assert released == [("lock-sha", "test-run-1")]


def test_remote_run_publishes_latest_completed_checkpoint_after_crawler_failure(monkeypatch):
    exports, uploads, released = _configure(monkeypatch, return_code=7)
    assert runtime_remote_run.main() == 7
    assert len(exports) == 2
    assert len(uploads) == 1
    assert "intermedio" in uploads[0]
    assert released == [("lock-sha", "test-run-1")]


def test_remote_run_skips_upload_when_snapshot_did_not_change(monkeypatch):
    unchanged = _manifest("old-events", "old-state", "old-bands")
    exports, uploads, released = _configure(monkeypatch, export_manifest=unchanged)
    assert runtime_remote_run.main() == 0
    assert len(exports) == 2  # intermediate and final verification, both unchanged
    assert uploads == []
    assert released == [("lock-sha", "test-run-1")]


@pytest.mark.parametrize("value,expected", [("30", 60), ("180", 180), ("3600", 900), ("bad", 180)])
def test_remote_checkpoint_interval_is_bounded(value, expected, monkeypatch):
    monkeypatch.setenv("RADAR_REMOTE_CHECKPOINT_SECONDS", value)
    assert runtime_remote_run._checkpoint_interval_seconds() == expected
