"""Structural validation and conservative normalization for discovered events."""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from src.sources.official_site import _normalize_country_code
from src.utils import make_event_key

_PLACEHOLDERS = {
    "", "unknown", "n/a", "na", "none", "null", "tbd", "to be announced",
    "por confirmar", "desconocido", "sin confirmar",
}
_ALLOWED_STATUSES = {"announced", "postponed", "cancelled"}
_VALID_ALPHA2 = set(
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ "
    "CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO "
    "FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE "
    "JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO "
    "MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW "
    "PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM "
    "TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW".split()
)


def _clean_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    if cleaned.casefold() in _PLACEHOLDERS:
        return None
    return cleaned or None


def _valid_http_url(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urlparse(value.strip())
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def validate_event(event: object) -> tuple[dict | None, str | None]:
    """Return a normalized copy, or a stable rejection reason; never mutate input."""
    if not isinstance(event, dict):
        return None, "not_an_object"

    normalized = dict(event)
    band_id = _clean_text(normalized.get("band_id"))
    band_name = _clean_text(normalized.get("band_name"))
    city = _clean_text(normalized.get("city"))
    if not band_id:
        return None, "missing_band_id"
    if not band_name:
        return None, "missing_band_name"
    if not city:
        return None, "missing_city"

    raw_date = normalized.get("date_local")
    if not isinstance(raw_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date.strip()):
        return None, "invalid_date_format"
    try:
        date_local = date.fromisoformat(raw_date.strip()).isoformat()
    except ValueError:
        return None, "invalid_date"

    normalized["band_id"] = band_id
    normalized["band_name"] = band_name
    normalized["city"] = city
    normalized["date_local"] = date_local

    # Official-site AI extraction must never admit stale historical tour dates.
    # Other sources may intentionally carry historical records, so scope this
    # conservative temporal gate to the official-site connector only.
    if normalized.get("source_type") in {"official_site", "official_site_ocr"}:
        today = datetime.now(timezone.utc).date()
        if date.fromisoformat(date_local) < today:
            return None, "event_in_past"

    venue = _clean_text(normalized.get("venue"))
    normalized["venue"] = venue
    raw_country = normalized.get("country_code")
    country_code = _normalize_country_code(raw_country)
    if country_code is None and isinstance(raw_country, str):
        candidate = raw_country.strip().upper()
        if candidate in _VALID_ALPHA2:
            country_code = candidate
    normalized["country_code"] = country_code

    time_local = normalized.get("time_local")
    if time_local not in (None, ""):
        if not isinstance(time_local, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?", time_local.strip()):
            normalized["time_local"] = None
        else:
            normalized["time_local"] = time_local.strip()[:5]

    status = str(normalized.get("status") or "announced").strip().lower()
    normalized["status"] = status if status in _ALLOWED_STATUSES else "announced"

    for field in ("ticket_url", "source_url"):
        value = normalized.get(field)
        if value not in (None, "") and not _valid_http_url(value):
            normalized[field] = None

    for field in ("venue_lat", "venue_lon"):
        value = normalized.get(field)
        if value is not None:
            try:
                number = float(value)
            except (TypeError, ValueError):
                normalized[field] = None
                continue
            limit = 90 if field == "venue_lat" else 180
            if not math.isfinite(number) or not -limit <= number <= limit:
                normalized[field] = None
            else:
                normalized[field] = number
    if (normalized.get("venue_lat") is None) != (normalized.get("venue_lon") is None):
        normalized["venue_lat"] = None
        normalized["venue_lon"] = None

    for field in ("price_min", "price_max"):
        value = normalized.get(field)
        if value is not None:
            try:
                number = float(value)
            except (TypeError, ValueError):
                normalized[field] = None
                continue
            if not math.isfinite(number) or number < 0:
                normalized[field] = None
            else:
                normalized[field] = number
    if (
        normalized.get("price_min") is not None
        and normalized.get("price_max") is not None
        and normalized["price_min"] > normalized["price_max"]
    ):
        normalized["price_min"] = None
        normalized["price_max"] = None

    confidence = normalized.get("confidence")
    if confidence is not None:
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = None
        if confidence is not None and math.isfinite(confidence):
            normalized["confidence"] = min(1.0, max(0.0, confidence))
        else:
            normalized["confidence"] = None

    evidence = normalized.get("raw_evidence")
    if evidence is not None:
        normalized["raw_evidence"] = str(evidence).strip()[:500]

    normalized["event_key"] = make_event_key(band_id, date_local, city, venue)
    return normalized, None


def validate_events(events: list[dict]) -> tuple[list[dict], dict[str, int]]:
    """Validate a batch while returning compact rejection counts for observability."""
    accepted: list[dict] = []
    rejected: dict[str, int] = {}
    for event in events:
        normalized, reason = validate_event(event)
        if normalized is not None:
            accepted.append(normalized)
        else:
            key = reason or "invalid_event"
            rejected[key] = rejected.get(key, 0) + 1
    return accepted, rejected
