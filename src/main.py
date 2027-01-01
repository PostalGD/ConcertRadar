"""
Orquestador principal de Radar de Conciertos:
- Carga config/bands.json, data/state.json y data/events.json.
- Procesa comandos remotos de Telegram (/add, /pause, /resume, /priority, /list, /events, /cuotas, /help).
- Ejecuta el plan de refresco escalonado (round-robin):
  * Cada 8h / segun prioridad: Web oficial (JSON-LD + hash + OCR), Google Alerts/News RSS,
    YouTube Data API v3, Bluesky, Ticketmaster Discovery API v2 y Promotoras/Festivales.
  * Cada 24-48h (por lotes): TinySearch y Tavily.
  * Semanal (168h): JamBase (delta sync + tope duro), SerpApi (respaldo) y Setlist.fm (historico).
- Desduplica por (band_id, date_local, ciudad_normalizada), guarda estado/eventos,
  sincroniza web/data/ para el panel PWA en Android y envia alertas por Telegram + Resend.
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime, timedelta, timezone
import json
import time
from pathlib import Path

from dotenv import load_dotenv

from src.ai_router import FreeAIRouter
from src.notifier import (
    format_event_message,
    process_telegram_commands,
    send_resend_email,
    send_telegram_message,
)
from src.quota_manager import QuotaManager
from src.persistence import commit_file_batch, publication_lock, recover_file_batch
from src.event_validation import validate_events
from src.sources.jambase_api import fetch_jambase_events
from src.sources.official_site import check_official_site
from src.sources.ical_feeds import fetch_ical_events
from src.sources.promoters import check_promoters_and_festivals
from src.sources.rss_feeds import fetch_rss_events
from src.sources.social_and_video import fetch_bluesky_events, fetch_youtube_events
from src.sources.youtube_rss import fetch_youtube_rss_events
from src.sources.venues import check_venues
from src.sources.ticketmaster import fetch_ticketmaster_events
from src.sources.web_search_and_ids import (
    enrich_setlistfm_history,
    fetch_serpapi_events,
    fetch_tavily_events,
    fetch_tinysearch_events,
    resolve_musicbrainz_mbid,
)
from src.utils import (
    deduplicate_and_merge_events,
    render_ics_calendar,
    resolve_band_interval_hours,
    resolve_band_regions,
    utc_now_iso,
)

BASE_DIR = Path(__file__).resolve().parent.parent
# Mutable crawler data lives outside tracked source/configuration files.
# data/runtime is ignored by Git and survives code updates and branch pulls.
RUNTIME_DATA_DIR = BASE_DIR / "data" / "runtime"
BANDS_SEED_PATH = BASE_DIR / "config" / "bands.json"
BANDS_PATH = RUNTIME_DATA_DIR / "bands.json"
STATE_PATH = RUNTIME_DATA_DIR / "state.json"
EVENTS_PATH = RUNTIME_DATA_DIR / "events.json"
WEB_DATA_DIR = BASE_DIR / "web" / "data"
PUBLICATION_JOURNAL_PATH = RUNTIME_DATA_DIR / ".publication-journal.json"


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)

def _merge_seed_venues(runtime_cfg: dict, seed_cfg: dict) -> bool:
    """Add curated seed venues without replacing user-managed venue records."""
    runtime_venues = runtime_cfg.setdefault("venues", [])
    known_ids = {
        str(venue.get("id")) for venue in runtime_venues
        if isinstance(venue, dict) and venue.get("id")
    }
    added = [
        dict(venue) for venue in (seed_cfg.get("venues") or [])
        if isinstance(venue, dict) and venue.get("id")
        and str(venue["id"]) not in known_ids
    ]
    runtime_venues.extend(added)
    return bool(added)


def _merge_seed_promoters(runtime_cfg: dict, seed_cfg: dict) -> bool:
    """Add newly curated promoter/agenda sources without overwriting user edits."""
    runtime_promoters = runtime_cfg.setdefault("promoters_and_festivals", [])
    known_ids = {
        str(item.get("id")) for item in runtime_promoters
        if isinstance(item, dict) and item.get("id")
    }
    added = [
        dict(item) for item in (seed_cfg.get("promoters_and_festivals") or [])
        if isinstance(item, dict) and item.get("id")
        and str(item["id"]) not in known_ids
    ]
    runtime_promoters.extend(added)
    return bool(added)



def _apply_curated_source_overrides(runtime_cfg: dict, seed_cfg: dict) -> bool:
    """Apply explicitly curated official-source corrections without replacing user settings."""
    overrides = {
        "arctic-monkeys": {
            "official_url": "https://www.arcticmonkeys.com/pages/live",
            "tour_path_hints": [],
        },
    }
    changed = False
    runtime_bands = {
        str(band.get("id")): band
        for band in (runtime_cfg.get("bands") or [])
        if isinstance(band, dict) and band.get("id")
    }
    seed_ids = {
        str(band.get("id"))
        for band in (seed_cfg.get("bands") or [])
        if isinstance(band, dict) and band.get("id")
    }
    source_changed_ids = set()
    for band_id, source_values in overrides.items():
        band = runtime_bands.get(band_id)
        if band is None or band_id not in seed_ids:
            continue
        sources = band.setdefault("sources", {})
        for key, value in source_values.items():
            if sources.get(key) != value:
                sources[key] = value
                source_changed_ids.add(band_id)
                changed = True
    return changed, source_changed_ids


def save_json(path: Path, data: dict) -> None:
    """Guarda JSON mediante reemplazo atómico y limpia temporales ante cualquier fallo."""
    import os
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    # Serialize single-file quota writes with recoverable multi-file snapshots.
    with publication_lock(path.parent / ".publication.lock"):
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temp_file:
                tmp_name = temp_file.name
                json.dump(data, temp_file, indent=2, ensure_ascii=False)
                temp_file.flush()
                os.fsync(temp_file.fileno())
            Path(tmp_name).replace(path)
        finally:
            if tmp_name and os.path.exists(tmp_name):
                os.unlink(tmp_name)


def _json_bytes(data: dict) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def sync_web_data(bands_cfg: dict, events_data: dict, quota: QuotaManager, state: dict) -> None:
    """Publica todos los artefactos PWA como una generación recuperable."""
    files = {
        WEB_DATA_DIR / "events.json": _json_bytes(events_data),
        WEB_DATA_DIR / "concerts.ics": render_ics_calendar(events_data.get("events") or []).encode("utf-8"),
        WEB_DATA_DIR / "bands.json": _json_bytes(bands_cfg),
        WEB_DATA_DIR / "status.json": _json_bytes({
            "last_run_at": state.get("last_run_at"),
            "quotas": quota.get_summary(),
            "tour_history": state.get("tour_history", {}),
            "source_health": state.get("source_health", {}),
            "ai_diagnostics": state.get("ai_diagnostics", {}),
        }),
    }
    commit_file_batch(files, PUBLICATION_JOURNAL_PATH)


def _save_runtime_snapshot(
    bands_cfg: dict, bands_modified: bool, state: dict, events_data: dict,
    quota: QuotaManager,
) -> None:
    """Commit internal source-of-truth files and PWA exports in one recoverable batch."""
    files = {
        STATE_PATH: _json_bytes(state),
        EVENTS_PATH: _json_bytes(events_data),
        WEB_DATA_DIR / "events.json": _json_bytes(events_data),
        WEB_DATA_DIR / "concerts.ics": render_ics_calendar(events_data.get("events") or []).encode("utf-8"),
        WEB_DATA_DIR / "bands.json": _json_bytes(bands_cfg),
        WEB_DATA_DIR / "status.json": _json_bytes({
            "last_run_at": state.get("last_run_at"),
            "quotas": quota.get_summary(),
            "tour_history": state.get("tour_history", {}),
            "source_health": state.get("source_health", {}),
            "ai_diagnostics": state.get("ai_diagnostics", {}),
        }),
    }
    if bands_modified:
        files[BANDS_PATH] = _json_bytes(bands_cfg)
    commit_file_batch(files, PUBLICATION_JOURNAL_PATH)


def _notification_retry_due(state: dict, event_key: str, now: datetime | None = None) -> bool:
    """Return whether a failed notification is eligible for another attempt."""
    retry = (state.get("notification_retries") or {}).get(event_key)
    if not isinstance(retry, dict):
        return True
    raw_next = retry.get("next_attempt_at")
    if not raw_next:
        return True
    try:
        next_attempt = datetime.fromisoformat(str(raw_next).replace("Z", "+00:00"))
        if next_attempt.tzinfo is None:
            next_attempt = next_attempt.replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current >= next_attempt


def _record_notification_failure(
    state: dict, event_key: str, now: datetime | None = None
) -> dict:
    """Persist exponential retry timing, capped at one attempt per 24 hours."""
    retries = state.setdefault("notification_retries", {})
    previous = retries.get(event_key) or {}
    try:
        attempts = max(0, int(previous.get("attempts", 0))) + 1
    except (TypeError, ValueError):
        attempts = 1
    delay_minutes = min(15 * (2 ** min(attempts - 1, 7)), 24 * 60)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    next_attempt = current + timedelta(minutes=delay_minutes)
    record = {
        "attempts": attempts,
        "last_attempt_at": current.astimezone(timezone.utc).isoformat(),
        "next_attempt_at": next_attempt.astimezone(timezone.utc).isoformat(),
    }
    retries[event_key] = record
    return record


def _clear_notification_retry(state: dict, event_key: str) -> None:
    retries = state.get("notification_retries")
    if isinstance(retries, dict):
        retries.pop(event_key, None)
        if not retries:
            state.pop("notification_retries", None)


def _deliver_pending_notifications(
    events: list[dict],
    state: dict,
    send_message=send_telegram_message,
    sleep=time.sleep,
    min_interval_seconds: float = 1.05,
    digest_threshold: int = 6,
) -> int:
    """Deliver a compact digest for large backlogs, otherwise individual alerts.

    The return value counts events successfully represented in Telegram, not
    the number of Telegram API messages. This prevents a first migration or
    long-offline backlog from flooding the user with hundreds of messages.
    """
    import html

    pending = [
        event for event in events
        if (
            not event.get("notified", False)
            and event.get("status") != "cancelled"
            and event.get("event_key")
            and _notification_retry_due(state, event["event_key"])
        )
    ]
    if not pending:
        return 0

    if len(pending) >= max(1, digest_threshold):
        lines = [
            f"🎸 <b>Radar: {len(pending)} conciertos nuevos o pendientes</b>",
            "",
        ]
        for event in pending[:14]:
            artist = html.escape(str(event.get("band_name") or "Artista"))
            date_value = html.escape(str(event.get("date_local") or "Fecha por confirmar"))
            venue = html.escape(str(event.get("venue") or "Sala por confirmar"))
            city = html.escape(str(event.get("city") or ""))
            country = html.escape(str(event.get("country_code") or ""))
            location = " · ".join(part for part in (venue, city, country) if part)
            lines.append(f"• <b>{date_value}</b> — {artist} · {location}")
        omitted = len(pending) - min(len(pending), 14)
        if omitted:
            lines.extend(["", f"… y {omitted} más en la aplicación."])
        lines.extend(["", "📲 <a href=\"https://postalgd.github.io/ConcertRadar/\">Abrir Radar</a>"])
        delivered = bool(send_message("\n".join(lines)))
        if delivered:
            for event in pending:
                event["notified"] = True
                _clear_notification_retry(state, event["event_key"])
            return len(pending)
        for event in pending:
            _record_notification_failure(state, event["event_key"])
        return 0

    sent_count = 0
    last_attempt_at: float | None = None
    for event in pending:
        if last_attempt_at is not None:
            elapsed = time.perf_counter() - last_attempt_at
            remaining = min_interval_seconds - elapsed
            if remaining > 0:
                sleep(remaining)
        last_attempt_at = time.perf_counter()
        if send_message(format_event_message(event)):
            event["notified"] = True
            _clear_notification_retry(state, event["event_key"])
            sent_count += 1
        else:
            _record_notification_failure(state, event["event_key"])
    return sent_count


def _source_is_due(quota: QuotaManager, entity_id: str, source: str, interval_hours: int, force: bool) -> bool:
    """Apply the normal source cadence plus exponential backoff after failed scans."""
    if force:
        return True
    if not quota.is_due_for_check(entity_id, source, interval_hours):
        return False

    record = (
        (quota.state.get("source_health") or {})
        .get(entity_id, {})
        .get(source, {})
    )
    if not isinstance(record, dict) or record.get("status") not in {"error", "partial"}:
        return True
    try:
        failures = max(1, int(record.get("failure_count", 1)))
        last_attempt = datetime.fromisoformat(str(record["last_attempt_at"]).replace("Z", "+00:00"))
        if last_attempt.tzinfo is None:
            last_attempt = last_attempt.replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return True
    delay_minutes = min(15 * (2 ** min(failures - 1, 5)), 6 * 60)
    return datetime.now(timezone.utc) >= last_attempt + timedelta(minutes=delay_minutes)


def _run_source(
    label: str, operation, progress: bool, state: dict | None = None,
    entity_id: str | None = None, source_id: str | None = None,
) -> list[dict]:
    """Run a connector and persist an honest health record for this attempt."""
    started = time.perf_counter()
    attempted_at = datetime.now(timezone.utc).isoformat()
    previous_check = None
    if state is not None and entity_id and source_id:
        previous_check = (
            (state.get("last_checked") or {})
            .get(entity_id, {})
            .get(source_id)
        )
    if progress:
        print(f"  -> {label}: consultando...", flush=True)
    try:
        events = operation()
    except Exception as exc:
        elapsed = time.perf_counter() - started
        if state is not None and entity_id and source_id:
            record = state.setdefault("source_health", {}).setdefault(entity_id, {}).setdefault(source_id, {})
            try:
                previous_failures = max(0, int(record.get("failure_count", 0) or 0))
            except (TypeError, ValueError):
                previous_failures = 0
            failures = previous_failures + 1
            record.update({
                "status": "error", "last_attempt_at": attempted_at,
                "failure_count": failures,
                "last_error": f"{type(exc).__name__}: {str(exc)[:240]}",
                "duration_seconds": round(elapsed, 2),
            })
        # A failed connector must not abort the whole crawl. The caller's
        # next checkpoint persists this error together with completed work.
        if source_id == "promoters" and state is not None:
            state["_promoters_scan_incomplete"] = True
        if progress:
            print(f"  !! {label}: error ({elapsed:.1f}s): {type(exc).__name__}; se continuará", flush=True)
        return []

    elapsed = time.perf_counter() - started
    incomplete_key = f"_{source_id}_scan_incomplete" if source_id else None
    blocked_key = f"_{source_id}_scan_blocked_urls" if source_id else None
    incomplete = bool(state.get(incomplete_key)) if state is not None and incomplete_key else False
    blocked_urls = state.get(blocked_key) or [] if state is not None and blocked_key else []
    partial = incomplete or bool(blocked_urls)
    if state is not None and entity_id and source_id:
        # A stale pre-existing cadence marker is not proof that this attempt
        # completed. Connectors with explicit acknowledgement must refresh it.
        acknowledgement_required = {
            "official_site", "ical", "youtube_rss", "rss_discovery", "bluesky",
            "youtube", "ticketmaster", "tavily", "serpapi", "tinysearch", "setlistfm",
        }
        current_check = (
            (state.get("last_checked") or {})
            .get(entity_id, {})
            .get(source_id)
        )
        if (
            not partial
            and source_id in acknowledgement_required
            and previous_check is not None
            and current_check == previous_check
        ):
            partial = True

        record = state.setdefault("source_health", {}).setdefault(entity_id, {}).setdefault(source_id, {})
        try:
            failures = max(0, int(record.get("failure_count", 0) or 0))
        except (TypeError, ValueError):
            failures = 0
        if partial:
            failures += 1
        else:
            failures = 0
        record.update({
            "status": "partial" if partial else "completed",
            "last_attempt_at": attempted_at,
            "failure_count": failures,
            "last_error": (
                "One or more configured endpoints failed; retry pending."
                if incomplete else (
                    f"robots.txt blocked {len(blocked_urls)} configured URL(s)."
                    if blocked_urls else (
                        "Connector did not acknowledge a complete scan; retry pending."
                        if partial else None
                    )
                )
            ),
            "events_found": len(events), "duration_seconds": round(elapsed, 2),
        })
        if not partial:
            record["last_success_at"] = utc_now_iso()
    if progress:
        result_label = f"{len(events)} eventos" if events else "sin eventos coincidentes"
        suffix = "; revisión parcial, se reintentará" if partial else ""
        print(f"  <- {label}: {result_label}{suffix} ({elapsed:.1f}s)", flush=True)
    return events


def _run_lookup(label: str, operation, progress: bool):
    """Run a metadata lookup without misreporting its result as concert events."""
    started = time.perf_counter()
    if progress:
        print(f"  -> {label}: consultando...", flush=True)
    result = operation()
    elapsed = time.perf_counter() - started
    if progress:
        status = "identificador encontrado" if result else "sin coincidencia"
        print(f"  <- {label}: {status} ({elapsed:.1f}s)", flush=True)
    return result


def _checkpoint_runtime_snapshot(
    bands_cfg: dict,
    bands_modified: bool,
    state: dict,
    events_data: dict,
    quota: QuotaManager,
    collected_events: list[dict],
) -> tuple[int, dict[str, int]]:
    """Persist completed source work so an interrupted crawl can resume safely."""
    valid_events, rejected = validate_events(collected_events)
    merged_events, newly_added = deduplicate_and_merge_events(
        events_data.get("events") or [], valid_events
    )
    events_data["events"] = merged_events
    events_data["updated_at"] = utc_now_iso()
    _save_runtime_snapshot(bands_cfg, bands_modified, state, events_data, quota)
    if os.getenv("RADAR_RUNTIME_CHECKPOINTS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}:
        from src.remote_checkpoint import publish_completed_checkpoint
        publish_completed_checkpoint("banda/global")
    collected_events.clear()
    return len(newly_added), rejected


def run_radar(force: bool = False, notify: bool = True, progress: bool = False) -> dict:
    """Ejecuta una pasada completa; force ignora cadencias y notify controla alertas."""
    load_dotenv(BASE_DIR / ".env")
    # Gemini's explicit project .env setting must be authoritative for this local
    # application. A stale shell-level false must not silently disable the key.
    from dotenv import dotenv_values
    local_env = dotenv_values(BASE_DIR / ".env")
    # Keep all provider credentials/flags sourced consistently from the project .env.
    # This prevents stale parent-shell values from silently disabling or redirecting
    # configured free integrations. Secrets are never logged.
    provider_settings = (
        "GEMINI_FREE_TIER_ENABLED", "GEMINI_API_KEY", "GEMINI_MODEL",
        "CLOUDFLARE_FREE_TIER_ENABLED", "CLOUDFLARE_ACCOUNT_ID",
        "CLOUDFLARE_API_TOKEN", "GROQ_FREE_TIER_ENABLED", "GROQ_API_KEY",
        "TAVILY_FREE_TIER_ENABLED", "TAVILY_API_KEY",
        "SERPAPI_FREE_TIER_ENABLED", "SERPAPI_API_KEY",
        "TINYFISH_FREE_TIER_ENABLED", "TINYFISH_API_KEY",
        "SETLISTFM_ENABLED", "SETLISTFM_API_KEY", "YOUTUBE_API_KEY",
    )
    for setting in provider_settings:
        if setting in local_env and local_env[setting] is not None:
            os.environ[setting] = str(local_env[setting])

    # Recover an interrupted multi-file publication before loading any snapshot.
    RUNTIME_DATA_DIR.mkdir(parents=True, exist_ok=True)
    recover_file_batch(PUBLICATION_JOURNAL_PATH)

    # Bootstrap the mutable runtime catalogue once from the tracked seed.
    # Subsequent Telegram/PWA changes are persisted only under data/runtime.
    if not BANDS_PATH.exists():
        seed = load_json(BANDS_SEED_PATH, {"defaults": {}, "bands": []})
        save_json(BANDS_PATH, seed)
    bands_cfg = load_json(BANDS_PATH, {"defaults": {}, "bands": []})
    seed_cfg = load_json(BANDS_SEED_PATH, {"defaults": {}, "bands": [], "venues": []})
    # Merge only new venue IDs; preserve all personal runtime configuration.
    bands_modified = _merge_seed_venues(bands_cfg, seed_cfg)
    bands_modified = _merge_seed_promoters(bands_cfg, seed_cfg) or bands_modified
    source_overrides_changed, changed_source_band_ids = _apply_curated_source_overrides(bands_cfg, seed_cfg)
    bands_modified = source_overrides_changed or bands_modified
    state = load_json(STATE_PATH, {})
    # A changed official URL invalidates only that source's old cadence marker.
    # This forces the new page to be fetched once without disturbing other sources.
    for changed_band_id in changed_source_band_ids:
        (state.setdefault("last_checked", {}).setdefault(changed_band_id, {})).pop("official_site", None)
    events_data = load_json(EVENTS_PATH, {"schema_version": "1.0", "updated_at": None, "events": []})

    defaults = bands_cfg.get("defaults") or {}
    quota = QuotaManager(state)
    ai_router = FreeAIRouter(quota_manager=quota, persist_quota=lambda: save_json(STATE_PATH, state))

    # 1. Procesar comandos de Telegram desde Android
    if progress:
        print("[1/5] Procesando comandos y preparando bandas...", flush=True)
    bands_modified = process_telegram_commands(bands_cfg, state, quota, events_data) or bands_modified

    collected_events: list[dict] = []
    bands = [b for b in bands_cfg.get("bands", []) if b.get("active", True)]
    run_started = time.perf_counter()
    run_started_at = datetime.now(timezone.utc)
    checkpoint_new_events = 0
    checkpoint_rejections: dict[str, int] = {}

    # 2. Revisar cada banda activa segun su cadencia
    for index, band in enumerate(bands, start=1):
        band_id = band["id"]
        if progress:
            print(f"[2/5] Banda {index}/{len(bands)}: {band.get('name', band_id)}", flush=True)
        watch_regions = resolve_band_regions(band, defaults)
        interval_h = resolve_band_interval_hours(band, defaults)
        band_sources = band.get("sources") or {}
        # A band with no persisted events gets a wider, still bounded Google News
        # scan. Existing successful bands retain the cheaper single-market cadence.
        has_persisted_events = any(
            event.get("band_id") == band_id
            for event in (events_data.get("events") or [])
            if isinstance(event, dict)
        )

        # Resolver MusicBrainz MBID una sola vez si falta
        ext_ids = band.setdefault("external_ids", {})
        if not ext_ids.get("musicbrainz_mbid") and _source_is_due(quota, band_id, "musicbrainz_mbid", 168, force):
            mbid = _run_lookup(
                f"{band['name']} · MusicBrainz",
                lambda: resolve_musicbrainz_mbid(band["name"]),
                progress,
            )
            # Persistir el intento incluso si no hay coincidencia evita repetir
            # consultas fallidas a MusicBrainz en cada ejecución del radar.
            quota.mark_checked(band_id, "musicbrainz_mbid")
            if mbid:
                ext_ids["musicbrainz_mbid"] = mbid
                bands_modified = True

        # --- Fuentes de refresco rapido (segun prioridad: 8h / 24h / 48h) ---
        # Las marcas last_checked heredadas no incluyen evidencia de ejecucion.
        # Si hay URL oficial pero falta source_health, hacemos una primera pasada
        # instrumentada; despues vuelve a aplicarse la cadencia normal.
        official_url = band_sources.get("official_url")
        official_health = (state.get("source_health") or {}).get(band_id, {}).get("official_site")
        official_needs_audited_scan = bool(official_url) and not isinstance(official_health, dict)
        if official_needs_audited_scan or _source_is_due(quota, band_id, "official_site", interval_h, force):
            collected_events.extend(_run_source(
                "Web oficial",
                lambda: check_official_site(band, watch_regions, state, quota, ai_router),
                progress, state, band_id, "official_site",
            ))
            state.pop("_official_site_scan_incomplete", None)
            state.pop("_official_site_scan_blocked_urls", None)

        rss_has_configured_feeds = bool(band_sources.get("google_alerts_rss") or band_sources.get("rss_feeds"))
        if not has_persisted_events and ai_router.text_extraction_available:
            # Zero-result bands get a separate 72h discovery cadence, independent
            # from the ordinary RSS marker. This ensures they are not starved just
            # because a narrow single-market scan ran recently.
            if _source_is_due(quota, band_id, "rss_discovery", 72, force):
                def _run_zero_result_rss_discovery():
                    discovered = fetch_rss_events(
                        band, watch_regions, state, quota, ai_router,
                        discovery_mode=True,
                    )
                    quota.mark_checked(band_id, "rss_discovery")
                    return discovered

                collected_events.extend(_run_source(
                    "RSS discovery ampliado",
                    _run_zero_result_rss_discovery,
                    progress, state, band_id, "rss_discovery",
                ))
        elif (rss_has_configured_feeds or ai_router.text_extraction_available) and _source_is_due(quota, band_id, "rss", interval_h, force):
            collected_events.extend(_run_source(
                "RSS/Atom",
                lambda: fetch_rss_events(band, watch_regions, state, quota, ai_router),
                progress, state, band_id, "rss",
            ))

        # A previous successful discovery must not make a band permanently
        # invisible to broader searches. Bands with persisted history receive
        # an alias/multi-market refresh weekly; zero-history bands keep the
        # faster 72-hour discovery cadence above.
        if has_persisted_events and ai_router.text_extraction_available and _source_is_due(
            quota, band_id, "rss_discovery_refresh", 168, force
        ):
            def _run_historical_band_discovery():
                discovered = fetch_rss_events(
                    band, watch_regions, state, quota, ai_router,
                    discovery_mode=True,
                )
                quota.mark_checked(band_id, "rss_discovery_refresh")
                return discovered

            collected_events.extend(_run_source(
                "RSS discovery histórico",
                _run_historical_band_discovery,
                progress, state, band_id, "rss_discovery_refresh",
            ))

        # Explicitly configured iCalendar calendars are free and parsed locally.
        if band_sources.get("ical_feeds") and _source_is_due(quota, band_id, "ical", interval_h, force):
            collected_events.extend(_run_source(
                "iCalendar",
                lambda: fetch_ical_events(band, watch_regions, state, quota),
                progress, state, band_id, "ical",
            ))

        # Public YouTube Atom feeds require no API key or Data API quota.
        if ai_router.text_extraction_available and (band_sources.get("youtube_channel_id") or band_sources.get("youtube_handle")) and _source_is_due(quota, band_id, "youtube_rss", interval_h, force):
            collected_events.extend(_run_source(
                "YouTube RSS",
                lambda: fetch_youtube_rss_events(band, watch_regions, state, quota, ai_router),
                progress, state, band_id, "youtube_rss",
            ))

        if ai_router.text_extraction_available and band_sources.get("bluesky_handle") and _source_is_due(quota, band_id, "bluesky", interval_h, force):
            collected_events.extend(_run_source(
                "Bluesky",
                lambda: fetch_bluesky_events(band, watch_regions, state, quota, ai_router),
                progress, state, band_id, "bluesky",
            ))

        # Optional official APIs with published no-cost quotas. They remain
        # dormant until the user supplies their keys; hard local limits apply.
        if ai_router.text_extraction_available and os.getenv("YOUTUBE_API_KEY") and (band_sources.get("youtube_channel_id") or band_sources.get("youtube_handle")) and _source_is_due(quota, band_id, "youtube", interval_h, force):
            collected_events.extend(_run_source(
                "YouTube Data API",
                lambda: fetch_youtube_events(band, watch_regions, state, quota, ai_router),
                progress, state, band_id, "youtube",
            ))

        # Ticketmaster remains deliberately disabled: account/API access was not available.
        
        # TinyFish TinySearch is opt-in and runs at most weekly per band.
        if (
            os.getenv("TINYFISH_FREE_TIER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
            and os.getenv("TINYFISH_API_KEY")
            and _source_is_due(quota, band_id, "tinysearch", 168, force)
        ):
            collected_events.extend(_run_source(
                "TinyFish TinySearch",
                lambda: fetch_tinysearch_events(band, watch_regions, quota, ai_router),
                progress, state, band_id, "tinysearch",
            ))

        # Setlist.fm enriches historical tour context; it never creates upcoming events.
        if (
            os.getenv("SETLISTFM_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
            and os.getenv("SETLISTFM_API_KEY")
            and _source_is_due(quota, band_id, "setlistfm", 168, force)
        ):
            ext_ids = band.get("external_ids") or {}
            if ext_ids.get("musicbrainz_mbid") or ext_ids.get("setlistfm_mbid"):
                _run_source(
                    "Setlist.fm histórico",
                    lambda: (enrich_setlistfm_history(band, state, quota), [])[1],
                    progress, state, band_id, "setlistfm",
                )

        # --- Búsqueda web de refuerzo, con cuotas gratuitas y cadencia semanal ---
        # Tavily Free: 1.000 créditos/mes sin tarjeta; activación explícita.
        if ai_router.text_extraction_available and os.getenv("TAVILY_FREE_TIER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"} and os.getenv("TAVILY_API_KEY") and _source_is_due(quota, band_id, "tavily", 168, force):
            collected_events.extend(_run_source(
                "Tavily Free",
                lambda: fetch_tavily_events(band, watch_regions, quota, ai_router),
                progress, state, band_id, "tavily",
            ))

        # SerpApi Free: verify the account is actually on the $0 plan before searching.
        if ai_router.text_extraction_available and os.getenv("SERPAPI_FREE_TIER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"} and os.getenv("SERPAPI_API_KEY") and _source_is_due(quota, band_id, "serpapi", 168, force):
            collected_events.extend(_run_source(
                "SerpApi Free",
                lambda: fetch_serpapi_events(band, watch_regions, quota, ai_router),
                progress, state, band_id, "serpapi",
            ))

        # JamBase/TinyFish/Setlist.fm remain disabled until their current free-tier
        # terms, endpoints and historical-event mapping have been verified.

        # Commit each completed band independently. If a later source hangs or the
        # process is interrupted, earlier events, hashes and cadence markers survive.
        added_now, rejected_now = _checkpoint_runtime_snapshot(
            bands_cfg, bands_modified, state, events_data, quota, collected_events
        )
        checkpoint_new_events += added_now
        for reason, count in rejected_now.items():
            checkpoint_rejections[reason] = checkpoint_rejections.get(reason, 0) + count
        if progress:
            print(f"  [Checkpoint] Banda {index}/{len(bands)} guardada; {len(events_data.get('events') or [])} eventos persistidos.", flush=True)

    # 3. Revisar promotoras y festivales espanoles/configurados
    if _source_is_due(quota, "global_promoters", "promoter_check", 8, force):
        if progress:
            print(f"[3/5] Promotoras y festivales ({len(bands_cfg.get('promoters_and_festivals', []))} configurados)...", flush=True)
        collected_events.extend(_run_source(
            "Promotoras/festivales",
            lambda: check_promoters_and_festivals(bands_cfg, state, quota, ai_router, progress=progress),
            progress, state, "global", "promoters",
        ))
        promoter_scan_incomplete = bool(state.pop("_promoters_scan_incomplete", False))
        state.pop("_promoters_scan_blocked_urls", None)
        if not promoter_scan_incomplete:
            quota.mark_checked("global_promoters", "promoter_check")
        elif progress:
            print("  <- Promotoras/festivales: revisión incompleta; se reintentará en la próxima ejecución.", flush=True)

    # 3b. Consultar agendas y calendarios de salas configuradas.
    venue_count = len(bands_cfg.get("venues") or [])
    if venue_count and _source_is_due(quota, "global_venues", "venue_check", 12, force):
        if progress:
            print(f"[3b/5] Salas y agendas ({venue_count} configuradas)...", flush=True)
        collected_events.extend(_run_source(
            "Salas/agendas",
            lambda: check_venues(bands_cfg, state, quota, ai_router=ai_router, progress=progress),
            progress, state, "global", "venues",
        ))
        state.pop("_venues_scan_incomplete", None)
        state.pop("_venues_scan_blocked_urls", None)

    # Checkpoint global sources too, so completed promoter/venue work survives
    # even if a future post-processing or notification step fails.
    if collected_events:
        added_now, rejected_now = _checkpoint_runtime_snapshot(
            bands_cfg, bands_modified, state, events_data, quota, collected_events
        )
        checkpoint_new_events += added_now
        for reason, count in rejected_now.items():
            checkpoint_rejections[reason] = checkpoint_rejections.get(reason, 0) + count

    # 4. Desduplicar y fusionar con events.json
    existing_events = events_data.get("events") or []
    if progress:
        print(f"[4/5] Verificando resultado final; {checkpoint_new_events} eventos nuevos ya guardados por checkpoints...", flush=True)
    valid_events, rejected_events = validate_events(collected_events)
    merged_events, newly_added = deduplicate_and_merge_events(existing_events, valid_events)
    for reason, count in checkpoint_rejections.items():
        rejected_events[reason] = rejected_events.get(reason, 0) + count

    # 5. Enviar alertas para eventos realmente nuevos (Telegram + respaldo Resend)
    notify_enabled = defaults.get("notify_on_new_event", True)
    sent_count = 0
    push_summary = {"sent": 0, "failed": 0, "skipped": 0, "configured": False}
    if notify and notify_enabled:
        sent_count = _deliver_pending_notifications(merged_events, state)
        # Push is independent of Telegram's notified flag and only receives this
        # run's genuinely new events. Existing history is never replayed to new devices.
        from src.push_notifications import deliver_push_notifications
        push_summary = deliver_push_notifications(newly_added, state)
        if progress and push_summary.get("configured"):
            print(
                f"Web Push: {push_summary['sent']} enviados, "
                f"{push_summary['failed']} fallidos, {push_summary['skipped']} omitidos.",
                flush=True,
            )
        # Email is an optional paid-risk provider and is intentionally disabled in zero-cost mode.

    # 6. Guardar archivos actualizados y exportar datos a la PWA (web/data/)
    state["last_run_at"] = utc_now_iso()
    state["ai_diagnostics"] = ai_router.get_diagnostics()
    events_data["updated_at"] = utc_now_iso()
    events_data["events"] = merged_events

    if progress:
        print("[5/5] Publicando snapshot recuperable (datos + PWA)...", flush=True)
    _save_runtime_snapshot(bands_cfg, bands_modified, state, events_data, quota)
    if os.getenv("RADAR_RUNTIME_CHECKPOINTS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}:
        from src.remote_checkpoint import publish_completed_checkpoint
        publish_completed_checkpoint("final", force=True)

    if progress:
        elapsed = time.perf_counter() - run_started
        print(f"Rastreo terminado en {elapsed / 60:.1f} min. {checkpoint_new_events + len(newly_added)} nuevos; {len(merged_events)} totales.", flush=True)

    source_outcomes = {"completed": 0, "partial": 0, "error": 0}
    sources_attempted = 0
    for entity_sources in (state.get("source_health") or {}).values():
        if not isinstance(entity_sources, dict):
            continue
        for record in entity_sources.values():
            if not isinstance(record, dict):
                continue
            attempted_at = str(record.get("last_attempt_at") or "")
            try:
                attempted_at_dt = datetime.fromisoformat(attempted_at.replace("Z", "+00:00"))
            except ValueError:
                continue
            if attempted_at_dt < run_started_at:
                continue
            sources_attempted += 1
            status = record.get("status")
            if status in source_outcomes:
                source_outcomes[status] += 1

    return {
        # Kept for compatibility; this counts active bands iterated, not source calls.
        "bands_checked": len(bands),
        "bands_considered": len(bands),
        "sources_attempted": sources_attempted,
        "source_outcomes": source_outcomes,
        "new_events": checkpoint_new_events + len(newly_added),
        "rejected_events": sum(rejected_events.values()),
        "rejection_reasons": rejected_events,
        "total_events": len(merged_events),
        "alerts_sent": sent_count,
        "push_notifications": push_summary,
        "quotas": quota.get_summary(),
        "ai_diagnostics": ai_router.get_diagnostics(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Radar de Conciertos")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignora las cadencias y ejecuta todas las fuentes habilitadas.",
    )
    parser.add_argument(
        "--no-notify",
        action="store_true",
        help="No envía alertas durante esta ejecución.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Oculta el progreso; solo imprime el resumen final.",
    )
    args = parser.parse_args()
    summary = run_radar(force=args.force, notify=not args.no_notify, progress=not args.quiet)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
