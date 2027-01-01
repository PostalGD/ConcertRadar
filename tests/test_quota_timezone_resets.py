from datetime import datetime, timezone

from src.quota_manager import QuotaManager


def test_google_daily_quotas_reset_at_midnight_pacific_not_utc():
    start = datetime(2026, 12, 31, 6, 59, tzinfo=timezone.utc)
    state = {
        "quotas": {
            "daily_counts": {
                "youtube_units": 9000,
                "youtube_search": 80,
                "gemini": 70,
                "cloudflare": 50,
                "groq": 40,
                "ticketmaster": 100,
                "tinyfetch": 10,
                "resend": 0,
            },
            "daily_reset_dates": {
                "youtube_units": "2026-12-30",
                "youtube_search": "2026-12-30",
                "gemini": "2026-12-30",
                "cloudflare": "2026-12-30",
                "groq": "2026-12-30",
                "ticketmaster": "2026-12-30",
                "tinyfetch": "2026-12-30",
                "resend": "2026-12-30",
            },
            "monthly_counts": {},
            "monthly_reset_month": "2026-12",
        }
    }
    manager = object.__new__(QuotaManager)
    manager.state = state

    manager._reset_if_needed(now=start)

    # 06:59 UTC is still 22:59 on the previous day in Pacific time.
    assert state["quotas"]["daily_counts"]["youtube_units"] == 9000
    assert state["quotas"]["daily_counts"]["gemini"] == 70
    # UTC-based providers have already entered the next day.
    assert state["quotas"]["daily_counts"]["cloudflare"] == 0

    manager._reset_if_needed(now=datetime(2026, 12, 31, 8, 1, tzinfo=timezone.utc))

    assert state["quotas"]["daily_counts"]["youtube_units"] == 0
    assert state["quotas"]["daily_counts"]["youtube_search"] == 0
    assert state["quotas"]["daily_counts"]["gemini"] == 0


def test_legacy_quota_migration_preserves_existing_daily_usage():
    state = {
        "quotas": {
            "daily_reset_date": "2026-12-30",
            "daily_counts": {"groq": 42, "youtube_units": 900},
            "monthly_counts": {},
        }
    }

    manager = QuotaManager(state)

    assert manager.state["quotas"]["daily_counts"]["groq"] == 42
    assert manager.state["quotas"]["daily_counts"]["youtube_units"] == 900
    assert manager.state["quotas"]["daily_reset_dates"]["groq"]
    assert manager.state["quotas"]["daily_reset_dates"]["youtube_units"]
