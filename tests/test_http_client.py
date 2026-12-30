from src.http_client import build_session


def test_http_session_retries_transient_get_statuses():
    session = build_session()
    try:
        retry = session.get_adapter("https://").max_retries
        assert retry.total == 2
        assert retry.connect == 2
        assert retry.read == 0
        assert retry.status == 2
        assert set(retry.status_forcelist) == {500, 502, 503, 504}
        assert retry.allowed_methods == frozenset({"GET"})
        assert retry.respect_retry_after_header is False
        assert retry.backoff_max == 2
    finally:
        session.close()


def test_http_session_sets_project_user_agent_and_connection_pool():
    session = build_session()
    try:
        assert session.headers["User-Agent"] == "RadarConciertosBot/1.0 (personal non-commercial)"
        adapter = session.get_adapter("https://")
        assert adapter._pool_connections == 4
        assert adapter._pool_maxsize == 8
    finally:
        session.close()


def test_parse_feed_url_downloads_bytes_through_shared_client(monkeypatch):
    from src import http_client

    class Response:
        content = b"<rss><channel><title>Test</title></channel></rss>"
        raised = False

        def raise_for_status(self):
            self.raised = True

    response = Response()
    requests_seen = []
    parsed = object()
    monkeypatch.setattr(
        http_client,
        "request_get",
        lambda url, timeout: requests_seen.append((url, timeout)) or response,
    )
    monkeypatch.setattr(
        http_client.feedparser,
        "parse",
        lambda content: parsed if content == response.content else None,
    )

    result = http_client.parse_feed_url("https://feeds.example/rss", timeout=9)

    assert result is parsed
    assert response.raised is True
    assert requests_seen == [("https://feeds.example/rss", 9)]


def test_parse_feed_url_propagates_http_errors_for_retry_logic(monkeypatch):
    import requests
    from src import http_client

    class Response:
        content = b""

        def raise_for_status(self):
            raise requests.HTTPError("503 unavailable")

    monkeypatch.setattr(http_client, "request_get", lambda *args, **kwargs: Response())

    import pytest
    with pytest.raises(requests.HTTPError, match="503 unavailable"):
        http_client.parse_feed_url("https://feeds.example/rss")
