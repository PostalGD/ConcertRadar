"""Configured venue calendars: deterministic RSS/Atom and Schema.org Event ingestion.

Only explicitly configured venues are queried. Event dates must be explicit event
metadata; feed publication timestamps are never treated as concert dates.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from bs4 import BeautifulSoup

from src.http_client import parse_feed_url, request_get
from src.quota_manager import QuotaManager
from src.sources.promoters import (
    _discover_feed_urls,
    _extract_promoter_jsonld_events,
    _band_matches_text,
)
from src.utils import (
    check_robots_txt_status as check_robots_txt,
    compute_hash,
    make_event_key,
    region_matches,
    resolve_band_regions,
    utc_now_iso,
)



def _robots_status(url: str) -> str:
    """Normalize tri-state robots results while retaining legacy bool monkeypatch support."""
    result = check_robots_txt(url)
    if isinstance(result, bool):
        return "allowed" if result else "blocked"
    return result if result in {"allowed", "blocked", "unavailable"} else "unavailable"

def _venue_feed_event(
    entry: dict, band: dict, venue_cfg: dict, link: str, watch_regions: list[str]
) -> dict[str, Any] | None:
    """Create an event only when RSS supplies an explicit event date."""
    raw_date = entry.get("date_local") or entry.get("event_date") or entry.get("start_date")
    if not raw_date:
        return None
    try:
        event_date = date.fromisoformat(str(raw_date)[:10])
    except (TypeError, ValueError):
        return None

    city = str(entry.get("city") or entry.get("event_city") or venue_cfg.get("city") or "").strip()
    if not city:
        return None
    country = str(
        entry.get("country_code") or entry.get("event_country") or venue_cfg.get("country") or ""
    ).strip().upper() or None
    if country and len(country) != 2:
        country = None
    if not region_matches(country, watch_regions):
        return None

    venue_name = entry.get("venue") or entry.get("event_venue") or venue_cfg.get("name")
    return {
        "event_key": make_event_key(band["id"], event_date.isoformat(), city, venue_name),
        "band_id": band["id"],
        "band_name": band["name"],
        "date_local": event_date.isoformat(),
        "time_local": entry.get("time_local") or entry.get("event_time"),
        "timezone": entry.get("timezone") or venue_cfg.get("timezone"),
        "venue": venue_name,
        "venue_address": entry.get("venue_address") or venue_cfg.get("address"),
        "city": city,
        "country_code": country,
        "status": entry.get("status") or "announced",
        "price_min": entry.get("price_min"),
        "price_max": entry.get("price_max"),
        "currency": entry.get("currency"),
        "ticket_url": entry.get("ticket_url") or link,
        "source_type": "venue_rss",
        "source_url": link,
        "confidence": 0.9,
        "raw_evidence": f"[Venue: {venue_cfg.get('name', venue_cfg.get('id', 'unknown'))}] {entry.get('title', '')}"[:160],
        "first_seen_at": utc_now_iso(),
        "notified": False,
    }


def check_venues(
    bands_cfg: dict, state: dict, quota: QuotaManager,
    ai_router=None, progress: bool = False,
) -> list[dict[str, Any]]:
    """Check configured venue pages, feeds and structured events with retry-safe cadence."""
    venues = bands_cfg.get("venues") or []
    bands = [band for band in bands_cfg.get("bands", []) if band.get("active", True)]
    defaults = bands_cfg.get("defaults") or {}
    if not venues or not bands:
        return []

    events: list[dict[str, Any]] = []
    hashes = state.setdefault("page_hashes", {})
    successful = True
    blocked_urls: list[str] = []

    for venue_cfg in venues:
        venue_id = venue_cfg.get("id")
        if not venue_id:
            successful = False
            continue
        endpoints: list[str] = []
        if venue_cfg.get("rss_url"):
            endpoints.append(venue_cfg["rss_url"])

        site_url = venue_cfg.get("url")
        site_robots_status = _robots_status(site_url) if site_url else None
        if site_robots_status == "blocked":
            blocked_urls.append(site_url)
        elif site_robots_status == "unavailable":
            successful = False
        if site_url and site_robots_status == "allowed":
            try:
                response = request_get(site_url, timeout=15)
                if response.status_code != 200:
                    successful = False
                else:
                    page_hash = compute_hash(response.text)
                    for band in bands:
                        cache_key = f"venue-jsonld:{venue_id}:{band['id']}"
                        if hashes.get(cache_key) == page_hash:
                            continue
                        watch_regions = resolve_band_regions(band, defaults)
                        page_events = _extract_promoter_jsonld_events(
                            response.text, band, venue_cfg, site_url, watch_regions
                        )
                        for event in page_events:
                            event["source_type"] = "venue_jsonld"
                        events.extend(page_events)

                        # Venue agendas often expose dates in visible HTML but no
                        # JSON-LD/RSS. Ask the configured free/local extractor only
                        # when the tracked artist is explicitly present on the page.
                        if ai_router is not None and _band_matches_text(
                            band, BeautifulSoup(response.text, "html.parser").get_text(" ", strip=True)
                        ):
                            visible_text = BeautifulSoup(
                                response.text, "html.parser"
                            ).get_text(separator=" ", strip=True)
                            ai_events, provider = ai_router.extract_events_from_text(
                                band_name=band["name"],
                                raw_text=visible_text,
                                exclude_keywords=band.get("exclude_keywords"),
                            )
                            if provider is None:
                                successful = False
                            else:
                                for item in ai_events:
                                    raw_date = item.get("date_local")
                                    city = str(item.get("city") or venue_cfg.get("city") or "").strip()
                                    if not raw_date or not city:
                                        continue
                                    try:
                                        event_date = date.fromisoformat(str(raw_date)[:10])
                                    except (TypeError, ValueError):
                                        continue
                                    country = str(
                                        item.get("country_code") or venue_cfg.get("country") or ""
                                    ).upper() or None
                                    if country and len(country) != 2:
                                        country = None
                                    if not region_matches(country, resolve_band_regions(band, defaults)):
                                        continue
                                    venue_name = item.get("venue") or venue_cfg.get("name")
                                    events.append({
                                        "event_key": make_event_key(
                                            band["id"], event_date.isoformat(), city, venue_name
                                        ),
                                        "band_id": band["id"],
                                        "band_name": band["name"],
                                        "date_local": event_date.isoformat(),
                                        "time_local": item.get("time_local"),
                                        "timezone": item.get("timezone") or venue_cfg.get("timezone"),
                                        "venue": venue_name,
                                        "venue_address": item.get("venue_address") or venue_cfg.get("address"),
                                        "city": city,
                                        "country_code": country,
                                        "status": item.get("status") or "announced",
                                        "price_min": item.get("price_min"),
                                        "price_max": item.get("price_max"),
                                        "currency": item.get("currency"),
                                        "ticket_url": item.get("ticket_url") or site_url,
                                        "source_type": "venue_ai",
                                        "source_url": site_url,
                                        "confidence": min(0.85, float(item.get("confidence", 0.75))),
                                        "raw_evidence": str(item.get("raw_evidence") or "")[:160],
                                        "first_seen_at": utc_now_iso(),
                                        "notified": False,
                                    })
                                hashes[cache_key] = page_hash
                        else:
                            hashes[cache_key] = page_hash
                    endpoints.extend(_discover_feed_urls(response.text, site_url))
            except Exception:
                successful = False

        for feed_url in dict.fromkeys(endpoints):
            feed_robots_status = _robots_status(feed_url)
            if feed_robots_status == "blocked":
                blocked_urls.append(feed_url)
                continue
            if feed_robots_status == "unavailable":
                successful = False
                continue
            try:
                feed = parse_feed_url(feed_url)
            except Exception:
                successful = False
                continue
            for entry in (feed.entries or [])[:50]:
                combined = f"{entry.get('title', '')}\n{entry.get('summary', '')}"
                for band in bands:
                    if not _band_matches_text(band, combined):
                        continue
                    watch_regions = resolve_band_regions(band, defaults)
                    event = _venue_feed_event(entry, band, venue_cfg, entry.get("link", feed_url), watch_regions)
                    if event is None:
                        continue
                    content_hash = compute_hash("|".join((
                        str(entry.get("link", "")), str(entry.get("title", "")),
                        str(entry.get("summary", "")), str(entry.get("event_date") or entry.get("date_local") or ""),
                    )))
                    key = f"venue-rss:{venue_id}:{band['id']}:{content_hash}"
                    if key in hashes:
                        continue
                    hashes[key] = utc_now_iso()
                    events.append(event)

    state["_venues_scan_incomplete"] = not successful
    state["_venues_scan_blocked_urls"] = blocked_urls
    if successful:
        quota.mark_checked("global_venues", "venue_check")
    if progress:
        print(
            f"    Salas/agendas: {len(venues)} configuradas, {len(events)} eventos; "
            f"{'OK' if successful else 'ERROR (se reintentará)'}",
            flush=True,
        )
    return events
