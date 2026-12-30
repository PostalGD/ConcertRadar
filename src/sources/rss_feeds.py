"""
Conector de RSS (100 % gratis, sin API key):
- Google Alerts RSS (si el usuario configuró google_alerts_rss en bands.json)
- Google News RSS (generado automáticamente con google_news_query o el nombre de la banda)
- Feeds RSS de promotoras/festivales (Route Resurrection, Madness Live!, MondoSonoro, etc.)
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote_plus

import feedparser

from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager
from src.utils import (
    clean_google_redirect,
    compute_hash,
    has_tour_keywords,
    is_excluded,
    make_event_key,
    region_matches,
    utc_now_iso,
)


def _process_rss_url(
    rss_url: str,
    band: dict,
    watch_regions: list[str],
    state: dict,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Descarga un feed RSS, filtra novedades por hash y extrae fechas con IA gratis."""
    if not rss_url:
        return []

    try:
        feed = feedparser.parse(rss_url)
    except Exception:
        return []

    page_hashes = state.setdefault("page_hashes", {})
    seen_snippets: list[str] = []
    first_link = rss_url

    for entry in (feed.entries or [])[:15]:
        title = entry.get("title", "")
        summary = entry.get("summary", "")
        link = clean_google_redirect(entry.get("link", ""))
        combined = f"{title}. {summary}"

        if is_excluded(combined, band.get("exclude_keywords")):
            continue
        if not has_tour_keywords(combined):
            continue

        entry_hash = f"rss:{band['id']}:{compute_hash(link or title)}"
        if entry_hash in page_hashes:
            continue
        seen_snippets.append(f"- {title} ({link}): {summary[:300]}")
        if first_link == rss_url and link:
            first_link = link

    if not seen_snippets:
        return []

    raw_text = "\n".join(seen_snippets)
    ai_events, _ = ai_router.extract_events_from_text(
        band_name=band["name"],
        raw_text=raw_text,
        exclude_keywords=band.get("exclude_keywords"),
    )

    results: list[dict[str, Any]] = []
    valid_extraction = isinstance(ai_events, list)
    for item in ai_events:
        if not item.get("date_local") or not item.get("city"):
            continue
        cc = item.get("country_code")
        if not region_matches(cc, watch_regions):
            continue
        results.append({
            "event_key": make_event_key(band["id"], item["date_local"], item["city"]),
            "band_id": band["id"],
            "band_name": band["name"],
            "date_local": item["date_local"],
            "time_local": item.get("time_local"),
            "timezone": item.get("timezone"),
            "venue": item.get("venue"),
            "venue_address": item.get("venue_address"),
            "city": item["city"],
            "country_code": cc,
            "status": item.get("status", "announced"),
            "price_min": item.get("price_min"),
            "price_max": item.get("price_max"),
            "currency": item.get("currency"),
            "ticket_url": item.get("ticket_url"),
            "source_type": "rss",
            "source_url": first_link,
            "confidence": float(item.get("confidence", 0.7)),
            "raw_evidence": str(item.get("raw_evidence", ""))[:160],
            "first_seen_at": utc_now_iso(),
            "notified": False,
        })
    # Commit hashes only after the extraction call returned a valid list. Empty []
    # is a successful extraction; provider failure is represented by None in router.
    if valid_extraction and _ is not None:
        for entry in (feed.entries or [])[:15]:
            link = clean_google_redirect(entry.get("link", ""))
            title = entry.get("title", "")
            combined = f"{title}. {entry.get('summary', '')}"
            if has_tour_keywords(combined) and not is_excluded(combined, band.get("exclude_keywords")):
                page_hashes[f"rss:{band['id']}:{compute_hash(link or title)}"] = utc_now_iso()
    return results


def fetch_rss_events(
    band: dict,
    watch_regions: list[str],
    state: dict,
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Revisa Google Alerts RSS y Google News RSS para una banda."""
    sources = band.get("sources") or {}
    events: list[dict[str, Any]] = []

    alerts_rss = sources.get("google_alerts_rss")
    if alerts_rss:
        events.extend(_process_rss_url(alerts_rss, band, watch_regions, state, ai_router))

    news_query = sources.get("google_news_query") or f'"{band["name"]}" (tour OR concert OR concierto)'
    news_rss = f"https://news.google.com/rss/search?q={quote_plus(news_query)}&hl=es&gl=ES&ceid=ES:es"
    events.extend(_process_rss_url(news_rss, band, watch_regions, state, ai_router))

    quota.mark_checked(band["id"], "rss")
    return events
