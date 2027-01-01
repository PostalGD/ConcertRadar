from datetime import datetime, timedelta, timezone

from src.main import (
    _deliver_pending_notifications,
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



def test_delivery_skips_cancelled_and_already_notified_events():
    state = {}
    sent = []
    events = [
        {"event_key": "cancelled", "status": "cancelled", "band_name": "A"},
        {"event_key": "already", "notified": True, "band_name": "B"},
        {"event_key": "new", "band_name": "C"},
    ]

    count = _deliver_pending_notifications(
        events,
        state,
        send_message=lambda message: sent.append(message) or True,
        sleep=lambda seconds: None,
    )

    assert count == 1
    assert len(sent) == 1
    assert events[2]["notified"] is True


def test_failed_delivery_is_scheduled_and_not_marked_notified():
    state = {}
    event = {"event_key": "event-1", "band_name": "Band"}

    count = _deliver_pending_notifications(
        [event],
        state,
        send_message=lambda message: False,
        sleep=lambda seconds: None,
    )

    assert count == 0
    assert event.get("notified", False) is False
    assert state["notification_retries"]["event-1"]["attempts"] == 1


def test_delivery_respects_telegram_message_pacing(monkeypatch):
    import src.main as main

    ticks = iter([100.0, 100.2, 100.2])
    monkeypatch.setattr(main.time, "perf_counter", lambda: next(ticks))
    sleeps = []
    events = [
        {"event_key": "one", "band_name": "Band One"},
        {"event_key": "two", "band_name": "Band Two"},
    ]

    count = _deliver_pending_notifications(
        events,
        {},
        send_message=lambda message: True,
        sleep=sleeps.append,
        min_interval_seconds=1.0,
    )

    assert count == 2
    assert len(sleeps) == 1
    assert abs(sleeps[0] - 0.8) < 1e-9
    assert all(event["notified"] for event in events)


def test_delivery_does_not_retry_until_backoff_expires():
    now = datetime.now(timezone.utc)
    state = {
        "notification_retries": {
            "event-1": {
                "attempts": 1,
                "next_attempt_at": (now + timedelta(hours=1)).isoformat(),
            }
        }
    }
    sent = []
    event = {"event_key": "event-1", "band_name": "Band"}

    count = _deliver_pending_notifications(
        [event],
        state,
        send_message=lambda message: sent.append(message) or True,
        sleep=lambda seconds: None,
    )

    assert count == 0
    assert sent == []
    assert event.get("notified", False) is False



def test_large_notification_backlog_is_sent_as_one_digest():
    events = [
        {
            "event_key": f"event-{index}",
            "band_name": f"Band {index}",
            "date_local": "2027-06-01",
            "venue": "Sala",
            "city": "Madrid",
            "country_code": "ES",
        }
        for index in range(40)
    ]
    sent = []

    count = _deliver_pending_notifications(
        events,
        {},
        send_message=lambda message: sent.append(message) or True,
        sleep=lambda seconds: None,
    )

    assert count == 40
    assert len(sent) == 1
    assert "40 conciertos nuevos o pendientes" in sent[0]
    assert "y 26 más" in sent[0]
    assert "postalgd.github.io/ConcertRadar" in sent[0]
    assert all(event["notified"] for event in events)


def test_failed_digest_keeps_every_event_retryable():
    events = [
        {"event_key": f"event-{index}", "band_name": f"Band {index}"}
        for index in range(8)
    ]
    state = {}

    count = _deliver_pending_notifications(
        events,
        state,
        send_message=lambda message: False,
        sleep=lambda seconds: None,
    )

    assert count == 0
    assert all(not event.get("notified", False) for event in events)
    assert set(state["notification_retries"]) == {event["event_key"] for event in events}


def test_small_notification_batch_remains_individual():
    events = [
        {"event_key": f"event-{index}", "band_name": f"Band {index}"}
        for index in range(3)
    ]
    sent = []

    count = _deliver_pending_notifications(
        events,
        {},
        send_message=lambda message: sent.append(message) or True,
        sleep=lambda seconds: None,
    )

    assert count == 3
    assert len(sent) == 3
