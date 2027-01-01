"""
Conector de Ticketmaster Discovery API v2:
- Cupo gratis: 5.000 llamadas/día, máx. 5 req/s.
- Cubre ES, GB, FR, DE, IT, NL, BE, AT, CH, PL, US, CA, MX, AU.
- Extrae también precios (priceRanges) y localización exacta (dirección + lat/lon).
"""

from __future__ import annotations

import os
import time
from typing import Any

import requests

from src.quota_manager import QuotaManager
from src.utils import is_excluded, make_event_key, region_matches, utc_now_iso

TICKETMASTER_MIN_INTERVAL_SECONDS = 0.5  # Public API default is 2 requests/second.
_last_request_at: float | None = None


def fetch_ticketmaster_events(
    band: dict,
    watch_regions: list[str],
    quota: QuotaManager,
) -> list[dict[str, Any]]:
    """Consulta próximos conciertos en Ticketmaster Discovery API v2."""
    api_key = os.getenv("TICKETMASTER_API_KEY")
    if not api_key or not quota.can_use("ticketmaster"):
        return []

    ext_ids = band.get("external_ids") or {}
    attraction_id = ext_ids.get("ticketmaster_attraction_id")

    params: dict[str, Any] = {
        "apikey": api_key,
        "classificationName": "music",
        "size": 50,
        "sort": "date,asc",
    }
    if attraction_id:
        params["attractionId"] = attraction_id
    else:
        params["keyword"] = band["name"]

    global _last_request_at
    try:
        # Respect Ticketmaster's conservative public default of 2 requests/second.
        if _last_request_at is not None:
            elapsed = time.monotonic() - _last_request_at
            remaining = TICKETMASTER_MIN_INTERVAL_SECONDS - elapsed
            if remaining > 0:
                time.sleep(remaining)

        # Count before the request so timeouts/connection failures cannot cause
        # unbounded retries against the provider's daily quota.
        quota.record_usage("ticketmaster")
        _last_request_at = time.monotonic()
        resp = requests.get(
            "https://app.ticketmaster.com/discovery/v2/events.json",
            params=params,
            timeout=12,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        quota.mark_checked(band["id"], "ticketmaster")
    except Exception:
        return []

    raw_events = (data.get("_embedded") or {}).get("events") or []
    results: list[dict[str, Any]] = []

    for ev in raw_events:
        title = ev.get("name", "")
        if is_excluded(title, band.get("exclude_keywords")):
            continue

        # Verificar que el nombre de la banda aparece si no usamos attraction_id
        if not attraction_id:
            attractions = (ev.get("_embedded") or {}).get("attractions") or []
            names = [a.get("name", "").lower() for a in attractions] + [title.lower()]
            target = band["name"].lower()
            aliases = [a.lower() for a in (band.get("aliases") or [])]
            if not any(target in n or any(al in n for al in aliases) for n in names):
                continue

        dates = (ev.get("dates") or {}).get("start") or {}
        date_local = dates.get("localDate")
        if not date_local:
            continue
        time_local = (dates.get("localTime") or "")[:5] or None
        tz = (ev.get("dates") or {}).get("timezone")

        venues = (ev.get("_embedded") or {}).get("venues") or []
        venue_obj = venues[0] if venues else {}
        venue_name = venue_obj.get("name")
        city = (venue_obj.get("city") or {}).get("name") or "Unknown"
        country_code = (venue_obj.get("country") or {}).get("countryCode")

        addr_obj = venue_obj.get("address") or {}
        addr_parts = [addr_obj.get("line1"), venue_obj.get("postalCode")]
        venue_address = ", ".join(str(p).strip() for p in addr_parts if p and str(p).strip()) or None

        loc_obj = venue_obj.get("location") or {}
        venue_lat = loc_obj.get("latitude")
        venue_lon = loc_obj.get("longitude")

        if not region_matches(country_code, watch_regions):
            continue

        price_ranges = ev.get("priceRanges") or []
        price_min = None
        price_max = None
        currency = None
        if price_ranges and isinstance(price_ranges[0], dict):
            price_min = price_ranges[0].get("min")
            price_max = price_ranges[0].get("max")
            currency = price_ranges[0].get("currency")

        status_code = ((ev.get("dates") or {}).get("status") or {}).get("code", "onsale")
        status = "cancelled" if status_code == "cancelled" else (
            "postponed" if status_code == "postponed" else "announced"
        )

        results.append({
            "event_key": make_event_key(band["id"], date_local, city),
            "band_id": band["id"],
            "band_name": band["name"],
            "date_local": date_local,
            "time_local": time_local,
            "timezone": tz,
            "venue": venue_name,
            "venue_address": venue_address,
            "venue_lat": venue_lat,
            "venue_lon": venue_lon,
            "city": city,
            "country_code": country_code,
            "status": status,
            "price_min": price_min,
            "price_max": price_max,
            "currency": currency,
            "ticket_url": ev.get("url"),
            "source_type": "ticketmaster",
            "source_url": ev.get("url") or "https://www.ticketmaster.com",
            "confidence": 0.98,
            "raw_evidence": f"Ticketmaster: {title} ({date_local}, {city})",
            "first_seen_at": utc_now_iso(),
            "notified": False,
        })

    return results
