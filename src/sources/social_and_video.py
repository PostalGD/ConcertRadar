"""
Conectores sociales y de vídeo gratuitos:
1. YouTube Data API v3:
   - Cupo gratis: 10.000 unidades/día (lecturas = 1 unidad) + 100 search.list/día.
   - Evita el RSS videos.xml (que dio fallos 404/500 en 2026) y lee la playlist
     de subidas del canal (1 unidad por llamada).
2. Bluesky (public.api.bsky.app):
   - Gratis, público y sin autenticación.
"""

from __future__ import annotations

import os
from typing import Any

import requests

from src.http_client import request_get

from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager
from src.utils import (
    compute_hash,
    has_tour_keywords,
    is_excluded,
    make_event_key,
    region_matches,
    utc_now_iso,
)


def fetch_youtube_events(
    band: dict,
    watch_regions: list[str],
    state: dict,
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Revisa los últimos vídeos/shorts del canal oficial en YouTube Data API v3."""
    api_key = os.getenv("YOUTUBE_API_KEY")
    sources = band.get("sources") or {}
    channel_id = sources.get("youtube_channel_id")
    handle = sources.get("youtube_handle")

    if not api_key or (not channel_id and not handle):
        return []
    if not quota.can_use("youtube_units", 2):
        return []
    if not ai_router.text_extraction_available:
        return []

    try:
        # 1) Obtener playlist de subidas (uploads) del canal (1 unidad)
        params: dict[str, Any] = {"part": "contentDetails", "key": api_key}
        if channel_id:
            params["id"] = channel_id
        else:
            params["forHandle"] = handle.lstrip("@")

        quota.record_usage("youtube_units", 1)
        ch_resp = requests.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params=params,
            timeout=10,
        )
        if ch_resp.status_code != 200:
            return []
        items = ch_resp.json().get("items") or []
        if not items:
            quota.mark_checked(band["id"], "youtube")
            return []

        uploads_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]

        # 2) Leer últimos 5 vídeos de esa playlist (1 unidad)
        quota.record_usage("youtube_units", 1)
        pl_resp = requests.get(
            "https://www.googleapis.com/youtube/v3/playlistItems",
            params={"part": "snippet", "playlistId": uploads_id, "maxResults": 5, "key": api_key},
            timeout=10,
        )
        if pl_resp.status_code != 200:
            return []
        videos = pl_resp.json().get("items") or []
    except Exception:
        return []

    page_hashes = state.setdefault("page_hashes", {})
    snippets: list[str] = []
    pending_hashes: list[str] = []
    video_url = "https://www.youtube.com"

    for vid in videos:
        sn = vid.get("snippet") or {}
        vid_id = (sn.get("resourceId") or {}).get("videoId", "")
        title = sn.get("title", "")
        desc = sn.get("description", "")
        combined = f"{title}\n{desc}"

        if is_excluded(combined, band.get("exclude_keywords")):
            continue
        if not has_tour_keywords(combined):
            continue

        h = compute_hash(f"yt:{vid_id}:{title}")
        if h in page_hashes:
            continue
        pending_hashes.append(h)
        link = f"https://www.youtube.com/watch?v={vid_id}" if vid_id else video_url
        if video_url == "https://www.youtube.com":
            video_url = link
        snippets.append(f"- {title} ({link}): {desc[:400]}")

    if not snippets:
        # A successful scan with no new candidate uploads is safe to acknowledge.
        quota.mark_checked(band["id"], "youtube")
        return []

    ai_events, provider = ai_router.extract_events_from_text(
        band_name=band["name"],
        raw_text="\n".join(snippets),
        exclude_keywords=band.get("exclude_keywords"),
    )
    if provider is None:
        # Keep candidate videos eligible for retry; AI/provider failure must not
        # silently consume their hashes or advance the source cadence.
        return []

    checked_at = utc_now_iso()
    for item_hash in pending_hashes:
        page_hashes[item_hash] = checked_at
    quota.mark_checked(band["id"], "youtube")

    results: list[dict[str, Any]] = []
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
            "source_type": "youtube",
            "source_url": video_url,
            "confidence": float(item.get("confidence", 0.75)),
            "raw_evidence": str(item.get("raw_evidence", ""))[:160],
            "first_seen_at": utc_now_iso(),
            "notified": False,
        })
    return results


def fetch_bluesky_events(
    band: dict,
    watch_regions: list[str],
    state: dict,
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Lee publicaciones recientes de Bluesky usando la API pública sin autenticación."""
    handle = (band.get("sources") or {}).get("bluesky_handle")
    if not handle:
        return []

    # Posts are unstructured prose. Do not fetch/hash them when no extractor
    # is enabled: that would spend requests and could discard useful posts.
    if not ai_router.text_extraction_available:
        return []

    try:
        resp = request_get(
            "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed",
            params={"actor": handle.lstrip("@"), "limit": 10},
            timeout=10,
        )
        if resp.status_code != 200:
            return []
        feed = resp.json().get("feed") or []
    except Exception:
        return []

    page_hashes = state.setdefault("page_hashes", {})
    snippets: list[str] = []
    pending_hashes: list[str] = []

    for entry in feed:
        post = (entry.get("post") or {})
        record = post.get("record") or {}
        text = record.get("text", "")
        if not text or is_excluded(text, band.get("exclude_keywords")):
            continue
        if not has_tour_keywords(text):
            continue
        h = compute_hash(f"bsky:{post.get('uri', text)}")
        if h in page_hashes:
            continue
        pending_hashes.append(h)
        snippets.append(f"- {text}")

    if not snippets:
        # The feed was fetched successfully and contains no unprocessed candidates.
        quota.mark_checked(band["id"], "bluesky")
        return []

    ai_events, provider = ai_router.extract_events_from_text(
        band_name=band["name"],
        raw_text="\n".join(snippets),
        exclude_keywords=band.get("exclude_keywords"),
    )
    if provider is None:
        # Do not lose unseen posts when every extraction provider is unavailable.
        return []

    checked_at = utc_now_iso()
    for item_hash in pending_hashes:
        page_hashes[item_hash] = checked_at
    quota.mark_checked(band["id"], "bluesky")

    results: list[dict[str, Any]] = []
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
            "source_type": "bluesky",
            "source_url": f"https://bsky.app/profile/{handle.lstrip('@')}",
            "confidence": float(item.get("confidence", 0.72)),
            "raw_evidence": str(item.get("raw_evidence", ""))[:160],
            "first_seen_at": utc_now_iso(),
            "notified": False,
        })
    return results
