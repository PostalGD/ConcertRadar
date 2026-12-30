"""Zero-dependency iCalendar ingestion for explicitly configured band feeds.

Only VEVENTs with an explicit DTSTART and a matching band name/alias are
accepted. The parser intentionally avoids guessing dates from publication data.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any
from urllib.parse import urlparse

import requests
from src.http_client import request_get

from src.utils import (
    compute_hash,
    is_excluded,
    make_event_key,
    region_matches,
    utc_now_iso,
)


def _unfold_ical_lines(text: str) -> list[str]:
    """Unfold RFC 5545 continuation lines without losing UTF-8 content."""
    physical = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    logical: list[str] = []
    for line in physical:
        if line.startswith((" ", "\t")) and logical:
            logical[-1] += line[1:]
        else:
            logical.append(line)
    return logical


def _parse_ical_datetime(value: str) -> tuple[str, str | None, str | None] | None:
    """Return local date, local time and timezone marker from DTSTART."""
    raw = value.strip()
    if re.fullmatch(r"\d{8}", raw):
        try:
            return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8])).isoformat(), None, None
        except ValueError:
            return None

    match = re.fullmatch(r"(\d{8})T(\d{2})(\d{2})(\d{2})(Z)?", raw)
    if not match:
        return None
    try:
        parsed_date = date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
        hour, minute, second = map(int, match.group(2, 3, 4))
        datetime(parsed_date.year, parsed_date.month, parsed_date.day, hour, minute, second)
    except ValueError:
        return None
    time_local = f"{hour:02d}:{minute:02d}" + (f":{second:02d}" if second else "")
    return parsed_date.isoformat(), time_local, "UTC" if match.group(5) else None


def _unescape_ical_text(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    ).strip()


def parse_ical_events(
    text: str,
    band: dict,
    watch_regions: list[str],
    source_url: str,
) -> list[dict[str, Any]]:
    """Parse matching VEVENTs; reject incomplete or invalid records."""
    events: list[dict[str, Any]] = []
    current: dict[str, tuple[str, dict[str, str]]] | None = None

    for line in _unfold_ical_lines(text):
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            current = {}
            continue
        if upper == "END:VEVENT":
            if current is None:
                continue
            summary = _unescape_ical_text(current.get("SUMMARY", ("", {}))[0])
            description = _unescape_ical_text(current.get("DESCRIPTION", ("", {}))[0])
            combined = f"{summary}\n{description}"
            names = [band.get("name", "")] + (band.get("aliases") or [])
            if is_excluded(combined, band.get("exclude_keywords")) or not any(
                name and name.casefold() in combined.casefold() for name in names
            ):
                current = None
                continue

            start = current.get("DTSTART")
            if not start:
                current = None
                continue
            parsed = _parse_ical_datetime(start[0])
            if parsed is None:
                current = None
                continue
            date_local, time_local, timezone = parsed
            location = _unescape_ical_text(current.get("LOCATION", ("", {}))[0])
            # RFC 5545 LOCATION is free text. Only split a final ", CC" suffix
            # when it is a plausible two-letter country code.
            city = location
            country_code = None
            if "," in location:
                candidate_city, candidate_country = location.rsplit(",", 1)
                candidate_country = candidate_country.strip().upper()
                if len(candidate_country) == 2 and candidate_country.isalpha():
                    city, country_code = candidate_city.strip(), candidate_country
            if not city or not region_matches(country_code, watch_regions):
                current = None
                continue

            venue = _unescape_ical_text(current.get("X-VENUE", ("", {}))[0]) or None
            url = current.get("URL", ("", {}))[0].strip() or source_url
            status_raw = current.get("STATUS", ("", {}))[0].upper()
            status = "cancelled" if status_raw == "CANCELLED" else "announced"
            events.append({
                "event_key": make_event_key(band["id"], date_local, city, venue),
                "band_id": band["id"],
                "band_name": band["name"],
                "date_local": date_local,
                "time_local": time_local,
                "timezone": timezone,
                "venue": venue,
                "city": city,
                "country_code": country_code,
                "status": status,
                "ticket_url": url,
                "source_type": "ical",
                "source_url": source_url,
                "confidence": 0.9,
                "raw_evidence": combined[:160],
                "first_seen_at": utc_now_iso(),
                "notified": False,
            })
            current = None
            continue

        if current is None or ":" not in line:
            continue
        left, value = line.split(":", 1)
        property_parts = left.split(";")
        property_name = property_parts[0].upper()
        params: dict[str, str] = {}
        for part in property_parts[1:]:
            if "=" in part:
                key, param_value = part.split("=", 1)
                params[key.upper()] = param_value.strip('"')
        current[property_name] = (value, params)

    return events


def fetch_ical_events(
    band: dict,
    watch_regions: list[str],
    state: dict,
    quota: Any | None = None,
) -> list[dict[str, Any]]:
    """Fetch user-configured iCalendar URLs with content hashes and bounded timeouts."""
    sources = band.get("sources") or {}
    urls = sources.get("ical_feeds") or []
    if not isinstance(urls, list):
        return []

    page_hashes = state.setdefault("page_hashes", {})
    collected: list[dict[str, Any]] = []
    valid_urls = list(dict.fromkeys(url.strip() for url in urls if isinstance(url, str) and url.strip()))
    successful_fetches = 0
    attempted_fetches = 0
    for raw_url in valid_urls:
        url = raw_url.strip()
        parsed_url = urlparse(url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            continue
        attempted_fetches += 1
        try:
            response = request_get(url, timeout=20, headers={"User-Agent": "RadarConciertosBot/1.0"})
            response.raise_for_status()
            content_hash = compute_hash(response.text)
        except requests.RequestException:
            continue
        successful_fetches += 1

        hash_key = f"ical:{band['id']}:{compute_hash(url)}"
        if page_hashes.get(hash_key) == content_hash:
            continue
        events = parse_ical_events(response.text, band, watch_regions, url)
        collected.extend(events)
        # A successfully downloaded and parsed calendar can be acknowledged even
        # when it contains no matching concerts; changed content will be retried.
        page_hashes[hash_key] = content_hash

    # Failed downloads must remain due for retry; don't suppress them for a full
    # source interval. A successful empty calendar is still a valid check.
    if quota is not None and attempted_fetches > 0 and successful_fetches == attempted_fetches:
        quota.mark_checked(band["id"], "ical")

    return collected
