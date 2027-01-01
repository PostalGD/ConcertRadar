"""
Notificador gratuito y control remoto completo desde Android:
1. Bot de Telegram (~1 msg/s por chat, 0 EUR/mes):
   - Envia alertas formateadas cuando se detectan nuevos conciertos.
   - Comandos desde Android:
     * /add <Banda>           -> Anade una banda nueva a config/bands.json
     * /pause <Banda>         -> Pausa la vigilancia de una banda
     * /resume <Banda>        -> Reactiva una banda pausada
     * /priority <Banda> <high|normal|low> -> Cambia la frecuencia (8h/24h/48h)
     * /list                  -> Lista todas tus bandas y su estado
     * /events                -> Muestra los proximos conciertos detectados
     * /cuotas                -> Muestra el consumo actual de APIs gratuitas
     * /help                  -> Muestra la ayuda de comandos
2. Resend (correo de respaldo: 3.000 correos/mes, 100/dia gratis).
"""

from __future__ import annotations

import os
import re
from html import escape as html_escape
from urllib.parse import urlparse
from datetime import date
from typing import Any

import requests

from src.quota_manager import QuotaManager


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower().strip()).strip("-")
    return slug or "banda-nueva"


def _find_band(bands_cfg: dict, query: str) -> dict | None:
    q = query.strip().lower()
    for b in bands_cfg.get("bands", []):
        if b.get("id", "").lower() == q or b.get("name", "").lower() == q:
            return b
    return None


def format_event_message(ev: dict[str, Any]) -> str:
    """Formatea un evento en un mensaje claro para Telegram con precio y mapa."""
    # Source-derived values are untrusted; escape them before Telegram HTML.
    band = html_escape(str(ev.get("band_name", "Banda")))
    date_local = html_escape(str(ev.get("date_local", "Fecha por confirmar")))
    time_local = f" {html_escape(str(ev['time_local']))}" if ev.get("time_local") else ""
    city = html_escape(str(ev.get("city", "Ciudad")))
    cc = f" ({html_escape(str(ev['country_code']))})" if ev.get("country_code") else ""
    venue = html_escape(str(ev.get("venue") or "Sala por confirmar"))
    addr = f" ({html_escape(str(ev['venue_address']))})" if ev.get("venue_address") else ""
    price_text = ev.get("price_text")
    map_url = ev.get("map_url")
    status = ev.get("status", "announced")
    ticket_url = ev.get("ticket_url") or ev.get("source_url") or ""
    source_type = ev.get("source_type", "web")

    lines = [
        f"🎸 <b>{band}</b> — ¡Nuevo concierto detectado!",
        f"📅 <b>Fecha:</b> {date_local}{time_local}",
        f"📍 <b>Lugar:</b> {venue}{addr} — {city}{cc}",
    ]
    dist_km = ev.get("distance_madrid_km")
    if dist_km is not None:
        dist_label = "En Madrid (0 km)" if dist_km < 25 else f"~{int(round(dist_km)):,} km de Madrid".replace(",", ".")
        lines.append(f"📏 <b>Distancia:</b> {dist_label}")
    if price_text:
        lines.append(f"💶 <b>Precio:</b> {html_escape(str(price_text))}")
    lines.append(
        f"🏷️ <b>Estado:</b> {html_escape(str(status))} | "
        f"<b>Fuente:</b> {html_escape(str(source_type))}"
    )

    def safe_http_url(value: object) -> str | None:
        candidate = str(value or "").strip()
        try:
            parsed = urlparse(candidate)
        except ValueError:
            return None
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
        return html_escape(candidate, quote=True)

    links = []
    safe_ticket_url = safe_http_url(ticket_url)
    safe_map_url = safe_http_url(map_url)
    if safe_ticket_url:
        links.append(f'🎟️ <a href="{safe_ticket_url}">Entradas / Fuente</a>')
    if safe_map_url:
        links.append(f'🗺️ <a href="{safe_map_url}">Ver sala en mapa</a>')
    if links:
        lines.append(" · ".join(links))
    return "\n".join(lines)


def send_telegram_message(text: str) -> bool:
    """Envia un mensaje HTML al chat configurado en Telegram."""
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            },
            timeout=10,
        )
        return resp.status_code == 200
    except Exception:
        return False


def send_resend_email(subject: str, html_body: str, quota: QuotaManager) -> bool:
    """Envia un correo de respaldo con Resend (3.000/mes, 100/dia gratis)."""
    api_key = os.getenv("RESEND_API_KEY")
    to_email = os.getenv("RESEND_TO_EMAIL")
    if not api_key or not to_email or not quota.can_use("resend"):
        return False
    try:
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "from": "Radar de Conciertos <onboarding@resend.dev>",
                "to": [to_email],
                "subject": subject,
                "html": html_body,
            },
            timeout=10,
        )
        if resp.status_code in (200, 201):
            quota.record_usage("resend")
            return True
    except Exception:
        pass
    return False


def process_telegram_commands(
    bands_cfg: dict,
    state: dict,
    quota: QuotaManager,
    events_data: dict | None = None,
) -> bool:
    """
    Lee mensajes pendientes en el bot de Telegram para controlar la app desde Android.
    Devuelve True si modifico bands_cfg.
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    allowed_chat_id = str(os.getenv("TELEGRAM_CHAT_ID") or "")
    if not token or not allowed_chat_id:
        return False

    offset = int(state.get("telegram_last_update_id", 0)) + 1
    try:
        resp = requests.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"offset": offset, "timeout": 2},
            timeout=10,
        )
        if resp.status_code != 200:
            return False
        updates = resp.json().get("result") or []
    except Exception:
        return False

    modified = False
    for upd in updates:
        upd_id = upd.get("update_id", 0)
        if upd_id > state.get("telegram_last_update_id", 0):
            state["telegram_last_update_id"] = upd_id

        msg = upd.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if chat_id != allowed_chat_id:
            continue

        text = (msg.get("text") or "").strip()
        low = text.lower()

        if low.startswith("/add "):
            band_name = text[5:].strip()
            if band_name:
                band_id = _slugify(band_name)
                existing_ids = {b["id"] for b in bands_cfg.get("bands", [])}
                if band_id in existing_ids:
                    send_telegram_message(f"ℹ️ La banda <b>{band_name}</b> ya esta en tu lista.")
                else:
                    bands_cfg.setdefault("bands", []).append({
                        "id": band_id,
                        "name": band_name,
                        "active": True,
                        "priority": "normal",
                        "aliases": [],
                        "exclude_keywords": [],
                        "genres": [],
                        "origin": None,
                        "watch_regions": None,
                        "check_interval_hours": None,
                        "sources": {
                            "official_url": None,
                            "tour_path_hints": ["/tour", "/shows", "/events"],
                            "youtube_handle": None,
                            "youtube_channel_id": None,
                            "bluesky_handle": None,
                            "google_alerts_rss": None,
                            "google_news_query": f'"{band_name}" (tour OR concert OR concierto OR show)',
                        },
                        "external_ids": {
                            "musicbrainz_mbid": None,
                            "ticketmaster_attraction_id": None,
                            "jambase_artist_id": None,
                            "setlistfm_mbid": None,
                        },
                        "notes": "Anadida desde Telegram (/add).",
                    })
                    modified = True
                    send_telegram_message(
                        f"✅ Banda <b>{band_name}</b> anadida (ID: <code>{band_id}</code>). "
                        "Se empezara a vigilar en esta pasada."
                    )

        elif low.startswith("/pause "):
            target = _find_band(bands_cfg, text[7:])
            if target:
                target["active"] = False
                modified = True
                send_telegram_message(f"⏸️ Banda <b>{target['name']}</b> pausada.")
            else:
                send_telegram_message("❌ No encontre esa banda. Usa /list para ver los nombres.")

        elif low.startswith("/resume "):
            target = _find_band(bands_cfg, text[8:])
            if target:
                target["active"] = True
                modified = True
                send_telegram_message(f"▶️ Banda <b>{target['name']}</b> reactivada.")
            else:
                send_telegram_message("❌ No encontre esa banda. Usa /list para ver los nombres.")

        elif low.startswith("/priority "):
            parts = text[10:].strip().rsplit(" ", 1)
            if len(parts) == 2 and parts[1].lower() in ("high", "normal", "low"):
                target = _find_band(bands_cfg, parts[0])
                if target:
                    target["priority"] = parts[1].lower()
                    modified = True
                    send_telegram_message(
                        f"⚡ Prioridad de <b>{target['name']}</b> cambiada a <b>{target['priority']}</b>."
                    )
                else:
                    send_telegram_message("❌ No encontre esa banda.")
            else:
                send_telegram_message("Uso: <code>/priority Nombre Banda high|normal|low</code>")

        elif low == "/list":
            rows = []
            for b in bands_cfg.get("bands", []):
                icon = "🟢" if b.get("active", True) else "⏸️"
                rows.append(f"{icon} <b>{b['name']}</b> ({b.get('priority', 'normal')})")
            body = "\n".join(rows) if rows else "No hay bandas configuradas."
            send_telegram_message(f"🎶 <b>Tus bandas:</b>\n{body}")

        elif low == "/events":
            evs = (events_data or {}).get("events") or []
            if not evs:
                send_telegram_message("📭 Aun no hay conciertos guardados en el radar.")
            else:
                today = date.today().isoformat()
                upcoming = sorted(
                    [e for e in evs if e.get("date_local") and e.get("date_local") >= today and e.get("status") != "cancelled"],
                    key=lambda x: (
                        x.get("distance_madrid_km") if x.get("distance_madrid_km") is not None else 999999.0,
                        x.get("date_local") or "9999-99-99",
                    ),
                )[:10]
                lines = [
                    f"• <b>{e.get('date_local')}</b> — {e.get('band_name')} en {e.get('venue') or '?'} ({e.get('city')})"
                    + (f" [~{int(round(e['distance_madrid_km']))} km]" if e.get("distance_madrid_km") is not None else "")
                    + (f" [{e['price_text']}]" if e.get("price_text") else "")
                    for e in upcoming
                ]
                send_telegram_message("📅 <b>Conciertos (por proximidad a Madrid):</b>\n" + "\n".join(lines))

        elif low == "/cuotas":
            summary = quota.get_summary()
            daily_lines = "\n".join(f"  • {k}: {v}" for k, v in summary["daily"].items())
            monthly_lines = "\n".join(f"  • {k}: {v}" for k, v in summary["monthly"].items())
            send_telegram_message(
                f"📊 <b>Cuotas gratis usadas:</b>\n<b>Diarias:</b>\n{daily_lines}\n<b>Mensuales:</b>\n{monthly_lines}"
            )

        elif low in ("/help", "/start"):
            send_telegram_message(
                "🎸 <b>Comandos de Radar de Conciertos:</b>\n"
                "/add <i>Banda</i> — Vigilar nueva banda\n"
                "/pause <i>Banda</i> — Pausar banda\n"
                "/resume <i>Banda</i> — Reactivar banda\n"
                "/priority <i>Banda high|normal|low</i> — Cambiar frecuencia\n"
                "/list — Ver todas tus bandas\n"
                "/events — Ver conciertos detectados\n"
                "/cuotas — Ver consumo de APIs gratis"
            )

    return modified
