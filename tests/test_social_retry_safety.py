from types import SimpleNamespace

import src.sources.social_and_video as social


class DummyQuota:
    def __init__(self):
        self.checked = []
        self.usage = []

    def can_use(self, service, amount=1):
        return True

    def record_usage(self, service, amount=1):
        self.usage.append((service, amount))

    def mark_checked(self, entity_id, source):
        self.checked.append((entity_id, source))


class FailedAI:
    text_extraction_available = True

    def extract_events_from_text(self, **kwargs):
        return [], None


class EmptySuccessAI:
    text_extraction_available = True

    def extract_events_from_text(self, **kwargs):
        return [], "ollama-qwen3-4b"


def _youtube_responses():
    channel = SimpleNamespace(
        status_code=200,
        json=lambda: {"items": [{
            "contentDetails": {"relatedPlaylists": {"uploads": "uploads-id"}}
        }]},
    )
    playlist = SimpleNamespace(
        status_code=200,
        json=lambda: {"items": [{
            "snippet": {
                "resourceId": {"videoId": "video-1"},
                "title": "2027 Tour dates announced",
                "description": "Live shows in Europe",
            }
        }]},
    )
    return channel, playlist


def test_youtube_candidates_are_not_hashed_when_ai_provider_fails(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    responses = iter(_youtube_responses())
    monkeypatch.setattr(social.requests, "get", lambda *args, **kwargs: next(responses))
    state = {}
    quota = DummyQuota()

    events = social.fetch_youtube_events(
        {
            "id": "band",
            "name": "Band",
            "sources": {"youtube_channel_id": "UC" + "a" * 22},
        },
        ["GLOBAL"], state, quota, FailedAI(),
    )

    assert events == []
    assert state.get("page_hashes", {}) == {}
    assert quota.checked == []


def test_youtube_candidates_are_committed_after_valid_empty_ai_result(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    responses = iter(_youtube_responses())
    monkeypatch.setattr(social.requests, "get", lambda *args, **kwargs: next(responses))
    state = {}
    quota = DummyQuota()

    events = social.fetch_youtube_events(
        {
            "id": "band",
            "name": "Band",
            "sources": {"youtube_channel_id": "UC" + "a" * 22},
        },
        ["GLOBAL"], state, quota, EmptySuccessAI(),
    )

    assert events == []
    assert len(state["page_hashes"]) == 1
    assert quota.checked == [("band", "youtube")]


def test_bluesky_posts_are_not_hashed_when_ai_provider_fails(monkeypatch):
    monkeypatch.setattr(
        social, "request_get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {"feed": [{
                "post": {
                    "uri": "at://did:plc:test/app.bsky.feed.post/1",
                    "record": {"text": "2027 tour dates announced, live in Berlin"},
                }
            }]},
        ),
    )
    state = {}
    quota = DummyQuota()

    events = social.fetch_bluesky_events(
        {"id": "band", "name": "Band", "sources": {"bluesky_handle": "band.example"}},
        ["GLOBAL"], state, quota, FailedAI(),
    )

    assert events == []
    assert state.get("page_hashes", {}) == {}
    assert quota.checked == []


def test_bluesky_posts_are_committed_after_valid_empty_ai_result(monkeypatch):
    monkeypatch.setattr(
        social, "request_get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {"feed": [{
                "post": {
                    "uri": "at://did:plc:test/app.bsky.feed.post/1",
                    "record": {"text": "2027 tour dates announced, live in Berlin"},
                }
            }]},
        ),
    )
    state = {}
    quota = DummyQuota()

    events = social.fetch_bluesky_events(
        {"id": "band", "name": "Band", "sources": {"bluesky_handle": "band.example"}},
        ["GLOBAL"], state, quota, EmptySuccessAI(),
    )

    assert events == []
    assert len(state["page_hashes"]) == 1
    assert quota.checked == [("band", "bluesky")]
