"""Optional Web Push delivery for newly discovered concert events."""
from __future__ import annotations
import json, os
from urllib.parse import urlparse
import requests

def _configuration():
    base = os.getenv("RADAR_PUSH_API_URL", "").strip().rstrip("/")
    token = os.getenv("RADAR_PUSH_API_TOKEN", "").strip()
    private_key = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    subject = os.getenv("VAPID_SUBJECT", "").strip()
    if not all((base, token, private_key, subject)): return None
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.netloc: return None
    return base, token, private_key, subject

def deliver_push_notifications(events, state, *, http=requests, webpush_sender=None):
    """Send only newly discovered events to opted-in devices; retry failures safely."""
    config = _configuration()
    if not config or not events:
        return {"sent": 0, "failed": 0, "skipped": len(events), "configured": bool(config)}
    base, token, private_key, subject = config
    try:
        response = http.get(f"{base}/api/subscriptions", headers={"Authorization": f"Bearer {token}"}, timeout=(5, 15))
        response.raise_for_status()
        subscriptions = response.json().get("subscriptions", [])
    except (requests.RequestException, ValueError, TypeError):
        return {"sent": 0, "failed": len(events), "skipped": 0, "configured": True, "registry_error": True}
    if webpush_sender is None:
        try:
            from pywebpush import webpush
            webpush_sender = webpush
        except ImportError:
            return {"sent": 0, "failed": 0, "skipped": len(events), "configured": True, "dependency_missing": True}
    sent = failed = skipped = 0
    delivered = state.setdefault("push_delivered", {})
    for event in events:
        event_key = str(event.get("event_key") or "")
        if not event_key:
            skipped += 1
            continue
        band_id = str(event.get("band_id") or "")
        for row in subscriptions:
            endpoint_hash = str(row.get("endpoint_hash") or "")
            if not endpoint_hash: continue
            try: band_ids = json.loads(row.get("band_ids") or "[]")
            except (TypeError, ValueError): band_ids = []
            if row.get("mode") != "all" and band_id not in band_ids:
                skipped += 1
                continue
            delivery_key = f"{event_key}:{endpoint_hash}"
            if delivered.get(delivery_key):
                skipped += 1
                continue
            payload = {
                "title": f"Nuevo concierto: {event.get('band_name') or 'Artista'}",
                "body": " · ".join(str(x) for x in (event.get("date_local"), event.get("venue"), event.get("city")) if x),
                "url": "https://postalgd.github.io/ConcertRadar/",
                "tag": f"radar-{event_key[:48]}", "event_key": event_key
            }
            subscription = {"endpoint": row.get("endpoint"), "keys": {"p256dh": row.get("p256dh"), "auth": row.get("auth")}}
            try:
                webpush_sender(subscription_info=subscription, data=json.dumps(payload, ensure_ascii=False), vapid_private_key=private_key, vapid_claims={"sub": subject}, ttl=86400)
                delivered[delivery_key] = True
                sent += 1
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (404, 410):
                    try: http.delete(f"{base}/api/subscriptions/{endpoint_hash}", headers={"Authorization": f"Bearer {token}"}, timeout=(5, 10))
                    except requests.RequestException: pass
                failed += 1
    if len(delivered) > 5000:
        for key in list(delivered)[:len(delivered) - 5000]: delivered.pop(key, None)
    return {"sent": sent, "failed": failed, "skipped": skipped, "configured": True}
