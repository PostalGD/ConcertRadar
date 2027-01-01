"""Publish completed crawler checkpoints to the private runtime repository."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

_LAST_SIGNATURE: tuple[tuple[str, str], ...] | None = None
_LAST_PUBLISHED_AT: float | None = None


def _enabled() -> bool:
    return os.getenv("RADAR_RUNTIME_CHECKPOINTS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def _interval_seconds() -> int:
    try:
        requested = int(os.getenv("RADAR_REMOTE_CHECKPOINT_INTERVAL_SECONDS", "300"))
    except (TypeError, ValueError):
        requested = 300
    return max(60, min(requested, 1800))


def _signature(manifest: dict) -> tuple[tuple[str, str], ...]:
    files = manifest.get("files") or {}
    return tuple((name, str((files.get(name) or {}).get("sha256") or ""))
                 for name in ("bands.json", "state.json", "events.json"))


def publish_completed_checkpoint(reason: str, force: bool = False) -> bool:
    """Upload only after the caller has committed a complete runtime batch.

    The crawler calls this immediately after a per-band/global checkpoint,
    never while a source is still collecting events. A forced final publish
    skips the interval gate but still avoids an unchanged snapshot upload.
    """
    global _LAST_SIGNATURE, _LAST_PUBLISHED_AT
    if not _enabled():
        return False
    now = time.monotonic()
    interval = _interval_seconds()
    if not force and _LAST_PUBLISHED_AT is not None and now - _LAST_PUBLISHED_AT < interval:
        return False

    from scripts import runtime_snapshot, runtime_store

    with tempfile.TemporaryDirectory(prefix="radar-checkpoint-") as temp:
        archive = Path(temp) / "runtime-checkpoint.zip"
        manifest = runtime_snapshot.export_snapshot(archive)
        signature = _signature(manifest)
        if signature == _LAST_SIGNATURE:
            print(f"[Checkpoint remoto] Sin cambios ({reason}).", flush=True)
            return False

        last_error = None
        for attempt, delay in enumerate((0, 2, 5), start=1):
            if delay:
                time.sleep(delay)
            try:
                commit = runtime_store.upload_snapshot(archive, f"Radar checkpoint: {reason}")
                _LAST_SIGNATURE = signature
                _LAST_PUBLISHED_AT = time.monotonic()
                print(f"[Checkpoint remoto] {reason} publicado. Commit privado: {commit}", flush=True)
                return True
            except runtime_store.RuntimeStoreError as exc:
                last_error = exc
                print(f"[Checkpoint remoto] intento {attempt}/3 fallido: {exc}", file=sys.stderr, flush=True)
        raise RuntimeError(f"No se pudo persistir el checkpoint remoto ({reason}) tras 3 intentos: {last_error}")
