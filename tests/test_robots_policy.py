from types import SimpleNamespace

import src.utils as utils


def _clear_robots_cache():
    utils._ROBOTS_CACHE.clear()
    utils._ROBOTS_ORIGIN_LOCKS.clear()


def test_robots_policy_is_cached_per_origin_and_applied_per_url(monkeypatch):
    _clear_robots_cache()
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            status_code=200,
            text="User-agent: *\nDisallow: /private\nAllow: /tour",
        )

    monkeypatch.setattr(utils, "request_get", fake_get)

    assert utils.check_robots_txt_status("https://band.example/tour") == "allowed"
    assert utils.check_robots_txt_status("https://band.example/private") == "blocked"
    assert calls == ["https://band.example/robots.txt"]


def test_robots_404_is_unavailable_policy_and_allows_crawl(monkeypatch):
    _clear_robots_cache()
    calls = []
    monkeypatch.setattr(
        utils,
        "request_get",
        lambda url, **kwargs: calls.append(url) or SimpleNamespace(status_code=404, text=""),
    )

    assert utils.check_robots_txt_status("https://band.example/tour") == "allowed"
    assert utils.check_robots_txt("https://band.example/shows") is True
    assert calls == ["https://band.example/robots.txt"]


def test_robots_server_failure_fails_closed_and_is_short_cached(monkeypatch):
    _clear_robots_cache()
    calls = []
    monkeypatch.setattr(
        utils,
        "request_get",
        lambda url, **kwargs: calls.append(url) or SimpleNamespace(status_code=503, text=""),
    )

    assert utils.check_robots_txt_status("https://band.example/tour") == "unavailable"
    assert utils.check_robots_txt("https://band.example/shows") is False
    assert calls == ["https://band.example/robots.txt"]


def test_robots_forbidden_policy_blocks_crawl(monkeypatch):
    _clear_robots_cache()
    monkeypatch.setattr(
        utils,
        "request_get",
        lambda *args, **kwargs: SimpleNamespace(status_code=403, text=""),
    )

    assert utils.check_robots_txt_status("https://band.example/tour") == "blocked"
