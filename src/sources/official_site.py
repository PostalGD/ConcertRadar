"""
Conector de web oficial de la banda (y webs de promotoras):
1. Comprueba robots.txt antes de descargar (cumplimiento legal).
2. Busca primero datos estructurados JSON-LD (Schema.org/Event o MusicEvent) -> 0 gasto de IA.
   Extrae también dirección, coordenadas geo y precios si vienen en offers.
3. Si no hay JSON-LD, calcula el hash SHA-256 del texto; solo llama a la IA gratis
   cuando el hash cambia Y detecta palabras clave de gira.
4. Si la página cambia y contiene carteles/flyers de gira (<img>), aplica OCR multimodal con Gemini.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin
from datetime import date

from src.http_client import request_get
from bs4 import BeautifulSoup

from src.ai_router import FreeAIRouter
from src.quota_manager import QuotaManager
from src.utils import (
    USER_AGENT,
    check_robots_txt_status as check_robots_txt,
    compute_hash,
    has_tour_keywords,
    is_excluded,
    make_event_key,
    region_matches,
    utc_now_iso,
)

POSTER_HINTS = ("tour", "poster", "flyer", "dates", "gira", "shows", "concert", "concierto")

# Schema.org may expose country names or ISO alpha-2/alpha-3 values.
_COUNTRY_CODES = {
    "DE": "DE", "DEU": "DE", "GERMANY": "DE", "ALEMANIA": "DE",
    "US": "US", "USA": "US", "UNITED STATES": "US", "UNITED STATES OF AMERICA": "US",
    "CA": "CA", "CAN": "CA", "CANADA": "CA",
    "GB": "GB", "GBR": "GB", "UK": "GB", "UNITED KINGDOM": "GB",
    "ES": "ES", "ESP": "ES", "SP": "ES", "SPAIN": "ES", "ESPAÑA": "ES",
    "FR": "FR", "FRA": "FR", "FRANCE": "FR",
    "IT": "IT", "ITA": "IT", "ITALY": "IT", "ITALIA": "IT",
    "JP": "JP", "JPN": "JP", "JAPAN": "JP", "JAPÓN": "JP",
    "KR": "KR", "KOR": "KR", "SOUTH KOREA": "KR", "REPUBLIC OF KOREA": "KR",
    "AU": "AU", "AUS": "AU", "AUSTRALIA": "AU",
    "NL": "NL", "NLD": "NL", "NETHERLANDS": "NL",
    "BE": "BE", "BEL": "BE", "BELGIUM": "BE",
    "AT": "AT", "AUT": "AT", "AUSTRIA": "AT",
    "CH": "CH", "CHE": "CH", "SWITZERLAND": "CH",
    "PT": "PT", "PRT": "PT", "PORTUGAL": "PT",
    "IE": "IE", "IRL": "IE", "IRELAND": "IE",
    "SE": "SE", "SWE": "SE", "SWEDEN": "SE",
    "NO": "NO", "NOR": "NO", "NORWAY": "NO",
    "DK": "DK", "DNK": "DK", "DENMARK": "DK",
    "FI": "FI", "FIN": "FI", "FINLAND": "FI",
}


def _robots_status(url: str) -> str:
    """Normalize tri-state robots results while retaining legacy bool monkeypatch support."""
    result = check_robots_txt(url)
    if isinstance(result, bool):
        return "allowed" if result else "blocked"
    return result if result in {"allowed", "blocked", "unavailable"} else "unavailable"

def _normalize_country_code(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name") or value.get("identifier")
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.strip().upper().replace("_", " ").split())
    return _COUNTRY_CODES.get(normalized)


def _jsonld_name_date_conflicts(name: Any, start_date: str) -> bool:
    """Reject JSON-LD whose explicit YYYYMMDD event-name prefix contradicts startDate."""
    if not isinstance(name, str):
        return False
    match = re.match(r"^\s*(\d{8})(?:\s|$)", name)
    if not match:
        return False
    try:
        named_date = date(int(match.group(1)[:4]), int(match.group(1)[4:6]), int(match.group(1)[6:8]))
        structured_date = date.fromisoformat(start_date[:10])
    except ValueError:
        return True
    return named_date != structured_date


def extract_jsonld_events(html: str, band: dict, source_url: str) -> list[dict[str, Any]]:
    """Extrae conciertos desde etiquetas <script type='application/ld+json'> si existen."""
    soup = BeautifulSoup(html, "html.parser")
    events: list[dict[str, Any]] = []

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or ""
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        items = data if isinstance(data, list) else [data]
        expanded: list[dict] = []
        pending = list(items)
        while pending:
            item = pending.pop()
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph")
            if isinstance(graph, list):
                pending.extend(graph)
            if item.get("startDate") is not None:
                expanded.append(item)

        for obj in expanded:
            raw_type = obj.get("@type", "")
            event_types = raw_type if isinstance(raw_type, list) else [raw_type]
            if not any("Event" in str(event_type) for event_type in event_types):
                continue

            # If structured data names performers, only attribute this event to
            # the tracked band when one of those names matches. Pages often embed
            # several unrelated Event objects (festival lineups, venue calendars).
            performer = obj.get("performer")
            if performer is not None:
                performers = performer if isinstance(performer, list) else [performer]
                performer_names = {
                    str(entry.get("name", "")).strip().casefold()
                    for entry in performers if isinstance(entry, dict) and entry.get("name")
                }
                if performer_names and band["name"].strip().casefold() not in performer_names:
                    continue

            start_date = str(obj.get("startDate", ""))
            if len(start_date) < 10:
                continue
            try:
                date.fromisoformat(start_date[:10])
            except ValueError:
                continue
            # Some sites publish a stale/shared startDate while embedding the actual
            # event date in the title. Never persist that contradictory record.
            event_name = obj.get("name")
            if _jsonld_name_date_conflicts(event_name, start_date):
                continue
            date_local = start_date[:10]
            time_local = start_date[11:16] if len(start_date) >= 16 and "T" in start_date else None

            loc = obj.get("location") or {}
            if isinstance(loc, list) and loc:
                loc = loc[0]
            venue = loc.get("name") if isinstance(loc, dict) else None
            addr = loc.get("address", {}) if isinstance(loc, dict) else {}
            venue_address = None
            if isinstance(addr, str):
                city = addr
                country_code = None
            elif isinstance(addr, dict):
                city = addr.get("addressLocality") or addr.get("addressRegion") or "Unknown"
                country_code = _normalize_country_code(addr.get("addressCountry"))
                street = addr.get("streetAddress")
                postal = addr.get("postalCode")
                venue_address = ", ".join(str(p).strip() for p in (street, postal) if p and str(p).strip()) or None
            else:
                city = "Unknown"
                country_code = None

            geo = loc.get("geo") if isinstance(loc, dict) else {}
            if isinstance(geo, list) and geo:
                geo = geo[0]
            venue_lat = geo.get("latitude") if isinstance(geo, dict) else None
            venue_lon = geo.get("longitude") if isinstance(geo, dict) else None

            offers = obj.get("offers")
            offer_obj = None
            if isinstance(offers, dict):
                offer_obj = offers
            elif isinstance(offers, list) and offers and isinstance(offers[0], dict):
                offer_obj = offers[0]

            ticket_url = offer_obj.get("url") if offer_obj else None
            price_min = (offer_obj.get("lowPrice") or offer_obj.get("price")) if offer_obj else None
            price_max = offer_obj.get("highPrice") if offer_obj else None
            currency = offer_obj.get("priceCurrency") if offer_obj else None

            events.append({
                "event_key": make_event_key(band["id"], date_local, str(city)),
                "band_id": band["id"],
                "band_name": band["name"],
                "date_local": date_local,
                "time_local": time_local,
                "timezone": None,
                "venue": venue,
                "venue_address": venue_address,
                "venue_lat": venue_lat,
                "venue_lon": venue_lon,
                "city": str(city),
                "country_code": country_code,
                "status": "announced",
                "price_min": price_min,
                "price_max": price_max,
                "currency": currency,
                "ticket_url": ticket_url or obj.get("url"),
                "source_type": "official_site",
                "source_url": source_url,
                "confidence": 0.95,
                "raw_evidence": f"JSON-LD: {obj.get('name', band['name'])} @ {venue or city}",
                "first_seen_at": utc_now_iso(),
                "notified": False,
            })

    return events


def extract_embedded_events(html: str, band: dict, source_url: str) -> list[dict[str, Any]]:
    """Read public JSON payloads used by SSR/SPA sites without executing JavaScript.

    Only objects explicitly typed as Schema.org Event/MusicEvent are accepted;
    arbitrary date-bearing application state is never promoted to an event.
    """
    soup = BeautifulSoup(html, "html.parser")
    events: list[dict[str, Any]] = []
    scripts = soup.find_all("script")
    for script in scripts:
        script_type = str(script.get("type") or "").casefold()
        script_id = str(script.get("id") or "").casefold()
        if script_type != "application/json" and script_id not in {
            "__next_data__", "__nuxt_data__", "__initial_state__", "__data__"
        }:
            continue
        raw = script.string or script.get_text()
        if not raw or len(raw) > 2_000_000:
            continue
        try:
            root = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        pending = [root]
        candidates: list[dict[str, Any]] = []
        visited = 0
        while pending and visited < 20_000:
            value = pending.pop()
            visited += 1
            if isinstance(value, dict):
                raw_type = value.get("@type", "")
                types = raw_type if isinstance(raw_type, list) else [raw_type]
                if value.get("startDate") and any(
                    "Event" in str(item) for item in types
                ):
                    candidates.append(value)
                pending.extend(child for child in value.values() if isinstance(child, (dict, list)))
            elif isinstance(value, list):
                pending.extend(child for child in value if isinstance(child, (dict, list)))
        for candidate in candidates:
            payload = json.dumps(candidate, ensure_ascii=False)
            events.extend(extract_jsonld_events(
                f'<script type="application/ld+json">{payload}</script>', band, source_url
            ))
    return events



_MONTHS = {
    "jan": 1, "january": 1, "enero": 1, "ene": 1,
    "feb": 2, "february": 2, "febrero": 2,
    "mar": 3, "march": 3, "marzo": 3,
    "apr": 4, "april": 4, "abril": 4, "abr": 4,
    "may": 5, "mayo": 5,
    "jun": 6, "june": 6, "junio": 6,
    "jul": 7, "july": 7, "julio": 7,
    "aug": 8, "august": 8, "agosto": 8, "ago": 8,
    "sep": 9, "sept": 9, "september": 9, "septiembre": 9,
    "oct": 10, "october": 10, "octubre": 10,
    "nov": 11, "november": 11, "noviembre": 11,
    "dec": 12, "december": 12, "diciembre": 12, "dic": 12,
}
_DATE_PATTERNS = (
    re.compile(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)"),
    re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](20\d{2})(?!\d)"),
    re.compile(
        r"\b(\d{1,2})\s+([A-Za-zÀ-ÿ.]+)\s+(20\d{2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b([A-Za-zÀ-ÿ.]+)\s+(\d{1,2})(?:st|nd|rd|th)?[,]?\s+(20\d{2})\b",
        re.IGNORECASE,
    ),
)
_DATE_HEADER_HINTS = ("date", "datum", "fecha", "data", "日付", "날짜")
_CITY_HEADER_HINTS = ("city", "town", "location", "venue city", "stadt", "ciudad", "ville", "都市", "도시")
_VENUE_HEADER_HINTS = ("venue", "club", "hall", "場所", "会場", "장소")
_EVENT_HEADER_HINTS = ("event", "show", "concert", "festival", "artist", "イベント", "공연")


def _parse_explicit_date(value: str) -> str | None:
    """Parse only dates carrying an explicit four-digit year; never infer a year."""
    text = " ".join((value or "").split())
    for index, pattern in enumerate(_DATE_PATTERNS):
        match = pattern.search(text)
        if not match:
            continue
        try:
            if index == 0:
                year, month, day = map(int, match.groups())
            elif index == 1:
                day, month, year = map(int, match.groups())
            elif index == 2:
                day, month_name, year = match.groups()
                month = _MONTHS.get(month_name.casefold().rstrip("."))
                if month is None:
                    continue
                day, year = int(day), int(year)
            else:
                month_name, day, year = match.groups()
                month = _MONTHS.get(month_name.casefold().rstrip("."))
                if month is None:
                    continue
                day, year = int(day), int(year)
            return date(year, month, day).isoformat()
        except (ValueError, TypeError):
            continue
    return None


def extract_tabular_tour_events(html: str, band: dict, source_url: str) -> list[dict[str, Any]]:
    """Extract explicit date/city rows from tour tables without spending AI quota."""
    soup = BeautifulSoup(html, "html.parser")
    events: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header_cells = rows[0].find_all(["th", "td"], recursive=False)
        headers = [" ".join(cell.stripped_strings).casefold() for cell in header_cells]
        if not headers:
            continue

        def column_index(hints: tuple[str, ...]) -> int | None:
            for index, header in enumerate(headers):
                if any(hint in header for hint in hints):
                    return index
            return None

        date_index = column_index(_DATE_HEADER_HINTS)
        city_index = column_index(_CITY_HEADER_HINTS)
        venue_index = column_index(_VENUE_HEADER_HINTS)
        event_index = column_index(_EVENT_HEADER_HINTS)
        # A table must explicitly identify both date and place; generic dated
        # news tables are not enough to become concert records.
        if date_index is None or (city_index is None and venue_index is None):
            continue

        for row in rows[1:]:
            cells = row.find_all(["th", "td"], recursive=False)
            if len(cells) <= date_index:
                continue
            values = [" ".join(cell.stripped_strings) for cell in cells]
            date_local = _parse_explicit_date(values[date_index])
            if not date_local:
                continue
            city = values[city_index].strip() if city_index is not None and city_index < len(values) else ""
            venue = values[venue_index].strip() if venue_index is not None and venue_index < len(values) else ""
            event_label = values[event_index].strip() if event_index is not None and event_index < len(values) else ""
            if not city and venue:
                # A venue-only row is insufficient: do not mistake a room name for a city.
                continue
            if not city:
                continue
            if not venue and event_label:
                venue = None
            if not venue and not event_label:
                # Date + city alone is accepted only in an explicitly labelled
                # tour/show table, where the table structure is strong evidence.
                table_label = " ".join(headers)
                if not any(term in table_label for term in _EVENT_HEADER_HINTS):
                    continue
            key = (date_local, city.casefold(), (venue or "").casefold())
            if key in seen:
                continue
            seen.add(key)
            events.append({
                "event_key": make_event_key(band["id"], date_local, city, venue),
                "band_id": band["id"],
                "band_name": band["name"],
                "date_local": date_local,
                "time_local": None,
                "timezone": None,
                "venue": venue,
                "venue_address": None,
                "city": city,
                "country_code": None,
                "status": "announced",
                "price_min": None,
                "price_max": None,
                "currency": None,
                "ticket_url": None,
                "source_type": "official_site_table",
                "source_url": source_url,
                "confidence": 0.88,
                "raw_evidence": f"Tour table: {' | '.join(values)[:150]}",
                "first_seen_at": utc_now_iso(),
                "notified": False,
            })
    return events


def _extract_poster_events(
    soup: BeautifulSoup,
    page_url: str,
    band: dict,
    watch_regions: list[str],
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Busca carteles de gira en <img> y extrae fechas por OCR multimodal."""
    poster_events: list[dict[str, Any]] = []
    checked = 0
    for img in soup.find_all("img"):
        if checked >= 2:
            break
        src = (img.get("src") or "").strip()
        alt = (img.get("alt") or "").strip()
        hint_blob = f"{src} {alt}".lower()
        if not src or not any(h in hint_blob for h in POSTER_HINTS):
            continue
        img_url = urljoin(page_url, src)
        try:
            r = request_get(img_url, headers={"User-Agent": USER_AGENT}, timeout=12)
            if r.status_code != 200 or len(r.content) > 3_000_000:
                continue
            ctype = r.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
            if not ctype.startswith("image/"):
                continue
            checked += 1
            ai_items, _ = ai_router.extract_events_from_poster(band["name"], r.content, ctype)
            for item in ai_items:
                if not item.get("date_local") or not item.get("city"):
                    continue
                cc = item.get("country_code")
                if not region_matches(cc, watch_regions):
                    continue
                poster_events.append({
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
                    "ticket_url": item.get("ticket_url") or page_url,
                    "source_type": "official_site_ocr",
                    "source_url": img_url,
                    "confidence": float(item.get("confidence", 0.75)),
                    "raw_evidence": f"OCR Cartel: {str(item.get('raw_evidence', alt or img_url))[:140]}",
                    "first_seen_at": utc_now_iso(),
                    "notified": False,
                })
        except Exception:
            continue
    return poster_events


def _discover_tour_page_urls(
    html: str,
    base_url: str,
    existing_urls: list[str],
    max_urls: int = 12,
) -> list[str]:
    """Discover a few same-domain tour/event pages linked from the official homepage."""
    from urllib.parse import urlparse, urlunparse

    base_host = urlparse(base_url).netloc.casefold()
    existing = {
        urlunparse(urlparse(url)._replace(query="", fragment="")).rstrip("/")
        for url in existing_urls
    }
    soup = BeautifulSoup(html, "html.parser")
    signals = POSTER_HINTS + (
        "live", "events", "event", "schedule", "tickets", "出演", "公演", "ライブ",
        "concerts", "shows", "tour dates", "upcoming", "on stage", "gig", "gigs",
        "agenda", "calendar", "veranstaltungen", "termine", "tournee", "fechas",
        "actuaciones", "próximos conciertos", "conciertos", "日程", "公演情報",
        "公演スケジュール", "공연 일정", "공연정보",
    )
    discovered: list[str] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        target = urljoin(base_url, href)
        parsed = urlparse(target)
        if parsed.scheme not in {"http", "https"} or parsed.netloc.casefold() != base_host:
            continue
        if parsed.path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".webp", ".svg", ".zip")):
            continue
        canonical = urlunparse(parsed._replace(query="", fragment="")).rstrip("/")
        if not canonical or canonical in existing or canonical in discovered:
            continue
        signal_text = f"{anchor.get_text(' ', strip=True)} {parsed.path}".casefold()
        if any(signal in signal_text for signal in signals) or any(
            str(anchor.get(attr) or "").casefold() in {"events", "tour", "concerts", "calendar"}
            for attr in ("rel", "data-section", "data-testid")
        ):
            discovered.append(canonical)
            if len(discovered) >= max_urls:
                break
    return discovered


def check_official_site(
    band: dict,
    watch_regions: list[str],
    state: dict,
    quota: QuotaManager,
    ai_router: FreeAIRouter,
) -> list[dict[str, Any]]:
    """Revisa la web oficial de la banda y sus rutas de gira (/tour, /shows, /events)."""
    sources = band.get("sources") or {}
    base_url = sources.get("official_url")
    if not base_url:
        return []

    hints = sources.get("tour_path_hints") or []
    urls_to_check = [base_url] + [urljoin(base_url.rstrip("/") + "/", h.lstrip("/")) for h in hints]
    # Bound total per-band work: retries on several slow subpages previously
    # allowed one artist (e.g. Arctic Monkeys) to stall a full crawl for minutes.
    max_pages_per_band = 8
    urls_to_check = list(dict.fromkeys(urls_to_check))[:max_pages_per_band]

    found_events: list[dict[str, Any]] = []
    page_hashes = state.setdefault("page_hashes", {})

    # Fetch independent official pages concurrently, but keep parsing, AI calls and
    # state mutations sequential. This avoids races in page_hashes and the shared
    # AI/quota router while overlapping network latency.
    from concurrent.futures import ThreadPoolExecutor

    blocked_urls: list[str] = []

    def _fetch_page(url: str):
        robots_status = _robots_status(url)
        if robots_status == "blocked":
            blocked_urls.append(url)
            return url, None, True
        if robots_status == "unavailable":
            return url, None, False
        try:
            response = request_get(url, headers={"User-Agent": USER_AGENT}, timeout=8)
            if response.status_code != 200:
                return url, None, False
            return url, response, True
        except Exception:
            return url, None, False

    with ThreadPoolExecutor(max_workers=min(4, len(urls_to_check) or 1)) as executor:
        fetched_pages = list(executor.map(_fetch_page, urls_to_check))

    # Tour pages are often linked from the homepage without predictable URL hints.
    # Discover only a small number of same-domain links to expand coverage safely.
    base_page = next(
        (response for url, response, _successful in fetched_pages if url == base_url and response is not None),
        None,
    )
    if base_page is not None:
        discovered_urls = _discover_tour_page_urls(
            base_page.text, base_url, urls_to_check,
            max_urls=max(0, max_pages_per_band - len(urls_to_check)),
        )
        if discovered_urls:
            with ThreadPoolExecutor(max_workers=min(4, len(discovered_urls))) as executor:
                fetched_pages.extend(executor.map(_fetch_page, discovered_urls))

    scan_successful = all(successful for _url, _resp, successful in fetched_pages)
    state["_official_site_scan_blocked_urls"] = blocked_urls

    # Rotate the processing order when a page budget is reached. This lets
    # later pages receive AI analysis on the next retry instead of starving
    # behind the same homepage/tour routes forever.
    ai_page_budget = 2
    cursor_key = f"_official_site_ai_cursor:{band['id']}"
    ai_cursor = int(state.get(cursor_key, 0) or 0)
    if fetched_pages:
        ai_cursor %= len(fetched_pages)
        fetched_pages = fetched_pages[ai_cursor:] + fetched_pages[:ai_cursor]
    ai_pages_attempted = 0
    ai_budget_exhausted = False
    poster_attempted = False

    for url, resp, _successful in fetched_pages:
        if resp is None:
            continue

        # 1) Structured sources first: JSON-LD and explicit tour tables.
        jsonld_events = extract_jsonld_events(resp.text, band, url)
        embedded_events = extract_embedded_events(resp.text, band, url)
        for ev in jsonld_events + embedded_events:
            if region_matches(ev.get("country_code"), watch_regions):
                found_events.append(ev)
        tabular_events = extract_tabular_tour_events(resp.text, band, url)
        for ev in tabular_events:
            if region_matches(ev.get("country_code"), watch_regions):
                found_events.append(ev)

        # Do not stop after JSON-LD/table extraction: AI may still enrich the
        # page with dates not represented in structured markup.
        # 2) Detección de cambios por hash
        soup = BeautifulSoup(resp.text, "html.parser")
        visible_text = soup.get_text(separator=" ", strip=True)
        new_hash = compute_hash(visible_text)
        old_hash = page_hashes.get(url)

        if new_hash == old_hash:
            continue

        if is_excluded(visible_text, band.get("exclude_keywords")):
            page_hashes[url] = new_hash
            continue

        # OCR is expensive and should not run across every page in one band.
        # One representative poster per band/run is enough; deterministic
        # structured extraction still runs on every fetched page.
        if not poster_attempted and ai_router is not None:
            poster_attempted = True
            found_events.extend(_extract_poster_events(soup, url, band, watch_regions, ai_router))

        if not has_tour_keywords(visible_text):
            page_hashes[url] = new_hash
            continue

        # Structured extraction is independent from AI. A missing router is valid
        # for deterministic-only scans and tests; do not fail after collecting events.
        if ai_router is None:
            page_hashes[url] = new_hash
            continue

        if ai_pages_attempted >= ai_page_budget:
            # Leave this page unhashed so the rotating cursor can revisit it
            # with AI on a later run; JSON-LD/tables above were still extracted.
            ai_budget_exhausted = True
            continue

        ai_pages_attempted += 1
        # No marcar la página como procesada si no hubo proveedor disponible: se reintentará.
        ai_events, _provider = ai_router.extract_events_from_text(
            band_name=band["name"],
            raw_text=visible_text,
            exclude_keywords=band.get("exclude_keywords"),
        )
        if _provider is not None:
            # A valid [] is conclusive only when the page contains no concrete
            # date evidence. Otherwise keep it eligible for a later retry: small
            # local models can miss dates in dense calendars even with valid JSON.
            has_date_evidence = bool(re.search(
                r"\b20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\b|"
                r"\b\d{1,2}[./-]\d{1,2}[./-]20\d{2}\b|"
                r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|"
                r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
                r"septiembre|octubre|noviembre|diciembre)\w*\s+\d{1,2}\b",
                visible_text, flags=re.IGNORECASE,
            ))
            if ai_events or not has_date_evidence:
                page_hashes[url] = new_hash
            else:
                state["_official_site_ai_empty_with_date_signals"] = (
                    state.get("_official_site_ai_empty_with_date_signals", 0) + 1
                )
        for item in ai_events:
            if not item.get("date_local") or not item.get("city"):
                continue
            cc = item.get("country_code")
            if not region_matches(cc, watch_regions):
                continue
            found_events.append({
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
                "source_type": "official_site",
                "source_url": url,
                "confidence": float(item.get("confidence", 0.75)),
                "raw_evidence": str(item.get("raw_evidence", ""))[:160],
                "first_seen_at": utc_now_iso(),
                "notified": False,
            })

    if ai_budget_exhausted and fetched_pages:
        state[cursor_key] = (ai_cursor + ai_pages_attempted) % len(fetched_pages)
    else:
        state.pop(cursor_key, None)
    state["_official_site_scan_incomplete"] = not scan_successful or ai_budget_exhausted
    if scan_successful and not ai_budget_exhausted:
        quota.mark_checked(band["id"], "official_site")
    return found_events
