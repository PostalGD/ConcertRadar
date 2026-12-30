"""
Conector de promotoras y festivales (ej. Route Resurrection, Madness Live!, Live Nation España, MondoSonoro):
- Si la promotora tiene rss_url o url configurada en bands.json, la revisa respetando robots.txt y hash SHA-256.
- Si url y rss_url están en null, usa Google News RSS cruzando el nombre de la promotora con cada banda activa.
- Extrae fechas únicamente cuando menciona alguna de tus bandas activas (o sus aliases).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote_plus

import feedparser
import requests
from bs4 import BeautifulSoup

from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager
from src.utils import (
    USER_AGENT,
    check_robots_txt,
    compute_hash,
    has_tour_keywords,
    is_excluded,
    make_event_key,
    region_matches,
    resolve_band_regions,
    utc_now_iso,
)


def _band_matches_text(band: dict, text: str) -> bool:
    if is_excluded(text, band.get("exclude_keywords")):
        return False
    low = text.lower()
    names = [band["name"]] + (band.get("aliases") or [])
    return any(n.lower() in low for n in names if n)


def check_promoters_and_festivals(
    bands_cfg: dict,
    state: dict,
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Revisa las promotoras y festivales de config/bands.json buscando conciertos de tus bandas."""
    promoters = bands_cfg.get("promoters_and_festivals") or []
    bands = [b for b in bands_cfg.get("bands", []) if b.get("active", True)]
    defaults = bands_cfg.get("defaults") or {}

    if not promoters or not bands:
        return []

    collected: list[dict[str, Any]] = []

    for prom in promoters:
        prom_id = prom.get("id") or "promoter"
        prom_name = prom.get("name") or prom_id
        rss_url = prom.get("rss_url")
        site_url = prom.get("url")

        # 1. Si tiene RSS propio o si no tiene URL, usar Google News RSS cruzando promotora + banda
        if rss_url:
            try:
                feed = feedparser.parse(rss_url)
                for entry in (feed.entries or [])[:25]:
                    title = entry.get("title", "")
                    summary = entry.get("summary", "")
                    link = entry.get("link", rss_url)
                    combined = f"{title}\n{summary}"
                    for band in bands:
                        if _band_matches_text(band, combined):
                            page_hashes = state.setdefault("page_hashes", {})
                            entry_content_hash = compute_hash("\\n".join((str(link), str(title), str(summary))))
                            entry_hash = f"promoter-rss:{prom_id}:{band['id']}:{entry_content_hash}"
                            if entry_hash in page_hashes:
                                continue
                            watch_regions = resolve_band_regions(band, defaults)
                            structured_added = False

                            # Promoter feeds may expose event metadata directly.
                            # Use it without AI so structured events remain usable
                            # in ZERO_COST_MODE.
                            raw_date = entry.get("date_local") or entry.get("event_date") or entry.get("start_date")
                            city = entry.get("city") or entry.get("event_city")
                            if raw_date and city:
                                from datetime import date
                                try:
                                    event_date = date.fromisoformat(str(raw_date)[:10])
                                except ValueError:
                                    event_date = None
                                cc = entry.get("country_code") or entry.get("event_country") or prom.get("country")
                                cc = str(cc).upper() if cc else None
                                if event_date and region_matches(cc, watch_regions):
                                    venue = entry.get("venue") or entry.get("event_venue")
                                    collected.append({
                                        "event_key": make_event_key(band["id"], event_date.isoformat(), str(city), venue),
                                        "band_id": band["id"],
                                        "band_name": band["name"],
                                        "date_local": event_date.isoformat(),
                                        "time_local": entry.get("time_local") or entry.get("event_time"),
                                        "timezone": entry.get("timezone"),
                                        "venue": venue,
                                        "venue_address": entry.get("venue_address"),
                                        "city": str(city).strip(),
                                        "country_code": cc,
                                        "status": entry.get("status") or "announced",
                                        "price_min": entry.get("price_min"),
                                        "price_max": entry.get("price_max"),
                                        "currency": entry.get("currency"),
                                        "ticket_url": entry.get("ticket_url") or link,
                                        "source_type": "promoter_rss",
                                        "source_url": link,
                                        "confidence": 0.9,
                                        "raw_evidence": f"[{prom_name}] {combined[:130]}",
                                        "first_seen_at": utc_now_iso(),
                                        "notified": False,
                                    })
                                    structured_added = True

                            if not has_tour_keywords(combined):
                                if structured_added:
                                    page_hashes[entry_hash] = utc_now_iso()
                                continue
                            ai_events, provider = ai_router.extract_events_from_text(
                                band_name=band["name"],
                                raw_text=f"{prom_name}: {combined}",
                                exclude_keywords=band.get("exclude_keywords"),
                            )
                            for item in ai_events:
                                if not item.get("date_local") or not item.get("city"):
                                    continue
                                cc = item.get("country_code") or prom.get("country")
                                if not region_matches(cc, watch_regions):
                                    continue
                                collected.append({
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
                                    "ticket_url": item.get("ticket_url") or link,
                                    "source_type": "promoter_rss",
                                    "source_url": link,
                                    "confidence": float(item.get("confidence", 0.85)),
                                    "raw_evidence": f"[{prom_name}] {str(item.get('raw_evidence', title))[:130]}",
                                    "first_seen_at": utc_now_iso(),
                                    "notified": False,
                                })
                            if structured_added or provider is not None:
                                page_hashes[entry_hash] = utc_now_iso()
            except Exception:
                pass

        # 2. Si tiene web oficial configurada, revisar respetando robots.txt + hash
        if site_url and check_robots_txt(site_url):
            try:
                resp = requests.get(site_url, headers={"User-Agent": USER_AGENT}, timeout=15)
                if resp.status_code == 200:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    for tag in soup(["script", "style", "noscript"]):
                        tag.decompose()
                    clean_text = soup.get_text(" ", strip=True)
                    new_hash = compute_hash(clean_text)
                    hash_key = f"promoter:{prom_id}:{site_url}"
                    if state.get("page_hashes", {}).get(hash_key) != new_hash:
                        # Do not acknowledge a changed page if a matching band's
                        # extraction could not run (e.g. ZERO_COST_MODE/no provider).
                        # Otherwise the same page would never be retried.
                        extraction_unavailable = False
                        for band in bands:
                            if _band_matches_text(band, clean_text) and has_tour_keywords(clean_text):
                                watch_regions = resolve_band_regions(band, defaults)
                                ai_events, provider = ai_router.extract_events_from_text(
                                    band_name=band["name"],
                                    raw_text=f"{prom_name} ({site_url}): {clean_text[:8000]}",
                                    exclude_keywords=band.get("exclude_keywords"),
                                )
                                for item in ai_events:
                                    if not item.get("date_local") or not item.get("city"):
                                        continue
                                    cc = item.get("country_code") or prom.get("country")
                                    if not region_matches(cc, watch_regions):
                                        continue
                                    collected.append({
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
                                        "ticket_url": item.get("ticket_url") or site_url,
                                        "source_type": "promoter_site",
                                        "source_url": site_url,
                                        "confidence": float(item.get("confidence", 0.85)),
                                        "raw_evidence": f"[{prom_name}] {str(item.get('raw_evidence', ''))[:130]}",
                                        "first_seen_at": utc_now_iso(),
                                        "notified": False,
                                    })
                                if provider is None:
                                    extraction_unavailable = True
                        if not extraction_unavailable:
                            state.setdefault("page_hashes", {})[hash_key] = new_hash
            except Exception:
                pass

        # 3. Si no tiene URL ni RSS propio, vigilar vía Google News RSS cruzando promotora + banda
        if not rss_url and not site_url:
            for band in bands:
                query = f'"{prom_name}" "{band["name"]}"'
                gn_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=es&gl=ES&ceid=ES:es"
                try:
                    feed = feedparser.parse(gn_url)
                    for entry in (feed.entries or [])[:5]:
                        title = entry.get("title", "")
                        summary = entry.get("summary", "")
                        link = entry.get("link", gn_url)
                        combined = f"{title}\n{summary}"
                        if _band_matches_text(band, combined) and has_tour_keywords(combined):
                            watch_regions = resolve_band_regions(band, defaults)
                            ai_events, _ = ai_router.extract_events_from_text(
                                band_name=band["name"],
                                raw_text=f"{prom_name}: {combined}",
                                exclude_keywords=band.get("exclude_keywords"),
                            )
                            for item in ai_events:
                                if not item.get("date_local") or not item.get("city"):
                                    continue
                                cc = item.get("country_code") or prom.get("country")
                                if not region_matches(cc, watch_regions):
                                    continue
                                collected.append({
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
                                    "ticket_url": item.get("ticket_url") or link,
                                    "source_type": "promoter_news",
                                    "source_url": link,
                                    "confidence": float(item.get("confidence", 0.8)),
                                    "raw_evidence": f"[{prom_name}] {str(item.get('raw_evidence', title))[:130]}",
                                    "first_seen_at": utc_now_iso(),
                                    "notified": False,
                                })
                except Exception:
                    continue

        quota.mark_checked(f"promoter:{prom_id}", "promoter_check")

    return collected
