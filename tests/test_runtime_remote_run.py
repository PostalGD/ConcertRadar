import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import runtime_remote_run


def test_remote_run_refuses_to_start_without_remote_snapshot(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(runtime_remote_run.runtime_store, "acquire_lock", lambda owner, run: "lock-sha")
    monkeypatch.setattr(runtime_remote_run.runtime_store, "download_snapshot", lambda destination: False)
    monkeypatch.setattr(runtime_remote_run.runtime_store, "release_lock", lambda sha, run: calls.append((sha, run)))
    monkeypatch.setattr(runtime_remote_run.subprocess, "run", lambda *a, **k: pytest.fail("crawler must not start"))
    assert runtime_remote_run.main() == 2
    assert calls == [("lock-sha", os.getenv("GITHUB_RUN_ID", "local"))]


def test_remote_run_restores_then_crawls_then_persists(tmp_path, monkeypatch):
    order = []
    monkeypatch.setattr(runtime_remote_run.runtime_store, "acquire_lock", lambda owner, run: "lock-sha")
    def download(destination):
        destination.write_bytes(b"fake-archive")
        order.append("download")
        return True
    monkeypatch.setattr(runtime_remote_run.runtime_store, "download_snapshot", download)
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "inspect_snapshot", lambda path: (
        {}, {"events.json": json.dumps({"events": [1, 2]}).encode(), "bands.json": json.dumps({"bands": [1]}).encode()}
    ))
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "restore_snapshot", lambda *a, **k: order.append("restore"))
    monkeypatch.setattr(runtime_remote_run.subprocess, "run", lambda *a, **k: (order.append("crawl") or SimpleNamespace(returncode=0)))
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "export_snapshot", lambda path: (path.write_bytes(b"archive") or {}))
    monkeypatch.setattr(runtime_remote_run.runtime_store, "upload_snapshot", lambda *a, **k: (order.append("upload") or "commit"))
    monkeypatch.setattr(runtime_remote_run.runtime_store, "release_lock", lambda *a: order.append("release"))
    assert runtime_remote_run.main() == 0
    assert order == ["download", "restore", "crawl", "upload", "release"]


def test_remote_run_does_not_upload_after_crawler_failure(monkeypatch):
    order = []
    monkeypatch.setattr(runtime_remote_run.runtime_store, "acquire_lock", lambda *a: "lock-sha")
    monkeypatch.setattr(runtime_remote_run.runtime_store, "download_snapshot", lambda path: (path.write_bytes(b"archive") or True))
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "inspect_snapshot", lambda path: (
        {}, {"events.json": b'{"events":[]}', "bands.json": b'{"bands":[]}'}
    ))
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "restore_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(runtime_remote_run.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=3))
    monkeypatch.setattr(runtime_remote_run.runtime_snapshot, "export_snapshot", lambda *a: pytest.fail("must not export failed run"))
    monkeypatch.setattr(runtime_remote_run.runtime_store, "upload_snapshot", lambda *a: pytest.fail("must not upload failed run"))
    monkeypatch.setattr(runtime_remote_run.runtime_store, "release_lock", lambda *a: order.append("release"))
    assert runtime_remote_run.main() == 3
    assert order == ["release"]
