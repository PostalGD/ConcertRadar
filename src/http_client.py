"""Shared bounded HTTP client for public-source ingestion."""

from __future__ import annotations

import feedparser
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

HTTP_USER_AGENT = "RadarConciertosBot/1.0 (personal non-commercial)"

_RETRY_POLICY = Retry(
    total=3,
    connect=2,
    read=1,
    status=2,
    backoff_factor=0.4,
    # A 429 may include a long Retry-After value; do not sleep inside the
    # crawler. Let the source/provider layer record the failure and retry later.
    status_forcelist=(500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=False,
    backoff_max=2,
    raise_on_status=False,
)


def build_session() -> requests.Session:
    """Create an isolated session with bounded retries for transient GET failures."""
    session = requests.Session()
    session.headers.update({"User-Agent": HTTP_USER_AGENT})
    adapter = HTTPAdapter(max_retries=_RETRY_POLICY, pool_connections=4, pool_maxsize=8)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def request_get(url: str, *, timeout: float = 12, headers: dict | None = None, params: dict | None = None):
    """Perform a GET with an explicit timeout and conservative transient retries."""
    with build_session() as session:
        return session.get(url, timeout=timeout, headers=headers, params=params)


def parse_feed_url(url: str, *, timeout: float = 15):
    """Download an RSS/Atom feed through the shared retrying HTTP client, then parse bytes.

    Raises requests.RequestException for failed HTTP downloads so callers can retain
    their existing retry/cadence behavior instead of acknowledging unavailable feeds.
    """
    response = request_get(url, timeout=timeout)
    response.raise_for_status()
    return feedparser.parse(response.content)
