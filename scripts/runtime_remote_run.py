"""Run one remote Radar cycle with private-store locking and durable checkpoints."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Direct execution sets sys.path[0] to scripts/, not the repository root.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import runtime_snapshot, runtime_store


def _snapshot_signature(manifest: dict) -> tuple[tuple[str, str], ...]:
    files = manifest.get("files") or {}
    return tuple(
        (name, str((files.get(name) or {}).get("sha256") or ""))
        for name in ("bands.json", "state.json", "events.json")
    )


def _checkpoint_interval_seconds() -> int:
    try:
        requested = int(os.getenv("RADAR_REMOTE_CHECKPOINT_SECONDS", "180"))
    except (TypeError, ValueError):
        requested = 180
    return max(60, min(requested, 900))


def main() -> int:
    owner = os.getenv("GITHUB_REPOSITORY", "manual")
    run_id = os.getenv("GITHUB_RUN_ID", "local")
    lock_sha = None
    with tempfile.TemporaryDirectory(prefix="radar-runtime-") as temp:
        temp_dir = Path(temp)
        remote_zip = temp_dir / "runtime.zip"
        local_zip = temp_dir / "runtime-updated.zip"
        last_uploaded_signature: tuple[tuple[str, str], ...] | None = None
        last_uploaded_commit: str | None = None

        def persist_checkpoint(reason: str) -> bool:
            nonlocal last_uploaded_signature, last_uploaded_commit
            manifest_now = runtime_snapshot.export_snapshot(local_zip)
            signature = _snapshot_signature(manifest_now)
            if signature == last_uploaded_signature:
                print(f"[Checkpoint remoto] Sin cambios que publicar ({reason}).", flush=True)
                return True
            try:
                commit = runtime_store.upload_snapshot(
                    local_zip,
                    f"Persist Radar checkpoint ({reason}) · run {run_id}",
                )
            except runtime_store.RuntimeStoreError as exc:
                print(
                    f"AVISO: no se pudo publicar el checkpoint remoto ({reason}): {exc}. "
                    "Se volverá a intentar en el siguiente checkpoint.",
                    file=sys.stderr,
                    flush=True,
                )
                return False
            last_uploaded_signature = signature
            last_uploaded_commit = commit
            print(
                f"[Checkpoint remoto] Snapshot publicado ({reason}). Commit privado: {commit}",
                flush=True,
            )
            return True

        try:
            lock_sha = runtime_store.acquire_lock(owner, run_id)
            if not runtime_store.download_snapshot(remote_zip):
                raise runtime_store.RuntimeStoreError(
                    "No existe snapshot remoto. Primero hay que subir el backup inicial."
                )
            manifest, payloads = runtime_snapshot.inspect_snapshot(remote_zip)
            event_count = len(json.loads(payloads["events.json"])["events"])
            band_count = len(json.loads(payloads["bands.json"])["bands"])
            print(
                f"Snapshot remoto validado: {event_count} eventos, {band_count} bandas.",
                flush=True,
            )
            last_uploaded_signature = _snapshot_signature(manifest)
            runtime_snapshot.restore_snapshot(remote_zip, replace=True, apply=True)

            command = [sys.executable, "-m", "src.main"]
            child = subprocess.Popen(command, cwd=ROOT)
            interval = _checkpoint_interval_seconds()
            print(
                f"Crawler iniciado. Publicación de checkpoints remotos cada {interval} segundos "
                "cuando haya cambios persistidos.",
                flush=True,
            )

            return_code = None
            while return_code is None:
                try:
                    return_code = child.wait(timeout=interval)
                except subprocess.TimeoutExpired:
                    # export_snapshot waits for the shared publication lock and
                    # rolls forward any pending journal before reading runtime.
                    persist_checkpoint("intermedio")

            if return_code != 0:
                print(
                    f"Radar terminó con código {return_code}; intentando publicar "
                    "los últimos checkpoints completos antes de cerrar.",
                    file=sys.stderr,
                    flush=True,
                )
                persist_checkpoint("cierre tras fallo")
                return return_code

            persist_checkpoint("final")
            print(
                "Ejecución del crawler completada. "
                f"Último commit privado: {last_uploaded_commit or 'sin cambios respecto al snapshot inicial'}.",
                flush=True,
            )
            return 0
        except (OSError, ValueError, runtime_store.RuntimeStoreError) as exc:
            print(f"Radar remoto abortado de forma segura: {exc}", file=sys.stderr, flush=True)
            return 2
        finally:
            if lock_sha:
                try:
                    runtime_store.release_lock(lock_sha, run_id)
                    print("Lock remoto liberado.", flush=True)
                except runtime_store.RuntimeStoreError as exc:
                    print(
                        f"ALERTA: no se pudo liberar el lock remoto: {exc}. "
                        "No borres el lock sin verificar que no hay una ejecución activa.",
                        file=sys.stderr,
                        flush=True,
                    )


if __name__ == "__main__":
    raise SystemExit(main())
