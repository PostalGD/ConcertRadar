"""Public YouTube channel Atom ingestion without YouTube Data API credentials."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlparse

from src.http_client import parse_feed_url, request_get
from src.utils import (
    compute_hash, has_tour_keywords, is_excluded, make_event_key,
    region_matches, utc_now_iso,
)


_CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")


class _FeedLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.channel_id = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "link":
            return
        values = {key.lower(): value for key, value in attrs if key}
        rel = set((values.get("rel") or "").lower().split())
        mime = (values.get("type") or "").lower().split(";", 1)[0]
        href = values.get("href") or ""
        parsed = urlparse(href)
        ids = parse_qs(parsed.query).get("channel_id", [])
        if (
            "alternate" in rel
            and mime in {"application/rss+xml", "application/atom+xml"}
            and parsed.scheme == "https"
            and parsed.netloc == "www.youtube.com"
            and ids
            and _CHANNEL_ID.fullmatch(ids[0])
        ):
            self.channel_id = ids[0]


def _resolve_channel_id(band: dict, state: dict) -> str | None:
    sources = band.get("sources") or {}
    configured = sources.get("youtube_channel_id")
    if isinstance(configured, str) and _CHANNEL_ID.fullmatch(configured):
        return configured

    cache = state.setdefault("youtube_channel_ids", {})
    cached = cache.get(band.get("id"))
    if isinstance(cached, str) and _CHANNEL_ID.fullmatch(cached):
        return cached
    if isinstance(cached, dict) and isinstance(cached.get("channel_id"), str):
        if _CHANNEL_ID.fullmatch(cached["channel_id"]):
            return cached["channel_id"]

    handle = sources.get("youtube_handle")
    if not isinstance(handle, str) or not re.fullmatch(r"@?[A-Za-z0-9._-]{1,100}", handle.strip()):
        return None
    response = request_get(f"https://www.youtube.com/{handle.strip()}", timeout=12)
    if response.status_code != 200:
        raise RuntimeError(f"YouTube channel page returned HTTP {response.status_code}")

    parser = _FeedLinkParser()
    parser.feed(response.text or "")
    channel_id = parser.channel_id
    if not channel_id:
        canonical = re.search(
            r"https://www\.youtube\\.com/channel/(UC[A-Za-z0-9_-]{22})",
            response.text or "",
        )
        channel_id = canonical.group(1) if canonical else None
    if not isinstance(channel_id, str) or not _CHANNEL_ID.fullmatch(channel_id):
        return None
    cache[band["id"]] = {"channel_id": channel_id, "resolved_at": utc_now_iso()}
    return channel_id


def fetch_youtube_rss_events(
    band: dict, watch_regions: list[str], state: dict, quota, ai_router
) -> list[dict[str, Any]]:
    """Read up to 15 recent uploads and extract explicit concert announcements."""
    sources = band.get("sources") or {}
    if not (sources.get("youtube_channel_id") or sources.get("youtube_handle")):
        return []
    if not ai_router.text_extraction_available:
        return []

    try:
        channel_id = _resolve_channel_id(band, state)
        if not channel_id:
            return []
        feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
        feed = parse_feed_url(feed_url)
    except Exception:
        # A transient YouTube/HTTP failure must not stop the rest of the crawl
        # or advance this source's cadence.
        return []
    page_hashes = state.setdefault("page_hashes", {})
    pending = []
    for entry in (feed.entries or [])[:15]:
        title = str(entry.get("title") or "")
        description = str(entry.get("media_description") or entry.get("summary") or "")
        text = f"{title}\\n{description}"
        if is_excluded(text, band.get("exclude_keywords")) or not has_tour_keywords(text):
            continue
        video_id = str(entry.get("yt_videoid") or "")
        link = str(entry.get("link") or "")
        key = f"youtube-rss:{band['id']}:{compute_hash(video_id or link or text)}"
        if key not in page_hashes:
            pending.append((title, description[:500], link, key))

    if not pending:
        quota.mark_checked(band["id"], "youtube_rss")
        return []

    snippets = [f"- {title} ({link}): {description}" for title, description, link, _ in pending]
    extracted, provider = ai_router.extract_events_from_text(
        band_name=band["name"], raw_text="\\n".join(snippets),
        exclude_keywords=band.get("exclude_keywords"),
    )
    if provider is None:
        return []

    source_url = next((item[2] for item in pending if item[2]), feed_url)
    events = []
    for item in extracted:
        if not item.get("date_local") or not item.get("city"):
            continue
        country = item.get("country_code")
        if not region_matches(country, watch_regions):
            continue
        events.append({
            "event_key": make_event_key(band["id"], item["date_local"], item["city"]),
            "band_id": band["id"], "band_name": band["name"],
            "date_local": item["date_local"], "time_local": item.get("time_local"),
            "timezone": item.get("timezone"), "venue": item.get("venue"),
            "venue_address": item.get("venue_address"), "city": item["city"],
            "country_code": country, "status": item.get("status", "announced"),
            "price_min": item.get("price_min"), "price_max": item.get("price_max"),
            "currency": item.get("currency"), "ticket_url": item.get("ticket_url"),
            "source_type": "youtube_rss", "source_url": source_url,
            "confidence": float(item.get("confidence", 0.72)),
            "raw_evidence": str(item.get("raw_evidence", ""))[:160],
            "first_seen_at": utc_now_iso(), "notified": False,
        })

    checked_at = utc_now_iso()
    for _, _, _, key in pending:
        page_hashes[key] = checked_at
    quota.mark_checked(band["id"], "youtube_rss")
    return events
