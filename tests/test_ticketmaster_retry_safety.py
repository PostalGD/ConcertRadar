from types import SimpleNamespace

import src.sources.ticketmaster as ticketmaster


class DummyQuota:
    def __init__(self):
        self.usage = 0
        self.checked = []

    def can_use(self, service, amount=1):
        return True

    def record_usage(self, service, amount=1):
        self.usage += amount

    def mark_checked(self, entity_id, source):
        self.checked.append((entity_id, source))


def test_ticketmaster_http_failure_counts_request_but_does_not_advance_cadence(monkeypatch):
    monkeypatch.setenv("TICKETMASTER_API_KEY", "test-key")
    monkeypatch.setattr(ticketmaster, "_last_request_at", None)
    monkeypatch.setattr(
        ticketmaster.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(status_code=503),
    )
    quota = DummyQuota()

    events = ticketmaster.fetch_ticketmaster_events(
        {"id": "band", "name": "Band", "external_ids": {}},
        ["GLOBAL"], quota,
    )

    assert events == []
    assert quota.usage == 1
    assert quota.checked == []


def test_ticketmaster_success_advances_cadence_even_with_no_matching_events(monkeypatch):
    monkeypatch.setenv("TICKETMASTER_API_KEY", "test-key")
    monkeypatch.setattr(ticketmaster, "_last_request_at", None)
    monkeypatch.setattr(
        ticketmaster.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {},
        ),
    )
    quota = DummyQuota()

    events = ticketmaster.fetch_ticketmaster_events(
        {"id": "band", "name": "Band", "external_ids": {}},
        ["GLOBAL"], quota,
    )

    assert events == []
    assert quota.usage == 1
    assert quota.checked == [("band", "ticketmaster")]
