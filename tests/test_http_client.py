from src.http_client import build_session


def test_http_session_retries_transient_get_statuses():
    session = build_session()
    try:
        retry = session.get_adapter("https://").max_retries
        assert retry.total == 2
        assert retry.connect == 2
        assert retry.read == 0
        assert retry.status == 2
        assert retry.status_forcelist == frozenset({429, 500, 502, 503, 504})
        assert retry.allowed_methods == frozenset({"GET"})
        assert retry.respect_retry_after_header is True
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
