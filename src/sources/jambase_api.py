"""
Conector para JamBase Data API (Developer - Plan Gratis).
Extrae también dirección, coordenadas geo y precios cuando estén disponibles.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from src.quota_manager import QuotaManager
from src.utils import USER_AGENT, make_event_key, region_matches, utc_now_iso

JAMBASE_BASE_URL = "https://www.jambase.com/jb-api/v1"


def _check_remote_jambase_quota(api_key: str) -> bool:
    """Consulta la cuota remota de JamBase antes de hacer peticiones de eventos."""
    for path in ("/quota",):
        try:
            resp = requests.get(
                f"{JAMBASE_BASE_URL}{path}",
                params={"apikey": api_key},
                headers={"User-Agent": USER_AGENT},
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                remaining = (
                    data.get("remaining")
                    or (data.get("quota") or {}).get("remaining")
                    or (data.get("monthly") or {}).get("remaining")
                )
                if remaining is not None and int(remaining) <= 50:
                    return False
                return True
        except Exception:
            continue
    return True


def fetch_jambase_events(
    band: dict,
    watch_regions: list[str],
    state: dict,
    quota: QuotaManager,
) -> list[dict[str, Any]]:
    """Consulta conciertos futuros (ventana 6 meses) en JamBase con delta sync."""
    api_key = os.getenv("JAMBASE_API_KEY")
    if not api_key or not quota.can_use("jambase", amount=2):
        return []

    if not _check_remote_jambase_quota(api_key):
        return []

    ext_ids = band.get("external_ids") or {}
    jambase_id = ext_ids.get("jambase_artist_id")

    now = datetime.now(timezone.utc)
    date_from = now.strftime("%Y-%m-%d")
    date_to = (now + timedelta(days=180)).strftime("%Y-%m-%d")

    last_checked = (state.get("last_checked") or {}).get(band["id"], {}).get("jambase")
    params: dict[str, Any] = {
        "apikey": api_key,
        "eventDateFrom": date_from,
        "eventDateTo": date_to,
        "perPage": 20,
    }
    if last_checked:
        params["dateModifiedFrom"] = last_checked[:10]
    if jambase_id:
        params["artistId"] = jambase_id
    else:
        params["artistName"] = band["name"]

    try:
        resp = requests.get(
            f"{JAMBASE_BASE_URL}/events",
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
        quota.record_usage("jambase")
        quota.mark_checked(band["id"], "jambase")
        if resp.status_code != 200:
            return []
        payload = resp.json()
    except Exception:
        return []

    raw_events = payload.get("events") or payload.get("results") or []
    events: list[dict[str, Any]] = []

    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        start_date = str(ev.get("startDate") or "")
        if len(start_date) < 10:
            continue
        date_local = start_date[:10]
        time_local = start_date[11:16] if len(start_date) >= 16 and "T" in start_date else None

        loc = ev.get("location") or {}
        venue = loc.get("name")
        addr = loc.get("address") or {}
        city = addr.get("addressLocality") or "Unknown"
        street = addr.get("streetAddress")
        postal = addr.get("postalCode")
        venue_address = ", ".join(str(p).strip() for p in (street, postal) if p and str(p).strip()) or None
        geo = loc.get("geo") or {}
        venue_lat = geo.get("latitude") if isinstance(geo, dict) else None
        venue_lon = geo.get("longitude") if isinstance(geo, dict) else None

        cc_raw = addr.get("addressCountry")
        if isinstance(cc_raw, dict):
            cc_raw = cc_raw.get("identifier") or cc_raw.get("name")
        cc = str(cc_raw).upper()[:2] if cc_raw else None

        if not region_matches(cc, watch_regions):
            continue

        if not jambase_id:
            for perf in ev.get("performer") or []:
                if isinstance(perf, dict) and perf.get("name", "").lower() == band["name"].lower():
                    if perf.get("identifier"):
                        ext_ids["jambase_artist_id"] = str(perf["identifier"])
                        break

        ev_status_raw = str(ev.get("eventStatus", "")).lower()
        if "cancel" in ev_status_raw:
            status = "cancelled"
        elif "postpon" in ev_status_raw or "resched" in ev_status_raw:
            status = "postponed"
        else:
            status = "announced"

        offers = ev.get("offers") or []
        offer_obj = offers[0] if isinstance(offers, list) and offers and isinstance(offers[0], dict) else (
            offers if isinstance(offers, dict) else {}
        )
        ticket_url = offer_obj.get("url")
        price_min = offer_obj.get("lowPrice") or offer_obj.get("price")
        price_max = offer_obj.get("highPrice")
        currency = offer_obj.get("priceCurrency")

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
            "country_code": cc,
            "status": status,
            "price_min": price_min,
            "price_max": price_max,
            "currency": currency,
            "ticket_url": ticket_url or ev.get("url"),
            "source_type": "jambase",
            "source_url": ev.get("url") or "https://www.jambase.com",
            "confidence": 0.92,
            "raw_evidence": f"JamBase: {ev.get('name', band['name'])} @ {venue or city} (Data provided by JamBase)",
            "first_seen_at": utc_now_iso(),
            "notified": False,
        })

    return events
