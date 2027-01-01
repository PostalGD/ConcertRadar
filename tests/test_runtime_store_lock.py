import base64

import pytest

from scripts import runtime_store


class Response:
    def __init__(self, status, payload):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.payload = payload

    def json(self):
        return self.payload


def _configure(monkeypatch):
    monkeypatch.setenv("RADAR_RUNTIME_REPOSITORY", "owner/private-runtime")
    monkeypatch.setenv("RADAR_RUNTIME_TOKEN", "test-token")


def test_runtime_lock_is_created_atomically_and_returns_blob_sha(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def request(method, url, headers, timeout, **kwargs):
        calls.append((method, url, kwargs))
        return Response(201, {"content": {"sha": "lock-blob-sha"}})

    monkeypatch.setattr(runtime_store.requests, "request", request)
    assert runtime_store.acquire_lock("owner", "run-123") == "lock-blob-sha"
    assert calls[0][0] == "PUT"
    assert calls[0][1].endswith("/runtime/.radar.lock")
    lock_text = base64.b64decode(calls[0][2]["json"]["content"]).decode()
    assert "owner=owner" in lock_text
    assert "run_id=run-123" in lock_text


def test_runtime_lock_conflict_fails_closed(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        runtime_store.requests, "request",
        lambda *args, **kwargs: Response(409, {}),
    )
    with pytest.raises(runtime_store.RuntimeStoreError, match="Ya existe un lock"):
        runtime_store.acquire_lock("owner", "run-456")


def test_runtime_lock_release_uses_acquired_sha(monkeypatch):
    _configure(monkeypatch)
    calls = []

    def request(method, url, headers, timeout, **kwargs):
        calls.append((method, kwargs))
        return Response(200, {"commit": {"sha": "release-commit"}})

    monkeypatch.setattr(runtime_store.requests, "request", request)
    runtime_store.release_lock("lock-blob-sha", "run-123")
    assert calls[0][0] == "DELETE"
    assert calls[0][1]["json"]["sha"] == "lock-blob-sha"


def test_runtime_lock_422_conflict_fails_closed(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        runtime_store.requests, "request",
        lambda *args, **kwargs: Response(422, {}),
    )
    with pytest.raises(runtime_store.RuntimeStoreError, match="Ya existe un lock"):
        runtime_store.acquire_lock("owner", "run-789")
