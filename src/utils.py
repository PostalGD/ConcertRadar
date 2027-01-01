"""
Utilidades comunes para Radar de Conciertos:
- Hashing de páginas para detectar cambios sin gastar llamadas de IA
- Detección de palabras clave y filtrado de falsos positivos (exclude_keywords)
- Normalización de ciudades y generación de clave única (event_key) para desduplicar
- Cálculo de distancia a Madrid (Haversine + diccionario de ciudades) para ordenar mundialmente
- Comprobación de robots.txt para scraping legal (art. 67 RDL 24/2021)
- Herencia de regiones y cadencias desde bands.json
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import threading
import time
import unicodedata
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote_plus, urlparse
from urllib.robotparser import RobotFileParser

import requests
from src.http_client import request_get

# Coordenadas de referencia: Madrid (Puerta del Sol)
MADRID_COORDS = (40.4168, -3.7038)

# Coordenadas aproximadas de ciudades frecuentes para calcular distancia a Madrid
# cuando una fuente (RSS, web oficial, etc.) no devuelve latitud/longitud de la sala.
CITY_COORDS: dict[str, tuple[float, float]] = {
    # España
    "madrid": (40.4168, -3.7038),
    "barcelona": (41.3874, 2.1686),
    "valencia": (39.4699, -0.3763),
    "sevilla": (37.3891, -5.9845),
    "seville": (37.3891, -5.9845),
    "bilbao": (43.2630, -2.9350),
    "zaragoza": (41.6488, -0.8891),
    "malaga": (36.7213, -4.4214),
    "murcia": (37.9922, -1.1307),
    "a coruna": (43.3623, -8.4115),
    "la coruna": (43.3623, -8.4115),
    "valladolid": (41.6523, -4.7245),
    "granada": (37.1773, -3.5986),
    "santander": (43.4623, -3.8099),
    "torrelavega": (43.3500, -4.0500),
    "gijon": (43.5322, -5.6611),
    "oviedo": (43.3619, -5.8494),
    "pamplona": (42.8125, -1.6458),
    "san sebastian": (43.3183, -1.9812),
    "donostia": (43.3183, -1.9812),
    "vitoria": (42.8467, -2.6716),
    "alicante": (38.3452, -0.4810),
    "vigo": (42.2406, -8.7207),
    "santiago de compostela": (42.8782, -8.5448),
    "viveiro": (43.6625, -7.5944),
    # Portugal y Europa Occidental
    "lisboa": (38.7223, -9.1393),
    "lisbon": (38.7223, -9.1393),
    "porto": (41.1579, -8.6291),
    "oporto": (41.1579, -8.6291),
    "paris": (48.8566, 2.3522),
    "lyon": (45.7640, 4.8357),
    "toulouse": (43.6047, 1.4442),
    "lille": (50.6292, 3.0573),
    "london": (51.5074, -0.1278),
    "londres": (51.5074, -0.1278),
    "manchester": (53.4808, -2.2426),
    "birmingham": (52.4862, -1.8904),
    "glasgow": (55.8642, -4.2518),
    "dublin": (53.3498, -6.2603),
    "galway": (53.2707, -9.0568),
    "amsterdam": (52.3676, 4.9041),
    "utrecht": (52.0907, 5.1214),
    "tilburg": (51.5606, 5.0919),
    "brussels": (50.8503, 4.3517),
    "bruselas": (50.8503, 4.3517),
    "antwerp": (51.2194, 4.4025),
    "berlin": (52.5200, 13.4050),
    "munich": (48.1351, 11.5820),
    "hamburg": (53.5511, 9.9937),
    "cologne": (50.9375, 6.9603),
    "koln": (50.9375, 6.9603),
    "frankfurt": (50.1109, 8.6821),
    "stuttgart": (48.7758, 9.1829),
    "milan": (45.4642, 9.1900),
    "milano": (45.4642, 9.1900),
    "rome": (41.9028, 12.4964),
    "roma": (41.9028, 12.4964),
    "bologna": (44.4949, 11.3426),
    "zurich": (47.3769, 8.5417),
    "geneva": (46.2044, 6.1432),
    "vienna": (48.2082, 16.3738),
    "wien": (48.2082, 16.3738),
    "prague": (50.0755, 14.4378),
    "warsaw": (52.2297, 21.0122),
    "copenhagen": (55.6761, 12.5683),
    "stockholm": (59.3293, 18.0686),
    "oslo": (59.9139, 10.7522),
    "helsinki": (60.1699, 24.9384),
    # América
    "new york": (40.7128, -74.0060),
    "brooklyn": (40.6782, -73.9442),
    "los angeles": (34.0522, -118.2437),
    "san diego": (32.7157, -117.1611),
    "san francisco": (37.7749, -122.4194),
    "chicago": (41.8781, -87.6298),
    "austin": (30.2672, -97.7431),
    "seattle": (47.6062, -122.3321),
    "boston": (42.3601, -71.0589),
    "atlanta": (33.7490, -84.3880),
    "miami": (25.7617, -80.1918),
    "toronto": (43.6532, -79.3832),
    "montreal": (45.5017, -73.5673),
    "mexico city": (19.4326, -99.1332),
    "ciudad de mexico": (19.4326, -99.1332),
    "bogota": (4.7110, -74.0721),
    "medellin": (6.2442, -75.5812),
    "lima": (-12.0464, -77.0428),
    "santiago": (-33.4489, -70.6693),
    "buenos aires": (-34.6037, -58.3816),
    "sao paulo": (-23.5505, -46.6333),
    # Asia y Oceanía
    "tokyo": (35.6762, 139.6503),
    "shibuya": (35.6580, 139.7016),
    "osaka": (34.6937, 135.5023),
    "nagoya": (35.1815, 136.9066),
    "fukuoka": (33.5902, 130.4017),
    "seoul": (37.5665, 126.9780),
    "goyang": (37.6584, 126.8320),
    "singapore": (1.3521, 103.8198),
    "hong kong": (22.3193, 114.1694),
    "taipei": (25.0330, 121.5654),
    "manila": (14.5995, 120.9842),
    "sydney": (-33.8688, 151.2093),
    "melbourne": (-37.8136, 144.9631),
}

# Países europeos (códigos ISO 3166-1 alpha-2) para expandir la región "EUROPE"
EUROPEAN_COUNTRIES = {
    "ES", "PT", "FR", "DE", "IT", "GB", "UK", "NL", "BE", "AT", "CH", "PL",
    "SE", "NO", "DK", "FI", "IE", "CZ", "HU", "GR", "RO", "BG", "HR", "SK",
    "SI", "LU", "EE", "LV", "LT", "IS",
}

TOUR_KEYWORDS = (
    "tour", "tickets", "concierto", "conciertos", "concert", "concerts",
    "show", "shows", "gira", "entradas", "fecha", "fechas", "live",
    "europe", "europa", "madrid", "barcelona",
    "2026", "2027", "2028", "2029", "2030", "2031", "2032", "2033", "2034", "2035",
    # Regional-language terms used in international concert announcements.
    "konzert", "konzerte", "tournée", "concerts", "ライブ", "公演", "コンサート",
    "투어", "공연", "콘서트",
)

USER_AGENT = "RadarConciertosBot/1.0 (personal non-commercial)"


def utc_now_iso() -> str:
    """Devuelve la fecha/hora actual en formato ISO-8601 UTC."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_hash(text: str) -> str:
    """Calcula un hash SHA-256 del texto limpio (ignorando espacios repetidos)."""
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def has_tour_keywords(text: str) -> bool:
    """Comprueba si el texto contiene palabras clave de gira/conciertos."""
    lower = (text or "").lower()
    return any(kw in lower for kw in TOUR_KEYWORDS)


def is_excluded(text: str, exclude_keywords: list[str] | None) -> bool:
    """Devuelve True si el texto menciona alguna palabra prohibida (p. ej. banda homónima)."""
    if not exclude_keywords:
        return False
    lower = (text or "").lower()
    return any(kw.lower() in lower for kw in exclude_keywords if kw)


def normalize_city(city: str) -> str:
    """Normaliza el nombre de una ciudad (sin tildes, minúsculas, espacios limpios)."""
    text = (city or "").strip().lower()
    nfkd = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", ascii_text)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calcula la distancia en línea recta (km) entre dos coordenadas geográficas."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)


def compute_madrid_distance_km(ev: dict) -> float | None:
    """Calcula la distancia en km desde Madrid usando coordenadas de la sala o la ciudad."""
    lat = ev.get("venue_lat")
    lon = ev.get("venue_lon")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        return haversine_km(MADRID_COORDS[0], MADRID_COORDS[1], float(lat), float(lon))
    norm = normalize_city(ev.get("city") or "")
    if norm in CITY_COORDS:
        clat, clon = CITY_COORDS[norm]
        return haversine_km(MADRID_COORDS[0], MADRID_COORDS[1], clat, clon)
    return None


def make_event_key(band_id: str, date_local: str, city: str, venue: str | None = None) -> str:
    """Clave estable por banda/fecha/ciudad y sala cuando se conoce.

    Conserva compatibilidad con claves históricas sin sala: los registros antiguos
    se migran durante el merge mediante una búsqueda por clave legacy.
    """
    base = f"{band_id}|{(date_local or '').strip()}|{normalize_city(city)}"
    return f"{base}|{normalize_city(venue)}" if venue and venue.strip() else base


def build_map_url(
    venue: str | None = None,
    address: str | None = None,
    city: str | None = None,
    country_code: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> str | None:
    """Genera una URL de Google Maps (compatible con la app de Android) para la sala."""
    if lat is not None and lon is not None:
        return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
    parts = [p.strip() for p in (venue, address, city, country_code) if p and str(p).strip()]
    if not parts:
        return None
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(', '.join(parts))}"


def format_price_text(
    price_min: float | None = None,
    price_max: float | None = None,
    currency: str | None = None,
    raw_text: str | None = None,
) -> str | None:
    """Formatea el precio de entrada de forma uniforme (ej. '28-45 EUR', 'Desde 25 EUR')."""
    if raw_text and str(raw_text).strip():
        return str(raw_text).strip()
    cur = (currency or "EUR").upper()
    if price_min is not None and price_max is not None:
        if abs(price_min - price_max) < 0.01:
            return f"{price_min:g} {cur}"
        return f"{price_min:g}-{price_max:g} {cur}"
    if price_min is not None:
        return f"Desde {price_min:g} {cur}"
    if price_max is not None:
        return f"Hasta {price_max:g} {cur}"
    return None


def resolve_band_regions(band: dict, defaults: dict) -> list[str]:
    """Si la banda no define watch_regions, hereda defaults.watch_regions (GLOBAL por defecto)."""
    regions = band.get("watch_regions")
    if regions:
        return regions
    return defaults.get("watch_regions", ["GLOBAL"])


def resolve_band_interval_hours(band: dict, defaults: dict) -> int:
    """Si la banda no define check_interval_hours, hereda según su priority."""
    custom = band.get("check_interval_hours")
    if isinstance(custom, (int, float)) and custom > 0:
        return int(custom)
    priority = band.get("priority", "normal")
    intervals = defaults.get("priority_intervals_hours", {"high": 8, "normal": 24, "low": 48})
    return int(intervals.get(priority, 24))


def region_matches(country_code: str | None, watch_regions: list[str]) -> bool:
    """Comprueba si un evento en country_code entra en las regiones vigiladas."""
    if not watch_regions:
        return True
    if "GLOBAL" in watch_regions:
        return True
    if not country_code:
        return False
    cc = country_code.strip().upper()
    if cc in watch_regions:
        return True
    if "EUROPE" in watch_regions and cc in EUROPEAN_COUNTRIES:
        return True
    return False


def clean_google_redirect(url: str) -> str:
    """Limpia redirecciones de Google Alerts/News (?q=https://... o ?url=https://...)."""
    if not url:
        return ""
    parsed = urlparse(url)
    if "google." in parsed.netloc and parsed.path.startswith("/url"):
        qs = parse_qs(parsed.query)
        for key in ("q", "url"):
            if key in qs and qs[key]:
                return qs[key][0]
    return url


_ROBOTS_CACHE: dict[str, tuple[float, str, RobotFileParser | None]] = {}
_ROBOTS_CACHE_LOCK = threading.Lock()
_ROBOTS_ORIGIN_LOCKS: dict[str, threading.Lock] = {}
_ROBOTS_CACHE_TTL_SECONDS = 6 * 60 * 60
_ROBOTS_FAILURE_TTL_SECONDS = 15 * 60


def check_robots_txt_status(url: str, timeout: int = 8) -> str:
    """Return allowed, blocked, or unavailable; cache one robots policy per origin."""
    origin = ""
    try:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        robots_url = f"{origin}/robots.txt"

        # Use a per-origin lock: parallel URLs on one site share one robots fetch,
        # while unrelated domains can still be checked concurrently.
        with _ROBOTS_CACHE_LOCK:
            origin_lock = _ROBOTS_ORIGIN_LOCKS.setdefault(origin, threading.Lock())

        with origin_lock:
            now = time.monotonic()
            with _ROBOTS_CACHE_LOCK:
                cached = _ROBOTS_CACHE.get(origin)
            if cached and cached[0] > now:
                _expires, status, parser = cached
                if status != "allowed" or parser is None:
                    return status
                return "allowed" if parser.can_fetch(USER_AGENT, url) else "blocked"

            response = request_get(
                robots_url,
                headers={"User-Agent": USER_AGENT},
                timeout=timeout,
            )
            if response.status_code == 404 or (
                400 <= response.status_code < 500
                and response.status_code not in {401, 403, 429}
            ):
                cache_value = (now + _ROBOTS_CACHE_TTL_SECONDS, "allowed", None)
                with _ROBOTS_CACHE_LOCK:
                    _ROBOTS_CACHE[origin] = cache_value
                return "allowed"
            if response.status_code in {401, 403, 429}:
                cache_value = (now + _ROBOTS_CACHE_TTL_SECONDS, "blocked", None)
                with _ROBOTS_CACHE_LOCK:
                    _ROBOTS_CACHE[origin] = cache_value
                return "blocked"
            if response.status_code >= 500:
                cache_value = (now + _ROBOTS_FAILURE_TTL_SECONDS, "unavailable", None)
                with _ROBOTS_CACHE_LOCK:
                    _ROBOTS_CACHE[origin] = cache_value
                return "unavailable"

            parser = RobotFileParser()
            parser.parse(response.text.splitlines())
            cache_value = (now + _ROBOTS_CACHE_TTL_SECONDS, "allowed", parser)
            with _ROBOTS_CACHE_LOCK:
                _ROBOTS_CACHE[origin] = cache_value
            return "allowed" if parser.can_fetch(USER_AGENT, url) else "blocked"
    except Exception:
        if origin:
            with _ROBOTS_CACHE_LOCK:
                _ROBOTS_CACHE[origin] = (
                    time.monotonic() + _ROBOTS_FAILURE_TTL_SECONDS,
                    "unavailable",
                    None,
                )
        return "unavailable"

def check_robots_txt(url: str, timeout: int = 8) -> bool:
    """Compatibility wrapper: only an explicit allowed policy permits fetching."""
    return check_robots_txt_status(url, timeout) == "allowed"

def deduplicate_and_merge_events(
    existing_events: list[dict],
    new_events: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Fusiona eventos sin degradar estados terminales ni descartar actualizaciones."""
    by_key: dict[str, dict] = {}
    legacy_index: dict[str, str] = {}
    for ev in existing_events:
        key = ev.get("event_key") or make_event_key(
            ev.get("band_id", "unknown"), ev.get("date_local", "unknown"), ev.get("city", "unknown"), ev.get("venue")
        )
        ev["event_key"] = key
        by_key[key] = ev
        legacy = make_event_key(ev.get("band_id", "unknown"), ev.get("date_local", "unknown"), ev.get("city", "unknown"))
        legacy_index.setdefault(legacy, key)

    newly_added: list[dict] = []
    for incoming in new_events:
        key = incoming.get("event_key") or make_event_key(
            incoming.get("band_id", "unknown"), incoming.get("date_local", "unknown"), incoming.get("city", "unknown"), incoming.get("venue")
        )
        incoming["event_key"] = key
        legacy = make_event_key(incoming.get("band_id", "unknown"), incoming.get("date_local", "unknown"), incoming.get("city", "unknown"))
        match_key = key if key in by_key else legacy_index.get(legacy)
        if match_key is None:
            incoming.setdefault("first_seen_at", utc_now_iso())
            incoming.setdefault("notified", False)
            by_key[key] = incoming
            legacy_index.setdefault(legacy, key)
            newly_added.append(incoming)
            continue

        current = by_key[match_key]
        # Una cancelación no debe revertirse por una fuente antigua que aún diga announced.
        old_status = str(current.get("status") or "announced").lower()
        new_status = str(incoming.get("status") or "announced").lower()
        if new_status in {"cancelled", "postponed"} or old_status not in {"cancelled", "postponed"}:
            current["status"] = new_status
        for field in (
            "ticket_url", "venue", "time_local", "timezone", "price_min", "price_max",
            "currency", "price_text", "venue_address", "venue_lat", "venue_lon", "map_url",
            "country_code", "source_url", "raw_evidence", "confidence",
        ):
            value = incoming.get(field)
            if value is not None and value != "":
                current[field] = value
        sources = set(current.get("sources") or [])
        if current.get("source_type"):
            sources.add(current["source_type"])
        if incoming.get("source_type"):
            sources.add(incoming["source_type"])
        current["sources"] = sorted(sources)
        # Si una fuente descubre sala, actualizar la clave sin perder la referencia histórica.
        if incoming.get("venue") and "|" not in match_key.rsplit("|", 1)[-1]:
            new_key = make_event_key(current.get("band_id", "unknown"), current.get("date_local", "unknown"), current.get("city", "unknown"), current.get("venue"))
            if new_key not in by_key:
                by_key[new_key] = by_key.pop(match_key)
                by_key[new_key]["event_key"] = new_key
                legacy_index[legacy] = new_key

    for ev in by_key.values():
        if not ev.get("map_url"):
            ev["map_url"] = build_map_url(venue=ev.get("venue"), address=ev.get("venue_address"), city=ev.get("city"), country_code=ev.get("country_code"), lat=ev.get("venue_lat"), lon=ev.get("venue_lon"))
        if not ev.get("price_text"):
            ev["price_text"] = format_price_text(ev.get("price_min"), ev.get("price_max"), ev.get("currency"))
        if ev.get("distance_madrid_km") is None:
            ev["distance_madrid_km"] = compute_madrid_distance_km(ev)

    merged = sorted(by_key.values(), key=lambda e: (e.get("distance_madrid_km") if e.get("distance_madrid_km") is not None else 999999.0, e.get("date_local") or "9999-99-99", e.get("band_name") or ""))
    return merged, newly_added


def _ical_escape(value: object) -> str:
    """Escapa texto según RFC 5545 para propiedades iCalendar TEXT."""
    text = str(value or "")
    text = text.replace("\\", "\\\\")
    text = text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return text.replace(";", "\\;").replace(",", "\\,")


def _fold_ical_line(line: str) -> str:
    """Pliega líneas a un máximo de 75 octetos UTF-8 (RFC 5545, sección 3.1)."""
    chunks: list[str] = []
    current = ""
    current_bytes = 0
    for char in line:
        char_bytes = len(char.encode("utf-8"))
        if current_bytes + char_bytes > 75:
            chunks.append(current)
            current = " " + char
            current_bytes = 1 + char_bytes
        else:
            current += char
            current_bytes += char_bytes
    chunks.append(current)
    return "\r\n".join(chunks)


def render_ics_calendar(events: list[dict]) -> str:
    """Construye el calendario iCalendar en memoria para publicarlo en un lote."""
    from datetime import date, datetime, timezone

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Radar de Conciertos//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    for event in events or []:
        raw_date = str(event.get("date_local") or "").strip()
        try:
            event_date = date.fromisoformat(raw_date)
        except ValueError:
            continue
        if event_date.isoformat() != raw_date:
            continue

        event_lines = ["BEGIN:VEVENT"]
        event_key = str(event.get("event_key") or "|".join((
            str(event.get("band_id") or "unknown"),
            raw_date,
            str(event.get("city") or "unknown"),
            str(event.get("venue") or ""),
        )))
        uid = hashlib.sha256(event_key.encode("utf-8")).hexdigest()
        event_lines.append(f"UID:{uid}@radar-de-conciertos")
        event_lines.append(f"DTSTAMP:{stamp}")

        raw_time = str(event.get("time_local") or "").strip()
        if raw_time:
            parsed_time = None
            for time_format in ("%H:%M", "%H:%M:%S"):
                try:
                    parsed_time = datetime.strptime(raw_time, time_format)
                    break
                except ValueError:
                    continue
            if parsed_time is None:
                continue
            event_lines.append(f"DTSTART:{event_date.strftime('%Y%m%d')}T{parsed_time.strftime('%H%M%S')}")
        else:
            event_lines.append(f"DTSTART;VALUE=DATE:{event_date.strftime('%Y%m%d')}")

        summary = event.get("band_name") or event.get("band_id") or "Concierto"
        event_lines.append(f"SUMMARY:{_ical_escape(summary)}")
        location_parts = [event.get("venue"), event.get("venue_address"), event.get("city"), event.get("country_code")]
        location = ", ".join(str(part).strip() for part in location_parts if part and str(part).strip())
        if location:
            event_lines.append(f"LOCATION:{_ical_escape(location)}")

        description_parts = []
        if event.get("status"):
            description_parts.append(f"Estado: {event['status']}")
        if event.get("price_text"):
            description_parts.append(f"Precio: {event['price_text']}")
        if event.get("ticket_url"):
            description_parts.append(f"Entradas: {event['ticket_url']}")
        elif event.get("source_url"):
            description_parts.append(f"Fuente: {event['source_url']}")
        if description_parts:
            event_lines.append(f"DESCRIPTION:{_ical_escape(chr(10).join(description_parts))}")
        event_lines.append("END:VEVENT")
        lines.extend(event_lines)

    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold_ical_line(line) for line in lines) + "\r\n"


def export_ics_calendar(events: list[dict], output_path: str | Path) -> None:
    """Exporta un calendario iCalendar mediante reemplazo atómico individual."""
    import os
    import tempfile

    target = Path(output_path)
    content = render_ics_calendar(events)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=target.parent,
            prefix=f".{target.name}.", suffix=".tmp", delete=False,
        ) as temp_file:
            temp_name = temp_file.name
            temp_file.write(content)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_name, target)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)
