"""Build the public PWA data files from a validated private runtime snapshot."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.runtime_snapshot import inspect_snapshot
from src.quota_manager import QuotaManager
from src.utils import render_ics_calendar


def build_pwa_data(snapshot_path: Path, output_dir: Path | None = None) -> dict:
    _, payloads = inspect_snapshot(snapshot_path)
    bands = json.loads(payloads["bands.json"].decode("utf-8"))
    state = json.loads(payloads["state.json"].decode("utf-8"))
    events = json.loads(payloads["events.json"].decode("utf-8"))
    if not isinstance(bands.get("bands"), list) or not isinstance(events.get("events"), list):
        raise ValueError("El snapshot no contiene bandas y eventos válidos.")

    # Export only the fields required by the public UI. Never publish raw state.json.
    status = {
        "last_run_at": state.get("last_run_at"),
        "quotas": QuotaManager(state).get_summary(),
        "tour_history": state.get("tour_history", {}),
        "source_health": state.get("source_health", {}),
        "ai_diagnostics": state.get("ai_diagnostics", {}),
    }
    destination = output_dir or ROOT / "web" / "data"
    destination.mkdir(parents=True, exist_ok=True)
    outputs = {
        "bands.json": bands,
        "events.json": events,
        "status.json": status,
    }
    for name, value in outputs.items():
        target = destination / name
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
    calendar = render_ics_calendar(events.get("events") or [])
    target = destination / "concerts.ics"
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(calendar, encoding="utf-8", newline="")
    temporary.replace(target)
    return {"bands": len(bands["bands"]), "events": len(events["events"]), "output_dir": str(destination)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Generar datos públicos PWA desde snapshot privado validado.")
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()
    print(json.dumps(build_pwa_data(args.snapshot, args.output_dir), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
