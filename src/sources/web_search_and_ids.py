"""
Conectores de búsqueda web gratuita y resolución de IDs:
1. TinySearch + TinyFetch (TinyFish): 0 $ sin tarjeta (30 req/min, 500/h, 1.000 URLs/día).
2. Tavily (Researcher): 1.000 créditos/mes sin tarjeta (~25 bandas/día en lotes).
3. SerpApi (gratis): 250 búsquedas/mes (reservado para chequeo semanal de respaldo).
4. MusicBrainz: resuelve automáticamente musicbrainz_mbid (gratis, uso no comercial).
5. Setlist.fm: consulta el histórico detallado de conciertos pasados (uso no comercial).
"""

from __future__ import annotations

import os
from typing import Any

import requests

from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager
from src.utils import (
    USER_AGENT,
    has_tour_keywords,
    is_excluded,
    make_event_key,
    region_matches,
    utc_now_iso,
)


def resolve_musicbrainz_mbid(band_name: str) -> str | None:
    """Busca el MBID oficial de una banda en MusicBrainz (gratis, sin API key)."""
    try:
        resp = requests.get(
            "https://musicbrainz.org/ws/2/artist/",
            params={"query": f'artist:"{band_name}"', "fmt": "json", "limit": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        if resp.status_code == 200:
            artists = resp.json().get("artists") or []
            if artists:
                return artists[0].get("id")
    except Exception:
        pass
    return None


def _format_setlistfm_date(raw_date: str | None) -> str:
    """Convierte dd-MM-yyyy de Setlist.fm a YYYY-MM-DD."""
    if not raw_date or len(raw_date) != 10 or "-" not in raw_date:
        return raw_date or ""
    parts = raw_date.split("-")
    if len(parts) == 3 and len(parts[2]) == 4:
        return f"{parts[2]}-{parts[1]}-{parts[0]}"
    return raw_date


def enrich_setlistfm_history(band: dict, state: dict, quota: QuotaManager) -> bool:
    """
    Consulta el histórico reciente de giras en Setlist.fm (uso no comercial, gratis)
    para guardar conciertos pasados detallados (fecha, sala, ciudad, país, gira, url)
    en state.json y confirmar setlistfm_mbid.
    """
    api_key = os.getenv("SETLISTFM_API_KEY")
    ext_ids = band.setdefault("external_ids", {})
    mbid = ext_ids.get("setlistfm_mbid") or ext_ids.get("musicbrainz_mbid")
    if not api_key or not mbid or not quota.can_use("setlistfm"):
        return False

    try:
        # Count before sending so timeouts and server errors cannot be retried
        # without consuming the project's conservative request budget.
        quota.record_usage("setlistfm")
        resp = requests.get(
            f"https://api.setlist.fm/rest/1.0/artist/{mbid}/setlists",
            params={"p": 1},
            headers={
                "x-api-key": api_key,
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            timeout=12,
        )
        if resp.status_code != 200:
            return False
        data = resp.json()
        quota.mark_checked(band["id"], "setlistfm")
        setlists = data.get("setlist") or []
        history_items: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for s in setlists[:20]:
            venue = s.get("venue") or {}
            city_obj = venue.get("city") or {}
            city = city_obj.get("name")
            cc = (city_obj.get("country") or {}).get("code")
            date_iso = _format_setlistfm_date(s.get("eventDate"))
            venue_name = venue.get("name")
            tour_name = (s.get("tour") or {}).get("name")
            url = s.get("url")
            if not city:
                continue
            dedup_key = f"{date_iso}|{city.lower()}|{str(venue_name or '').lower()}"
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            history_items.append({
                "date": date_iso,
                "venue": venue_name,
                "city": city,
                "country_code": str(cc).upper() if cc else None,
                "tour_name": tour_name,
                "url": url,
                "source": "setlist.fm",
            })
        state.setdefault("tour_history", {})[band["id"]] = history_items
        if not ext_ids.get("setlistfm_mbid"):
            ext_ids["setlistfm_mbid"] = mbid
            return True
    except Exception:
        pass
    return False


def _parse_search_snippets_with_ai(
    band: dict,
    snippets_text: str,
    source_url: str,
    watch_regions: list[str],
    ai_router: FreeAIRouter,
) -> tuple[list[dict[str, Any]], bool]:
    """Return events and whether the search result was safely processed."""
    if not snippets_text or is_excluded(snippets_text, band.get("exclude_keywords")):
        return [], True
    if not has_tour_keywords(snippets_text):
        return [], True

    ai_events, provider = ai_router.extract_events_from_text(
        band_name=band["name"],
        raw_text=snippets_text,
        exclude_keywords=band.get("exclude_keywords"),
    )
    if provider is None:
        return [], False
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
            "source_type": "web_search",
            "source_url": item.get("ticket_url") or source_url,
            "confidence": float(item.get("confidence", 0.7)),
            "raw_evidence": str(item.get("raw_evidence", ""))[:160],
            "first_seen_at": utc_now_iso(),
            "notified": False,
        })
    return results, True


def _tavily_free_tier_enabled() -> bool:
    return os.getenv("TAVILY_FREE_TIER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def _serpapi_free_tier_enabled() -> bool:
    return os.getenv("SERPAPI_FREE_TIER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def _serpapi_free_plan_has_quota(api_key: str) -> bool:
    """Fail closed unless SerpApi confirms an active $0 Free plan and remaining searches."""
    try:
        response = requests.get(
            "https://serpapi.com/account.json",
            params={"api_key": api_key},
            timeout=8,
        )
        if response.status_code != 200:
            return False
        account = response.json()
        plan_name = str(account.get("plan_name") or "").strip().casefold()
        plan_price = float(account.get("plan_monthly_price", -1))
        remaining = int(account.get("total_searches_left", 0))
        return (
            str(account.get("account_status") or "").casefold() == "active"
            and plan_name == "free"
            and plan_price == 0
            and remaining > 0
        )
    except (requests.RequestException, ValueError, TypeError):
        return False


def fetch_tavily_events(
    band: dict,
    watch_regions: list[str],
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Búsqueda web con Tavily (1.000 créditos/mes gratis)."""
    api_key = os.getenv("TAVILY_API_KEY")
    if not _tavily_free_tier_enabled() or not api_key or not quota.can_use("tavily"):
        return []

    query = f'"{band["name"]}" (tour OR concert OR live OR festival OR tickets OR 公演) dates'
    try:
        quota.record_usage("tavily")
        resp = requests.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "query": query,
                "search_depth": "basic",
                "max_results": 5,
            },
            timeout=15,
        )
        if resp.status_code != 200:
            return []
        results = resp.json().get("results") or []
    except Exception:
        return []

    snippets = "\n".join(
        f"- {r.get('title', '')} ({r.get('url', '')}): {r.get('snippet', '')[:350]}"
        for r in results
    )
    first_url = results[0].get("url", "https://tavily.com") if results else "https://tavily.com"
    events, processed = _parse_search_snippets_with_ai(band, snippets, first_url, watch_regions, ai_router)
    if processed:
        quota.mark_checked(band["id"], "tavily")
    return events


def fetch_tinysearch_events(
    band: dict,
    watch_regions: list[str],
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Búsqueda web estructurada con TinySearch (TinyFish, 0 $ sin tarjeta)."""
    api_key = os.getenv("TINYFISH_API_KEY")
    if not api_key or not quota.can_use("tinyfetch"):
        return []

    query = f'"{band["name"]}" (tour OR concert OR live OR festival OR tickets OR 公演) dates'
    try:
        quota.record_usage("tinyfetch")
        # TinyFish's current TinySearch API is a GET endpoint at
        # api.search.tinyfish.ai and authenticates with X-API-Key.
        resp = requests.get(
            "https://api.search.tinyfish.ai",
            headers={"X-API-Key": api_key},
            params={"query": query, "location": "US", "language": "en"},
            timeout=15,
        )
        if resp.status_code != 200:
            return []
        results = resp.json().get("results") or []
    except Exception:
        return []

    snippets = "\n".join(
        f"- {r.get('title', '')} ({r.get('url', '')}): {r.get('snippet', '')[:350]}"
        for r in results
    )
    first_url = results[0].get("url", "https://tinyfish.io") if results else "https://tinyfish.io"
    events, processed = _parse_search_snippets_with_ai(band, snippets, first_url, watch_regions, ai_router)
    if processed:
        quota.mark_checked(band["id"], "tinysearch")
    return events


def fetch_serpapi_events(
    band: dict,
    watch_regions: list[str],
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Chequeo semanal de respaldo con SerpApi (250 búsquedas/mes gratis)."""
    api_key = os.getenv("SERPAPI_API_KEY")
    if not _serpapi_free_tier_enabled() or not api_key or not quota.can_use("serpapi") or not _serpapi_free_plan_has_quota(api_key):
        return []

    query = f'"{band["name"]}" (tour OR concert OR live OR festival OR tickets OR 公演) dates'
    try:
        quota.record_usage("serpapi")
        resp = requests.get(
            "https://serpapi.com/search.json",
            params={"q": query, "api_key": api_key, "num": 5, "engine": "google"},
            timeout=15,
        )
        if resp.status_code != 200:
            return []
        results = resp.json().get("organic_results") or []
    except Exception:
        return []

    snippets = "\n".join(
        f"- {r.get('title', '')} ({r.get('link', '')}): {r.get('snippet', '')[:350]}"
        for r in results
    )
    first_url = results[0].get("link", "https://google.com") if results else "https://google.com"
    events, processed = _parse_search_snippets_with_ai(band, snippets, first_url, watch_regions, ai_router)
    if processed:
        quota.mark_checked(band["id"], "serpapi")
    return events
