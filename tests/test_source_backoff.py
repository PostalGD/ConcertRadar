from datetime import datetime, timedelta, timezone

from src.main import _run_source, _source_is_due
from src.quota_manager import QuotaManager


def test_source_without_acknowledgement_is_partial_and_gets_backoff():
    state = {
        "last_checked": {
            "band": {"ticketmaster": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()}
        }
    }
    quota = QuotaManager(state)

    result = _run_source(
        "Ticketmaster",
        lambda: [],
        False,
        state,
        "band",
        "ticketmaster",
    )

    assert result == []
    record = state["source_health"]["band"]["ticketmaster"]
    assert record["status"] == "partial"
    assert record["failure_count"] == 1
    assert _source_is_due(quota, "band", "ticketmaster", 24, force=False) is False
    assert _source_is_due(quota, "band", "ticketmaster", 24, force=True) is True


def test_source_acknowledgement_clears_failure_state():
    state = {
        "last_checked": {
            "band": {"ticketmaster": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()}
        },
        "source_health": {
            "band": {
                "ticketmaster": {
                    "status": "partial",
                    "failure_count": 3,
                    "last_attempt_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
                }
            }
        },
    }
    quota = QuotaManager(state)

    result = _run_source(
        "Ticketmaster",
        lambda: quota.mark_checked("band", "ticketmaster") or [],
        False,
        state,
        "band",
        "ticketmaster",
    )

    assert result == []
    record = state["source_health"]["band"]["ticketmaster"]
    assert record["status"] == "completed"
    assert record["failure_count"] == 0
    assert _source_is_due(quota, "band", "ticketmaster", 24, force=False) is False


def test_source_backoff_grows_with_consecutive_failures():
    quota = QuotaManager({
        "last_checked": {
            "band": {"official_site": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()}
        },
        "source_health": {
            "band": {
                "official_site": {
                    "status": "error",
                    "failure_count": 2,
                    "last_attempt_at": (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(),
                }
            }
        },
    })

    # Second consecutive failure has a 30-minute retry delay.
    assert _source_is_due(quota, "band", "official_site", 24, force=False) is False
