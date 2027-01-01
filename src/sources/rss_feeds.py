"""
Conector de RSS (100 % gratis, sin API key):
- Google Alerts RSS (si el usuario configuró google_alerts_rss en bands.json)
- Google News RSS (generado automáticamente con google_news_query o el nombre de la banda)
- Feeds RSS de promotoras/festivales (Route Resurrection, Madness Live!, MondoSonoro, etc.)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus

import feedparser

from src.http_client import parse_feed_url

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


GOOGLE_NEWS_LOCALES = (
    ("en", "US", "US:en"),
    ("en", "GB", "GB:en"),
    ("es", "ES", "ES:es"),
    ("de", "DE", "DE:de"),
    ("fr", "FR", "FR:fr"),
    ("ja", "JP", "JP:ja"),
    ("ko", "KR", "KR:ko"),
)


def _google_news_locale_for_band(band_id: str, day_number: int | None = None) -> tuple[str, str, str]:
    """Rotate each band's Google News edition daily across seven major markets."""
    if day_number is None:
        day_number = datetime.now(timezone.utc).date().toordinal()
    stable_offset = sum(ord(char) for char in str(band_id))
    return GOOGLE_NEWS_LOCALES[(day_number + stable_offset) % len(GOOGLE_NEWS_LOCALES)]


def _rss_entry_hash(band_id: str, entry: dict, link: str) -> str:
    """Hash URL and visible content so edits at a stable URL are reprocessed."""
    content = "\n".join((
        str(link or ""),
        str(entry.get("title", "")),
        str(entry.get("summary", "")),
    ))
    return f"rss:{band_id}:{compute_hash(content)}"


def _process_rss_url(
    rss_url: str,
    band: dict,
    watch_regions: list[str],
    state: dict,
    ai_router: FreeAIRouter,
    feed=None,
) -> list[dict[str, Any]]:
    """Procesa únicamente entradas RSS nuevas y conserva las que no pudo interpretar."""
    if not rss_url:
        return []

    # Let download/HTTP failures reach the caller. A failed feed must not be
    # mistaken for a successful empty feed or have its cadence acknowledged.
    if feed is None:
        feed = parse_feed_url(rss_url)

    page_hashes = state.setdefault("page_hashes", {})
    pending_entries: list[tuple[dict, str, str]] = []
    first_link = rss_url

    for entry in (feed.entries or [])[:15]:
        title = entry.get("title", "")
        summary = entry.get("summary", "")
        link = clean_google_redirect(entry.get("link", ""))
        combined = f"{title}. {summary}"
        if is_excluded(combined, band.get("exclude_keywords")):
            continue

        has_explicit_event = bool(
            (entry.get("date_local") or entry.get("event_date") or entry.get("start_date"))
            and (entry.get("city") or entry.get("event_city"))
        )
        if not has_tour_keywords(combined) and not has_explicit_event:
            continue

        entry_hash = _rss_entry_hash(band["id"], entry, link or title)
        if entry_hash in page_hashes:
            continue
        pending_entries.append((entry, link, entry_hash))
        if first_link == rss_url and link:
            first_link = link

    if not pending_entries:
        return []

    snippets = [
        f"- {entry.get('title', '')} ({link}): {str(entry.get('summary', ''))[:300]}"
        for entry, link, _ in pending_entries
    ]
    ai_events, provider = ai_router.extract_events_from_text(
        band_name=band["name"],
        raw_text="\n".join(snippets),
        exclude_keywords=band.get("exclude_keywords"),
    )
    extraction_succeeded = provider is not None
    if not extraction_succeeded:
        ai_events = []

    # Parse explicit event fields per entry. A structured success must not mark
    # unrelated entries as processed when the optional AI provider is unavailable.
    structured_events: list[dict[str, Any]] = []
    structured_hashes: set[str] = set()
    for entry, link, entry_hash in pending_entries:
        combined = f"{entry.get('title', '')}. {entry.get('summary', '')}"
        raw_date = entry.get("date_local") or entry.get("event_date") or entry.get("start_date")
        city = entry.get("city") or entry.get("event_city")
        if not raw_date or not city:
            continue
        try:
            from datetime import date
            event_date = date.fromisoformat(str(raw_date)[:10])
        except (TypeError, ValueError):
            continue

        cc = entry.get("country_code") or entry.get("event_country")
        cc = str(cc).upper() if cc else None
        if cc and len(cc) != 2:
            cc = None
        if not region_matches(cc, watch_regions):
            continue

        structured_events.append({
            "date_local": event_date.isoformat(),
            "city": str(city).strip(),
            "country_code": cc,
            "venue": entry.get("venue") or entry.get("event_venue"),
            "time_local": entry.get("time_local") or entry.get("event_time"),
            "ticket_url": entry.get("ticket_url") or link,
            "status": entry.get("status") or "announced",
            "raw_evidence": combined[:160],
        })
        structured_hashes.add(entry_hash)

    all_events = structured_events + ai_events
    results: list[dict[str, Any]] = []
    for item in all_events:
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
            "source_url": item.get("ticket_url") or first_link,
            "confidence": float(item.get("confidence", 0.7)),
            "raw_evidence": str(item.get("raw_evidence", ""))[:160],
            "first_seen_at": utc_now_iso(),
            "notified": False,
        })

    # AI success covers the submitted batch; without AI, commit only entries
    # whose own explicit event fields were parsed and accepted.
    hashes_to_commit = (
        {entry_hash for _, _, entry_hash in pending_entries}
        if extraction_succeeded else structured_hashes
    )
    checked_at = utc_now_iso()
    for entry_hash in hashes_to_commit:
        page_hashes[entry_hash] = checked_at

    return results


def fetch_rss_events(
    band: dict,
    watch_regions: list[str],
    state: dict,
    quota: QuotaManager,
    ai_router: FreeAIRouter,
    discovery_mode: bool = False,
) -> list[dict[str, Any]]:
    """Revisa RSS; en bandas sin historial amplía Google News a varios mercados."""
    sources = band.get("sources") or {}
    events: list[dict[str, Any]] = []

    # User-configured feeds let each band subscribe to regional promoters,
    # venues and festival agendas without adding provider-specific code.
    feed_urls: list[str] = []
    alerts_rss = sources.get("google_alerts_rss")
    if isinstance(alerts_rss, str) and alerts_rss.strip():
        feed_urls.append(alerts_rss.strip())

    configured_feeds = sources.get("rss_feeds") or []
    if isinstance(configured_feeds, list):
        feed_urls.extend(
            url.strip()
            for url in configured_feeds
            if isinstance(url, str) and url.strip()
        )

    # Google News entries contain article metadata, not reliable concert date/city
    # fields. Without an enabled text extractor, fetching them cannot create events.
    # Keep explicitly configured RSS feeds active because they may expose structured
    # event fields that the deterministic parser above can consume.
    if ai_router.text_extraction_available:
        aliases = band.get("aliases") or []
        if not isinstance(aliases, list):
            aliases = []
        artist_terms = [band["name"]]
        if discovery_mode:
            artist_terms.extend(
                alias.strip() for alias in aliases
                if isinstance(alias, str) and alias.strip()
            )
        artist_terms = list(dict.fromkeys(artist_terms))[:4]
        artist_query = " OR ".join(f'"{term}"' for term in artist_terms)
        default_query = (
            f'({artist_query}) (tour OR concert OR live OR festival OR dates OR agenda '
            f'OR concierto OR gira OR tournée OR konzert OR 公演 OR 콘서트)'
        )
        configured_query = str(sources.get("google_news_query") or "").strip()
        if discovery_mode and configured_query and len(artist_terms) > 1:
            # Custom per-band queries historically bypassed aliases entirely.
            # During zero-result escalation, keep the curated query and add a
            # bounded alias-specific concert query so stage names/local scripts
            # can still match without broadening every normal crawl.
            alias_terms = artist_terms[1:]
            alias_query = " OR ".join(f'"{term}"' for term in alias_terms)
            news_query = (
                f'({configured_query}) OR '
                f'(({alias_query}) (tour OR concert OR live OR festival OR dates OR agenda '
                f'OR concierto OR gira OR tournée OR konzert OR 公演 OR 콘서트))'
            )
        else:
            news_query = configured_query or default_query
        primary_locale = _google_news_locale_for_band(band["id"])
        locales = [primary_locale]
        if discovery_mode:
            # One request per additional locale, not per alias/query. This widens
            # regional coverage while keeping the zero-results escalation bounded.
            start_index = GOOGLE_NEWS_LOCALES.index(primary_locale)
            for offset in (1, 2):
                locale = GOOGLE_NEWS_LOCALES[(start_index + offset) % len(GOOGLE_NEWS_LOCALES)]
                if locale not in locales:
                    locales.append(locale)
        for hl, gl, ceid in locales:
            news_rss = (
                "https://news.google.com/rss/search?"
                f"q={quote_plus(news_query)}&hl={hl}&gl={gl}&ceid={gl}:{hl}"
            )
            feed_urls.append(news_rss)

    # Download independent feeds concurrently, then process them in configured
    # order. Hash/state mutation and AI extraction remain sequential and race-free.
    # A failed feed keeps the source due so it can be retried next run.
    from concurrent.futures import ThreadPoolExecutor, as_completed

    unique_urls = list(dict.fromkeys(feed_urls))
    successful = True
    downloaded = {}
    with ThreadPoolExecutor(max_workers=min(4, len(unique_urls) or 1)) as executor:
        futures = {executor.submit(parse_feed_url, url): url for url in unique_urls}
        for future in as_completed(futures):
            url = futures[future]
            try:
                downloaded[url] = future.result()
            except Exception:
                successful = False

    for rss_url in unique_urls:
        feed = downloaded.get(rss_url)
        if feed is None:
            continue
        try:
            events.extend(
                _process_rss_url(rss_url, band, watch_regions, state, ai_router, feed=feed)
            )
        except Exception:
            successful = False

    if successful and feed_urls:
        quota.mark_checked(band["id"], "rss")
    return events
