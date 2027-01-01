"""Crash-recoverable publication of related files using a durable roll-forward journal."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Mapping


_LOCK_REGISTRY_GUARD = threading.Lock()
_LOCK_REGISTRY: dict[str, threading.RLock] = {}


@contextmanager
def publication_lock(lock_path: str | Path):
    """Cross-process lock shared by runtime writers and snapshot exporters.

    Uses flock on POSIX and a one-byte msvcrt region lock on Windows. The
    in-process RLock also serializes threads, since OS file-lock semantics vary
    between platforms for multiple handles owned by one process.
    """
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _LOCK_REGISTRY_GUARD:
        local_lock = _LOCK_REGISTRY.setdefault(key, threading.RLock())

    with local_lock:
        with path.open("a+b") as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(bytes([0]))
                    handle.flush()
                while True:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.",
            suffix=".tmp", delete=False,
        ) as handle:
            temp_name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def _sync_directory(path: Path) -> None:
    """Best-effort directory metadata sync; unsupported on some Windows filesystems."""
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        pass


def recover_file_batch(journal_path: str | Path) -> bool:
    """Finish an interrupted batch before application data is loaded.

    A missing staged file means its atomic replace already completed. Recovery
    is deliberately roll-forward: it never restores an older snapshot over
    files that may already contain the new generation.
    """
    journal = Path(journal_path)
    if not journal.exists():
        return False

    try:
        payload = json.loads(journal.read_text(encoding="utf-8"))
        entries = payload["entries"]
        if not isinstance(entries, list) or not entries:
            raise ValueError("journal entries must be a non-empty list")
        normalized = []
        for entry in entries:
            target = Path(entry["target"])
            staged = Path(entry["staged"])
            if not target.is_absolute() or not staged.is_absolute():
                raise ValueError("journal paths must be absolute")
            if staged.parent != target.parent:
                raise ValueError("staged file must share target directory")
            normalized.append((target, staged))
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot safely recover publication journal {journal}: {exc}") from exc

    for target, staged in normalized:
        if staged.exists():
            os.replace(staged, target)
            _sync_directory(target.parent)
        elif not target.exists():
            raise RuntimeError(
                f"Publication recovery is incomplete: neither staged file nor target exists for {target}"
            )

    journal.unlink()
    _sync_directory(journal.parent)
    return True


def _commit_file_batch_unlocked(files: Mapping[str | Path, bytes], journal_path: str | Path) -> None:
    """Stage every payload, persist a journal, then atomically replace each target.

    The batch is crash-recoverable rather than simultaneously visible: readers
    may briefly observe mixed generations during the short commit window.
    The next process must call recover_file_batch before reading any target.
    """
    journal = Path(journal_path)
    if journal.exists():
        recover_file_batch(journal)

    staged_paths: list[Path] = []
    entries = []
    try:
        for raw_target, content in files.items():
            target = Path(raw_target)
            if not isinstance(content, bytes):
                raise TypeError(f"Batch content for {target} must be bytes")
            target.parent.mkdir(parents=True, exist_ok=True)
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", dir=target.parent, prefix=f".{target.name}.",
                    suffix=".stage", delete=False,
                ) as handle:
                    temp_name = handle.name
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                staged = Path(temp_name)
                staged_paths.append(staged)
                entries.append({"target": str(target.resolve()), "staged": str(staged.resolve())})
            except Exception:
                if temp_name and os.path.exists(temp_name):
                    os.unlink(temp_name)
                raise

        if not entries:
            return

        journal_payload = json.dumps(
            {"version": 1, "entries": entries}, ensure_ascii=False, indent=2
        ).encode("utf-8")
        _write_atomic(journal, journal_payload)
        _sync_directory(journal.parent)
        recover_file_batch(journal)
    except Exception:
        # Before the journal exists, staged files are disposable. Once it exists,
        # preserve all remaining stages so the next run can safely roll forward.
        if not journal.exists():
            for staged in staged_paths:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
        raise


def commit_file_batch(files: Mapping[str | Path, bytes], journal_path: str | Path) -> None:
    """Commit a batch while excluding concurrent snapshot exporters."""
    journal = Path(journal_path)
    lock_path = journal.parent / ".publication.lock"
    with publication_lock(lock_path):
        _commit_file_batch_unlocked(files, journal)
