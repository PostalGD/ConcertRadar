from datetime import datetime, timedelta, timezone

from src.main import (
    _clear_notification_retry,
    _notification_retry_due,
    _record_notification_failure,
)


def test_first_notification_failure_schedules_retry_after_15_minutes():
    state = {}
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    retry = _record_notification_failure(state, "event-1", now)

    assert retry["attempts"] == 1
    assert retry["next_attempt_at"] == "2026-12-30T12:15:00+00:00"
    assert _notification_retry_due(state, "event-1", now + timedelta(minutes=14)) is False
    assert _notification_retry_due(state, "event-1", now + timedelta(minutes=15)) is True


def test_notification_retry_uses_exponential_backoff():
    state = {}
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    first = _record_notification_failure(state, "event-1", now)
    second = _record_notification_failure(state, "event-1", now + timedelta(minutes=15))
    third = _record_notification_failure(state, "event-1", now + timedelta(minutes=45))

    assert first["attempts"] == 1
    assert second["attempts"] == 2
    assert second["next_attempt_at"] == "2026-12-30T12:45:00+00:00"
    assert third["attempts"] == 3
    assert third["next_attempt_at"] == "2026-12-30T13:45:00+00:00"


def test_notification_retry_delay_is_capped_at_24_hours():
    state = {"notification_retries": {"event-1": {"attempts": 10}}}
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    retry = _record_notification_failure(state, "event-1", now)

    assert retry["attempts"] == 11
    assert retry["next_attempt_at"] == "2026-12-31T12:00:00+00:00"


def test_notification_retry_is_due_immediately_without_retry_record():
    assert _notification_retry_due({}, "event-1")


def test_notification_retry_with_invalid_timestamp_fails_open_for_delivery():
    state = {
        "notification_retries": {
            "event-1": {"attempts": 2, "next_attempt_at": "not-a-date"}
        }
    }

    assert _notification_retry_due(state, "event-1")


def test_successful_notification_clears_retry_state():
    state = {
        "notification_retries": {
            "event-1": {"attempts": 3},
            "event-2": {"attempts": 1},
        }
    }

    _clear_notification_retry(state, "event-1")

    assert "event-1" not in state["notification_retries"]
    assert "event-2" in state["notification_retries"]


def test_clearing_last_retry_removes_empty_state_container():
    state = {"notification_retries": {"event-1": {"attempts": 1}}}

    _clear_notification_retry(state, "event-1")

    assert "notification_retries" not in state



def test_notification_retry_recovers_from_corrupt_attempt_counter():
    state = {
        "notification_retries": {
            "event-1": {"attempts": "corrupt", "next_attempt_at": "not-a-date"}
        }
    }
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    retry = _record_notification_failure(state, "event-1", now)

    assert retry["attempts"] == 1
    assert retry["next_attempt_at"] == "2026-12-30T12:15:00+00:00"
