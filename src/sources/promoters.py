"""
Conector de promotoras y festivales (ej. Route Resurrection, Madness Live!, Live Nation España, MondoSonoro):
- Si la promotora tiene rss_url o url configurada en bands.json, la revisa respetando robots.txt y hash SHA-256.
- Si url y rss_url están en null, usa Google News RSS cruzando el nombre de la promotora con cada banda activa.
- Extrae fechas únicamente cuando menciona alguna de tus bandas activas (o sus aliases).
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse

import feedparser
from src.http_client import request_get
from bs4 import BeautifulSoup

from src.http_client import parse_feed_url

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



def _extract_structured_promoter_event(
    entry: dict,
    band: dict,
    promoter: dict,
    link: str,
    combined: str,
    watch_regions: list[str],
) -> dict[str, Any] | None:
    """Build an event only from explicit, valid event metadata in a promoter feed."""
    from datetime import date

    raw_date = entry.get("date_local") or entry.get("event_date") or entry.get("start_date")
    raw_city = entry.get("city") or entry.get("event_city")
    if not raw_date or not raw_city:
        return None

    try:
        event_date = date.fromisoformat(str(raw_date)[:10])
    except (TypeError, ValueError):
        return None

    city = str(raw_city).strip()
    if not city:
        return None

    raw_country = entry.get("country_code") or entry.get("event_country") or promoter.get("country")
    country_code = str(raw_country).strip().upper() if raw_country else None
    if country_code and len(country_code) != 2:
        country_code = None
    if not region_matches(country_code, watch_regions):
        return None

    venue = entry.get("venue") or entry.get("event_venue")
    return {
        "event_key": make_event_key(band["id"], event_date.isoformat(), city, venue),
        "band_id": band["id"],
        "band_name": band["name"],
        "date_local": event_date.isoformat(),
        "time_local": entry.get("time_local") or entry.get("event_time"),
        "timezone": entry.get("timezone"),
        "venue": venue,
        "venue_address": entry.get("venue_address"),
        "city": city,
        "country_code": country_code,
        "status": entry.get("status") or "announced",
        "price_min": entry.get("price_min"),
        "price_max": entry.get("price_max"),
        "currency": entry.get("currency"),
        "ticket_url": entry.get("ticket_url") or link,
        "source_type": "promoter_rss",
        "source_url": link,
        "confidence": 0.9,
        "raw_evidence": f"[{promoter.get('name') or promoter.get('id') or 'promoter'}] {combined[:130]}",
        "first_seen_at": utc_now_iso(),
        "notified": False,
    }



def _discover_feed_urls(html: str, page_url: str) -> list[str]:
    """Discover only RSS/Atom feeds explicitly advertised by HTML alternate links."""
    soup = BeautifulSoup(html, "html.parser")
    discovered: list[str] = []
    accepted_types = {
        "application/rss+xml",
        "application/atom+xml",
        "application/rdf+xml",
    }
    for tag in soup.find_all("link", href=True):
        rel = tag.get("rel") or []
        rel_values = [str(value).lower() for value in (rel if isinstance(rel, list) else [rel])]
        mime = str(tag.get("type") or "").split(";", 1)[0].strip().lower()
        if "alternate" not in rel_values or mime not in accepted_types:
            continue
        raw_href = str(tag["href"]).strip()
        if not raw_href or raw_href == "//":
            continue
        # A network-path reference must include an authority; urljoin("//", base)
        # otherwise normalizes the malformed value to the page URL itself.
        raw_parsed = urlparse(raw_href)
        if raw_href.startswith("//") and not raw_parsed.netloc:
            continue
        candidate = urljoin(page_url, raw_href)
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            continue
        if candidate not in discovered:
            discovered.append(candidate)
    return discovered


def _extract_promoter_jsonld_events(
    html: str,
    band: dict,
    promoter: dict,
    source_url: str,
    watch_regions: list[str],
) -> list[dict[str, Any]]:
    """Extract only Schema.org events that explicitly identify the tracked band."""
    from src.sources.official_site import extract_jsonld_events

    soup = BeautifulSoup(html, "html.parser")
    matched_objects: list[dict[str, Any]] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()
        if not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            continue

        roots = payload if isinstance(payload, list) else [payload]
        objects: list[dict[str, Any]] = []
        for root in roots:
            if not isinstance(root, dict):
                continue
            graph = root.get("@graph")
            if isinstance(graph, list):
                objects.extend(item for item in graph if isinstance(item, dict))
            else:
                objects.append(root)

        for obj in objects:
            types = obj.get("@type", [])
            types = types if isinstance(types, list) else [types]
            if not any("Event" in str(item) for item in types):
                continue

            performers = obj.get("performer") or []
            performers = performers if isinstance(performers, list) else [performers]
            performer_names = [
                str(item.get("name", "")) if isinstance(item, dict) else str(item)
                for item in performers
            ]
            evidence = " ".join((
                str(obj.get("name", "")),
                str(obj.get("description", "")),
                " ".join(performer_names),
            ))
            if _band_matches_text(band, evidence):
                matched_objects.append(obj)

    events: list[dict[str, Any]] = []
    for obj in matched_objects:
        synthetic_html = (
            '<script type="application/ld+json">'
            + json.dumps(obj, ensure_ascii=False)
            + "</script>"
        )
        for event in extract_jsonld_events(synthetic_html, band, source_url):
            if not region_matches(event.get("country_code"), watch_regions):
                continue
            event["source_type"] = "promoter_jsonld"
            event["confidence"] = 0.97
            event["raw_evidence"] = (
                f"[{promoter.get('name') or promoter.get('id') or 'promoter'}] "
                f"{event.get('raw_evidence', '')}"[:160]
            )
            events.append(event)
    return events


def check_promoters_and_festivals(
    bands_cfg: dict,
    state: dict,
    quota: QuotaManager,
    ai_router: FreeAIRouter,
    progress: bool = False,
) -> list[dict[str, Any]]:
    """Revisa promotoras y festivales, informando del avance si progress=True."""
    promoters = bands_cfg.get("promoters_and_festivals") or []
    bands = [b for b in bands_cfg.get("bands", []) if b.get("active", True)]
    defaults = bands_cfg.get("defaults") or {}

    if not promoters or not bands:
        return []

    collected: list[dict[str, Any]] = []

    total_promoters = len(promoters)
    for promoter_index, prom in enumerate(promoters, start=1):
        promoter_started = __import__("time").perf_counter()
        prom_id = prom.get("id") or "promoter"
        prom_name = prom.get("name") or prom_id
        rss_url = prom.get("rss_url")
        site_url = prom.get("url")

        if progress:
            print(
                f"    [Promotora {promoter_index}/{total_promoters}] {prom_name}: iniciando",
                flush=True,
            )

        # A failed configured endpoint must remain due on the next scheduled run.
        promoter_successful = True

        # 1. Si tiene RSS propio o si no tiene URL, usar Google News RSS cruzando promotora + banda
        if rss_url:
            try:
                feed = parse_feed_url(rss_url)
                for entry in (feed.entries or [])[:25]:
                    title = entry.get("title", "")
                    summary = entry.get("summary", "")
                    link = entry.get("link", rss_url)
                    combined = f"{title}\n{summary}"
                    for band in bands:
                        if _band_matches_text(band, combined):
                            page_hashes = state.setdefault("page_hashes", {})
                            entry_content_hash = compute_hash("\n".join((str(link), str(title), str(summary))))
                            entry_hash = f"promoter-rss:{prom_id}:{band['id']}:{entry_content_hash}"
                            if entry_hash in page_hashes:
                                continue
                            watch_regions = resolve_band_regions(band, defaults)
                            structured_event = _extract_structured_promoter_event(
                                entry, band, prom, link, combined, watch_regions
                            )
                            structured_added = structured_event is not None
                            if structured_event is not None:
                                collected.append(structured_event)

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
                promoter_successful = False

        # 2. Si tiene web oficial configurada, revisar respetando robots.txt + hash
        if site_url and check_robots_txt(site_url):
            try:
                resp = request_get(site_url, headers={"User-Agent": USER_AGENT}, timeout=15)
                if resp.status_code != 200:
                    promoter_successful = False
                else:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    # Discover RSS/Atom only when the official page advertises it.
                    # Keep feed URLs in state so the same feed is not fetched twice per run.
                    discovered_feeds = _discover_feed_urls(resp.text, site_url)
                    for discovered_url in discovered_feeds:
                        if not check_robots_txt(discovered_url):
                            continue
                        try:
                            feed = parse_feed_url(discovered_url)
                            for entry in (feed.entries or [])[:25]:
                                title = entry.get("title", "")
                                summary = entry.get("summary", "")
                                link = entry.get("link", discovered_url)
                                combined = f"{title}\\n{summary}"
                                for band in bands:
                                    if not _band_matches_text(band, combined):
                                        continue
                                    page_hashes = state.setdefault("page_hashes", {})
                                    content_hash = compute_hash("\\n".join((
                                        str(link), str(title), str(summary),
                                        str(entry.get("event_date") or entry.get("date_local") or ""),
                                    )))
                                    entry_hash = f"promoter-discovered-rss:{prom_id}:{band['id']}:{content_hash}"
                                    if entry_hash in page_hashes:
                                        continue
                                    watch_regions = resolve_band_regions(band, defaults)
                                    structured_event = _extract_structured_promoter_event(
                                        entry, band, prom, link, combined, watch_regions
                                    )
                                    if structured_event is not None:
                                        structured_event["source_type"] = "promoter_discovered_rss"
                                        collected.append(structured_event)
                                        page_hashes[entry_hash] = utc_now_iso()
                        except Exception:
                            promoter_successful = False
                            continue

                    structured_found = False
                    for band in bands:
                        watch_regions = resolve_band_regions(band, defaults)
                        structured_events = _extract_promoter_jsonld_events(
                            resp.text, band, prom, site_url, watch_regions
                        )
                        if structured_events:
                            collected.extend(structured_events)
                            structured_found = True

                    for tag in soup(["script", "style", "noscript"]):
                        tag.decompose()
                    clean_text = soup.get_text(" ", strip=True)
                    new_hash = compute_hash(clean_text)
                    hash_key = f"promoter:{prom_id}:{site_url}"
                    if structured_found:
                        state.setdefault("page_hashes", {})[hash_key] = new_hash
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
                promoter_successful = False

        # 3. Si no tiene URL ni RSS propio, vigilar vía Google News RSS cruzando promotora + banda
        # Google News RSS only provides article metadata, not reliable concert
        # date/city fields. Without an enabled text extractor this fallback cannot
        # produce events, so avoid one network request per promoter/band pair.
        if not rss_url and not site_url and ai_router.text_extraction_available:
            for band in bands:
                query = f'"{prom_name}" "{band["name"]}"'
                gn_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=es&gl=ES&ceid=ES:es"
                try:
                    feed = parse_feed_url(gn_url)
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
                    promoter_successful = False
                    continue

        if promoter_successful:
            quota.mark_checked(f"promoter:{prom_id}", "promoter_check")

        if progress:
            elapsed = __import__("time").perf_counter() - promoter_started
            status = "OK" if promoter_successful else "ERROR (se reintentará)"
            print(
                f"    [Promotora {promoter_index}/{total_promoters}] {prom_name}: "
                f"{status}, {elapsed:.1f}s, {len(collected)} eventos acumulados",
                flush=True,
            )

    return collected
