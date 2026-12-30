import json
from pathlib import Path

import pytest

from src.main import save_json


def test_save_json_creates_parent_and_writes_valid_json(tmp_path):
    target = tmp_path / "nested" / "events.json"
    payload = {"events": [{"id": "concert-1"}], "updated_at": "2027-01-01T00:00:00Z"}

    save_json(target, payload)

    assert json.loads(target.read_text(encoding="utf-8")) == payload
    assert not list(target.parent.glob(".events.json.*.tmp"))


def test_save_json_keeps_previous_file_if_atomic_replace_fails(tmp_path, monkeypatch):
    target = tmp_path / "events.json"
    target.write_text('{"events": ["previous"]}', encoding="utf-8")
    original_replace = Path.replace

    def fail_target_replace(self, destination):
        if self.parent == target.parent and self.name.startswith(".events.json.") and self.suffix == ".tmp" and Path(destination) == target:
            raise OSError("simulated replace failure")
        return original_replace(self, destination)

    monkeypatch.setattr(Path, "replace", fail_target_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        save_json(target, {"events": ["new"]})

    assert json.loads(target.read_text(encoding="utf-8")) == {"events": ["previous"]}


def test_save_json_removes_temporary_file_if_serialization_fails(tmp_path):
    target = tmp_path / "events.json"
    target.write_text('{"events": ["previous"]}', encoding="utf-8")

    with pytest.raises(TypeError):
        save_json(target, {"not_serializable": object()})

    assert json.loads(target.read_text(encoding="utf-8")) == {"events": ["previous"]}
    assert not list(tmp_path.glob(".events.json.*.tmp"))
