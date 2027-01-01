import json

from src.push_notifications import deliver_push_notifications


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP error")
    def json(self):
        return self.payload


class FakeHttp:
    def __init__(self, subscriptions):
        self.subscriptions = subscriptions
        self.deleted = []
    def get(self, *args, **kwargs):
        return FakeResponse({"subscriptions": self.subscriptions})
    def delete(self, url, **kwargs):
        self.deleted.append(url)
        return FakeResponse({"ok": True})


def _configure(monkeypatch):
    monkeypatch.setenv("RADAR_PUSH_API_URL", "https://radar-push.example.workers.dev")
    monkeypatch.setenv("RADAR_PUSH_API_TOKEN", "test-token")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "private-test-key")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:test@example.com")


def _event():
    return {"event_key": "event-1", "band_id": "band-a", "band_name": "Band A", "date_local": "2027-05-01", "city": "Berlin"}


def test_push_sends_only_to_matching_favorite_and_is_idempotent(monkeypatch):
    _configure(monkeypatch)
    http = FakeHttp([{
        "endpoint_hash": "a" * 64, "endpoint": "https://push.example/sub",
        "p256dh": "p256", "auth": "auth", "mode": "favorites",
        "band_ids": json.dumps(["band-a"])
    }])
    calls = []
    def sender(**kwargs): calls.append(kwargs)
    state = {}
    first = deliver_push_notifications([_event()], state, http=http, webpush_sender=sender)
    second = deliver_push_notifications([_event()], state, http=http, webpush_sender=sender)
    assert first["sent"] == 1
    assert second["sent"] == 0
    assert len(calls) == 1
    assert json.loads(calls[0]["data"])["event_key"] == "event-1"


def test_push_skips_non_favorite_and_sends_all_mode(monkeypatch):
    _configure(monkeypatch)
    rows = [
        {"endpoint_hash": "a" * 64, "endpoint": "https://push.example/a", "p256dh": "p", "auth": "a", "mode": "favorites", "band_ids": "[]"},
        {"endpoint_hash": "b" * 64, "endpoint": "https://push.example/b", "p256dh": "p", "auth": "a", "mode": "all", "band_ids": "[]"},
    ]
    calls = []
    result = deliver_push_notifications([_event()], {}, http=FakeHttp(rows), webpush_sender=lambda **kw: calls.append(kw))
    assert result["sent"] == 1
    assert result["skipped"] == 1
    assert len(calls) == 1


def test_push_does_not_send_without_configuration(monkeypatch):
    for key in ("RADAR_PUSH_API_URL", "RADAR_PUSH_API_TOKEN", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(key, raising=False)
    result = deliver_push_notifications([_event()], {})
    assert result["configured"] is False
    assert result["sent"] == 0


def test_push_removes_expired_subscriptions(monkeypatch):
    _configure(monkeypatch)
    row = {"endpoint_hash": "c" * 64, "endpoint": "https://push.example/c", "p256dh": "p", "auth": "a", "mode": "all", "band_ids": "[]"}
    http = FakeHttp([row])
    class Expired(Exception):
        response = type("Response", (), {"status_code": 410})()
    def sender(**kwargs): raise Expired()
    result = deliver_push_notifications([_event()], {}, http=http, webpush_sender=sender)
    assert result["failed"] == 1
    assert http.deleted == [f"https://radar-push.example.workers.dev/api/subscriptions/{'c' * 64}"]
