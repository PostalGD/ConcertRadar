"""GitHub private-repository runtime store.

The store repository must be private. This module transfers the validated
runtime snapshot as one ZIP object via GitHub Contents API. It never stores
credentials inside the archive or source repository.
"""
from __future__ import annotations

import base64
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

import requests

# Support both `python scripts/runtime_store.py ...` and `python -m scripts.runtime_store`.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

API_ROOT = "https://api.github.com"
MAX_SNAPSHOT_BYTES = 50 * 1024 * 1024


class RuntimeStoreError(RuntimeError):
    pass


def _configuration() -> tuple[str, str, str]:
    repository = (os.getenv("RADAR_RUNTIME_REPOSITORY") or "").strip()
    token = (os.getenv("RADAR_RUNTIME_TOKEN") or "").strip()
    path = (os.getenv("RADAR_RUNTIME_PATH") or "runtime/latest.zip").strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise RuntimeStoreError("RADAR_RUNTIME_REPOSITORY debe tener formato owner/repo.")
    if not token:
        raise RuntimeStoreError("Falta RADAR_RUNTIME_TOKEN.")
    if not path or ".." in Path(path).parts or path.startswith("."):
        raise RuntimeStoreError("RADAR_RUNTIME_PATH no es seguro.")
    return repository, token, path


def _headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _url(repository: str, path: str) -> str:
    encoded = "/".join(quote(part, safe="") for part in path.split("/"))
    return f"{API_ROOT}/repos/{repository}/contents/{encoded}"


def _request(method: str, url: str, token: str, **kwargs):
    try:
        response = requests.request(
            method, url, headers=_headers(token), timeout=(5, 30), **kwargs
        )
    except requests.RequestException as exc:
        raise RuntimeStoreError(f"Fallo de red al acceder al almacén privado: {type(exc).__name__}") from exc
    if response.status_code == 404:
        return None
    if response.status_code in (401, 403):
        raise RuntimeStoreError(
            f"GitHub rechazó el acceso al almacén ({response.status_code}); comprueba token y permisos."
        )
    if response.status_code == 409:
        raise RuntimeStoreError("Conflicto concurrente en el almacén; no se sobrescribió el snapshot.")
    if not response.ok:
        raise RuntimeStoreError(f"GitHub API devolvió HTTP {response.status_code}.")
    return response.json()


def download_snapshot(destination: Path) -> bool:
    repository, token, path = _configuration()
    result = _request("GET", _url(repository, path), token)
    if result is None:
        return False
    if result.get("type") != "file" or not result.get("content"):
        raise RuntimeStoreError("El objeto remoto no es un archivo de snapshot válido.")
    if result.get("size", 0) > MAX_SNAPSHOT_BYTES:
        raise RuntimeStoreError("El snapshot remoto supera el límite de 50 MB.")
    try:
        content = base64.b64decode(result["content"], validate=False)
    except (ValueError, TypeError) as exc:
        raise RuntimeStoreError("El contenido remoto no es Base64 válido.") from exc
    if len(content) > MAX_SNAPSHOT_BYTES:
        raise RuntimeStoreError("El snapshot remoto supera el límite de 50 MB.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".download")
    try:
        temporary.write_bytes(content)
        # Import lazily to keep this transport independently testable.
        from scripts.runtime_snapshot import inspect_snapshot
        inspect_snapshot(temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def upload_snapshot(source: Path, message: str = "Update Radar runtime snapshot") -> str:
    repository, token, path = _configuration()
    source = source.expanduser().resolve()
    if not source.is_file() or source.stat().st_size > MAX_SNAPSHOT_BYTES:
        raise RuntimeStoreError("El snapshot local no existe o supera el límite de 50 MB.")
    from scripts.runtime_snapshot import inspect_snapshot
    inspect_snapshot(source)
    encoded = base64.b64encode(source.read_bytes()).decode("ascii")
    url = _url(repository, path)
    existing = _request("GET", url, token)
    payload = {
        "message": message,
        "content": encoded,
        "committer": {"name": "Radar de Conciertos", "email": "radar-bot@users.noreply.github.com"},
    }
    if existing is not None:
        payload["sha"] = existing["sha"]
    result = _request("PUT", url, token, json=payload)
    if not result or not result.get("commit", {}).get("sha"):
        raise RuntimeStoreError("GitHub no confirmó el commit del snapshot.")
    return result["commit"]["sha"]



def acquire_lock(owner: str, run_id: str) -> str:
    """Atomically create a lock file in the private store repository.

    GitHub Contents API returns 409 when the path already exists, so only one
    workflow can acquire it. A stale lock is intentionally never auto-deleted.
    """
    repository, token, _ = _configuration()
    lock_path = "runtime/.radar.lock"
    payload = {
        "message": f"Acquire Radar runtime lock for {run_id}",
        "content": base64.b64encode(
            (f"owner={owner}\\nrun_id={run_id}\\n").encode("utf-8")
        ).decode("ascii"),
        "committer": {"name": "Radar de Conciertos", "email": "radar-bot@users.noreply.github.com"},
    }
    try:
        result = _request("PUT", _url(repository, lock_path), token, json=payload)
    except RuntimeStoreError as exc:
        if "409" in str(exc) or "422" in str(exc) or "Conflicto concurrente" in str(exc):
            raise RuntimeStoreError("Ya existe un lock de Radar o GitHub detectó un conflicto; otra ejecución puede estar activa. No se ha iniciado el crawler.") from exc
        raise
    if not result or not result.get("content", {}).get("sha"):
        raise RuntimeStoreError("GitHub no confirmó la adquisición del lock.")
    return result["content"]["sha"]


def release_lock(lock_sha: str, run_id: str) -> None:
    """Release only the exact lock blob acquired by this run."""
    repository, token, _ = _configuration()
    lock_path = "runtime/.radar.lock"
    result = _request(
        "DELETE", _url(repository, lock_path), token,
        json={
            "message": f"Release Radar runtime lock for {run_id}",
            "sha": lock_sha,
            "committer": {"name": "Radar de Conciertos", "email": "radar-bot@users.noreply.github.com"},
        },
    )
    if result is None:
        raise RuntimeStoreError("El lock desapareció antes de poder liberarlo; requiere revisión manual.")


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Transferencia del snapshot runtime a un repositorio privado.")
    sub = parser.add_subparsers(dest="command", required=True)
    get = sub.add_parser("download")
    get.add_argument("destination", type=Path)
    put = sub.add_parser("upload")
    put.add_argument("source", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "download":
            found = download_snapshot(args.destination)
            print("snapshot descargado y validado" if found else "no existe snapshot remoto todavía")
        else:
            print(f"snapshot guardado en commit {upload_snapshot(args.source)}")
        return 0
    except (OSError, RuntimeStoreError, ValueError) as exc:
        parser.exit(2, f"Error: {exc}\\n")


if __name__ == "__main__":
    raise SystemExit(main())
