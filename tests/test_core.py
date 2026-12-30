from src.utils import deduplicate_and_merge_events, make_event_key
from src.quota_manager import QuotaManager


def event(**overrides):
    base = {
        "event_key": make_event_key("band", "2027-06-10", "Madrid"),
        "band_id": "band", "band_name": "Band", "date_local": "2027-06-10",
        "city": "Madrid", "venue": None, "status": "announced", "notified": False,
    }
    base.update(overrides)
    return base


def test_merge_updates_status_and_details_without_duplicate():
    old = event()
    incoming = event(status="cancelled", venue="Sala A", ticket_url="https://tickets.example")
    merged, new = deduplicate_and_merge_events([old], [incoming])
    assert len(merged) == 1
    assert new == []
    assert merged[0]["status"] == "cancelled"
    assert merged[0]["venue"] == "Sala A"
    assert merged[0]["ticket_url"] == "https://tickets.example"


def test_legacy_event_key_is_migrated_when_venue_becomes_known():
    old = event()
    incoming = event(venue="Sala A")
    merged, _ = deduplicate_and_merge_events([old], [incoming])
    assert len(merged) == 1
    assert merged[0]["event_key"].endswith("|sala a")


def test_cancelled_status_is_not_downgraded_by_stale_announcement():
    old = event(status="cancelled")
    incoming = event(status="announced")
    merged, _ = deduplicate_and_merge_events([old], [incoming])
    assert merged[0]["status"] == "cancelled"


def test_unknown_quota_service_fails_closed():
    manager = QuotaManager({})
    assert manager.can_use("unregistered_provider") is False
