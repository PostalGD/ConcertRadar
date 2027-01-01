"""Portable, integrity-checked backup and restore for Radar runtime data.

The archive contains only mutable runtime JSON (bands, state, events). It never
reads .env or credentials. Restore is dry-run by default and refuses overwrite
unless --replace is explicitly supplied.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.persistence import publication_lock, recover_file_batch

RUNTIME = ROOT / "data" / "runtime"
PUBLICATION_JOURNAL = RUNTIME / ".publication-journal.json"
PUBLICATION_LOCK = RUNTIME / ".publication.lock"
FILES = ("bands.json", "state.json", "events.json")
MANIFEST = "manifest.json"
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_MEMBER_BYTES = 25 * 1024 * 1024


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_runtime() -> dict[str, bytes]:
    result = {}
    for name in FILES:
        path = RUNTIME / name
        if not path.is_file():
            raise FileNotFoundError(f"Falta el archivo runtime obligatorio: {path}")
        data = path.read_bytes()
        parsed = json.loads(data.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError(f"{name} debe contener un objeto JSON.")
        result[name] = data
    events = json.loads(result["events.json"].decode("utf-8"))
    if not isinstance(events.get("events"), list):
        raise ValueError("events.json no contiene una lista 'events'.")
    bands = json.loads(result["bands.json"].decode("utf-8"))
    if not isinstance(bands.get("bands"), list):
        raise ValueError("bands.json no contiene una lista 'bands'.")
    return result


def export_snapshot(destination: Path) -> dict:
    # Never package a mixed generation while the crawler writes runtime JSON.
    # Finish an interrupted roll-forward journal, then read all source files
    # under the same cross-process lock used by runtime writers.
    with publication_lock(PUBLICATION_LOCK):
        recover_file_batch(PUBLICATION_JOURNAL)
        payloads = _read_runtime()
    manifest = {
        "format": "radar-runtime-snapshot",
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": {
            name: {"sha256": _sha256(data), "size": len(data)}
            for name, data in payloads.items()
        },
    }
    destination = destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST, json.dumps(manifest, indent=2).encode("utf-8"))
            for name, data in payloads.items():
                archive.writestr(f"runtime/{name}", data)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return manifest


def inspect_snapshot(source: Path) -> tuple[dict, dict[str, bytes]]:
    source = source.expanduser().resolve()
    if source.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("El archivo de copia supera el límite de 50 MB.")
    with zipfile.ZipFile(source, "r") as archive:
        names = archive.namelist()
        if len(names) != len(FILES) + 1 or set(names) != {
            MANIFEST, *(f"runtime/{name}" for name in FILES)
        }:
            raise ValueError("La copia contiene rutas o archivos inesperados.")
        for info in archive.infolist():
            member_path = PurePosixPath(info.filename)
            if member_path.is_absolute() or ".." in member_path.parts or info.file_size > MAX_MEMBER_BYTES:
                raise ValueError("La copia contiene una ruta o tamaño no permitido.")
        manifest = json.loads(archive.read(MANIFEST).decode("utf-8"))
        if manifest.get("format") != "radar-runtime-snapshot" or manifest.get("schema_version") != 1:
            raise ValueError("Formato o versión de copia no compatible.")
        expected = manifest.get("files")
        if not isinstance(expected, dict) or set(expected) != set(FILES):
            raise ValueError("Manifiesto incompleto.")
        payloads = {}
        for name in FILES:
            data = archive.read(f"runtime/{name}")
            record = expected[name]
            if record.get("size") != len(data) or record.get("sha256") != _sha256(data):
                raise ValueError(f"Integridad incorrecta para {name}.")
            parsed = json.loads(data.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError(f"{name} debe contener un objeto JSON.")
            payloads[name] = data
    events = json.loads(payloads["events.json"].decode("utf-8"))
    bands = json.loads(payloads["bands.json"].decode("utf-8"))
    if not isinstance(events.get("events"), list) or not isinstance(bands.get("bands"), list):
        raise ValueError("Estructura de eventos o bandas inválida.")
    return manifest, payloads


def restore_snapshot(source: Path, replace: bool = False, apply: bool = False) -> dict:
    manifest, payloads = inspect_snapshot(source)
    targets = {name: RUNTIME / name for name in FILES}
    existing = [str(path) for path in targets.values() if path.exists()]
    if existing and not replace:
        raise FileExistsError(
            "Ya existen datos runtime. Usa --replace solo después de crear una copia de seguridad."
        )
    result = {
        "valid": True,
        "applied": bool(apply),
        "created_at": manifest.get("created_at"),
        "events": len(json.loads(payloads["events.json"].decode("utf-8"))["events"]),
        "bands": len(json.loads(payloads["bands.json"].decode("utf-8"))["bands"]),
        "targets": [str(path) for path in targets.values()],
    }
    if apply:
        from src.persistence import commit_file_batch
        journal = RUNTIME / ".publication-journal.json"
        commit_file_batch({targets[name]: payloads[name] for name in FILES}, journal)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backup/restore seguro de datos runtime de Radar.")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="Crear copia íntegra de datos runtime.")
    export.add_argument("destination", type=Path)
    inspect = commands.add_parser("inspect", help="Validar una copia sin modificar datos.")
    inspect.add_argument("source", type=Path)
    restore = commands.add_parser("restore", help="Restaurar; por defecto solo simula.")
    restore.add_argument("source", type=Path)
    restore.add_argument("--apply", action="store_true", help="Aplicar realmente la restauración.")
    restore.add_argument("--replace", action="store_true", help="Permitir sustituir datos runtime existentes.")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            result = export_snapshot(args.destination)
            print(json.dumps({"created": str(args.destination), "files": list(result["files"])}, indent=2))
        elif args.command == "inspect":
            manifest, payloads = inspect_snapshot(args.source)
            print(json.dumps({
                "valid": True, "created_at": manifest.get("created_at"),
                "events": len(json.loads(payloads["events.json"])["events"]),
                "bands": len(json.loads(payloads["bands.json"])["bands"]),
            }, indent=2))
        else:
            result = restore_snapshot(args.source, replace=args.replace, apply=args.apply)
            print(json.dumps(result, indent=2))
            if not args.apply:
                print("Simulación completada; no se ha escrito ningún archivo.")
        return 0
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
