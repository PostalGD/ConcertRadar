"""Run one remote Radar cycle with private-store locking and snapshots."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Direct execution sets sys.path[0] to scripts/, not the repository root.
# Add the project root before importing sibling modules from the scripts package.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import runtime_snapshot, runtime_store


def main() -> int:
    owner = os.getenv("GITHUB_REPOSITORY", "manual")
    run_id = os.getenv("GITHUB_RUN_ID", "local")
    lock_sha = None
    with tempfile.TemporaryDirectory(prefix="radar-runtime-") as temp:
        temp_dir = Path(temp)
        remote_zip = temp_dir / "runtime.zip"
        local_zip = temp_dir / "runtime-updated.zip"
        try:
            lock_sha = runtime_store.acquire_lock(owner, run_id)
            if not runtime_store.download_snapshot(remote_zip):
                raise runtime_store.RuntimeStoreError(
                    "No existe snapshot remoto. Primero hay que subir el backup inicial de 325 eventos."
                )
            manifest, payloads = runtime_snapshot.inspect_snapshot(remote_zip)
            print(
                "Snapshot remoto validado: "
                f"{len(__import__('json').loads(payloads['events.json'])['events'])} eventos, "
                f"{len(__import__('json').loads(payloads['bands.json'])['bands'])} bandas.",
                flush=True,
            )
            runtime_snapshot.restore_snapshot(remote_zip, replace=True, apply=True)

            command = [sys.executable, "-m", "src.main"]
            completed = subprocess.run(command, cwd=ROOT, check=False)
            if completed.returncode != 0:
                print(f"Radar terminó con código {completed.returncode}; se conserva el snapshot remoto anterior.")
                return completed.returncode

            runtime_snapshot.export_snapshot(local_zip)
            commit = runtime_store.upload_snapshot(local_zip, "Persist successful Radar crawler run")
            print(f"Snapshot runtime actualizado. Commit privado: {commit}", flush=True)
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
