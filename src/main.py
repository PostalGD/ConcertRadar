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
import json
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
from src.sources.jambase_api import fetch_jambase_events
from src.sources.official_site import check_official_site
from src.sources.ical_feeds import fetch_ical_events
from src.sources.promoters import check_promoters_and_festivals
from src.sources.rss_feeds import fetch_rss_events
from src.sources.social_and_video import fetch_bluesky_events, fetch_youtube_events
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
    export_ics_calendar,
    resolve_band_interval_hours,
    resolve_band_regions,
    utc_now_iso,
)

BASE_DIR = Path(__file__).resolve().parent.parent
BANDS_PATH = BASE_DIR / "config" / "bands.json"
STATE_PATH = BASE_DIR / "data" / "state.json"
EVENTS_PATH = BASE_DIR / "data" / "events.json"
WEB_DATA_DIR = BASE_DIR / "web" / "data"


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: dict) -> None:
    """Guarda JSON mediante reemplazo atómico y limpia temporales ante cualquier fallo."""
    import os
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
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


def sync_web_data(bands_cfg: dict, events_data: dict, quota: QuotaManager, state: dict) -> None:
    """Exporta los JSON limpios a web/data/ para que la PWA de Android funcione sin backend."""
    save_json(WEB_DATA_DIR / "events.json", events_data)
    export_ics_calendar(events_data.get("events") or [], WEB_DATA_DIR / "concerts.ics")
    save_json(WEB_DATA_DIR / "bands.json", bands_cfg)
    save_json(
        WEB_DATA_DIR / "status.json",
        {
            "last_run_at": state.get("last_run_at"),
            "quotas": quota.get_summary(),
            "tour_history": state.get("tour_history", {}),
        },
    )


def _source_is_due(quota: QuotaManager, entity_id: str, source: str, interval_hours: int, force: bool) -> bool:
    """Return whether a source should run, optionally bypassing its cooldown."""
    return force or quota.is_due_for_check(entity_id, source, interval_hours)


def run_radar(force: bool = False, notify: bool = True) -> dict:
    """Ejecuta una pasada completa; force ignora cadencias y notify controla alertas."""
    load_dotenv(BASE_DIR / ".env")

    bands_cfg = load_json(BANDS_PATH, {"defaults": {}, "bands": []})
    state = load_json(STATE_PATH, {})
    events_data = load_json(EVENTS_PATH, {"schema_version": "1.0", "updated_at": None, "events": []})

    defaults = bands_cfg.get("defaults") or {}
    quota = QuotaManager(state)
    ai_router = FreeAIRouter()

    # 1. Procesar comandos de Telegram desde Android
    bands_modified = process_telegram_commands(bands_cfg, state, quota, events_data)

    collected_events: list[dict] = []
    bands = [b for b in bands_cfg.get("bands", []) if b.get("active", True)]

    # 2. Revisar cada banda activa segun su cadencia
    for band in bands:
        band_id = band["id"]
        watch_regions = resolve_band_regions(band, defaults)
        interval_h = resolve_band_interval_hours(band, defaults)

        # Resolver MusicBrainz MBID una sola vez si falta
        ext_ids = band.setdefault("external_ids", {})
        if not ext_ids.get("musicbrainz_mbid") and _source_is_due(quota, band_id, "musicbrainz_mbid", 168, force):
            mbid = resolve_musicbrainz_mbid(band["name"])
            # Persistir el intento incluso si no hay coincidencia evita repetir
            # consultas fallidas a MusicBrainz en cada ejecución del radar.
            quota.mark_checked(band_id, "musicbrainz_mbid")
            if mbid:
                ext_ids["musicbrainz_mbid"] = mbid
                bands_modified = True

        # --- Fuentes de refresco rapido (segun prioridad: 8h / 24h / 48h) ---
        if _source_is_due(quota, band_id, "official_site", interval_h, force):
            collected_events.extend(check_official_site(band, watch_regions, state, quota, ai_router))

        if _source_is_due(quota, band_id, "rss", interval_h, force):
            collected_events.extend(fetch_rss_events(band, watch_regions, state, quota, ai_router))

        # Explicitly configured iCalendar calendars are free and parsed locally.
        if _source_is_due(quota, band_id, "ical", interval_h, force):
            collected_events.extend(fetch_ical_events(band, watch_regions, state, quota))

        # Zero-cost hard policy: only public/no-key sources are enabled by default.
        # Ticketmaster and YouTube require API keys/quotas; they are deliberately disabled.
        if _source_is_due(quota, band_id, "bluesky", interval_h, force):
            collected_events.extend(fetch_bluesky_events(band, watch_regions, state, quota, ai_router))

        # --- Fuentes diarias / cada 24-48h (busqueda web gratuita) ---
        web_interval = max(24, interval_h)
        # Search vendors and metered APIs are disabled to guarantee 0 EUR.
        # Historical Setlist.fm enrichment is also disabled: API terms/limits may change.

    # 3. Revisar promotoras y festivales espanoles/configurados
    if _source_is_due(quota, "global_promoters", "promoter_check", 8, force):
        collected_events.extend(check_promoters_and_festivals(bands_cfg, state, quota, ai_router))
        quota.mark_checked("global_promoters", "promoter_check")

    # 4. Desduplicar y fusionar con events.json
    existing_events = events_data.get("events") or []
    merged_events, newly_added = deduplicate_and_merge_events(existing_events, collected_events)

    # 5. Enviar alertas para eventos realmente nuevos (Telegram + respaldo Resend)
    notify_enabled = defaults.get("notify_on_new_event", True)
    sent_count = 0
    if notify and notify_enabled:
        pending = [ev for ev in merged_events if not ev.get("notified", False) and ev.get("status") != "cancelled"]
        for ev in pending:
            if send_telegram_message(format_event_message(ev)):
                ev["notified"] = True
                sent_count += 1
        # Email is an optional paid-risk provider and is intentionally disabled in zero-cost mode.

    # 6. Guardar archivos actualizados y exportar datos a la PWA (web/data/)
    state["last_run_at"] = utc_now_iso()
    events_data["updated_at"] = utc_now_iso()
    events_data["events"] = merged_events

    if bands_modified:
        save_json(BANDS_PATH, bands_cfg)
    save_json(STATE_PATH, state)
    save_json(EVENTS_PATH, events_data)
    sync_web_data(bands_cfg, events_data, quota, state)

    return {
        "bands_checked": len(bands),
        "new_events": len(newly_added),
        "total_events": len(merged_events),
        "alerts_sent": sent_count,
        "quotas": quota.get_summary(),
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
    args = parser.parse_args()
    summary = run_radar(force=args.force, notify=not args.no_notify)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
