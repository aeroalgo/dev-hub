from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable

from .recovery import NO_PROGRESS_MAX_REPEATS

MAX_NO_PROGRESS_REPEATS = NO_PROGRESS_MAX_REPEATS
_IGNORED_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".loop"})


def input_hash(value: object) -> str:
    raw = str(value or "").encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def operation_fingerprint(operation: object, input_value: object, error: object) -> str:
    payload = {
        "operation": str(operation or "").strip(),
        "input_hash": input_value if str(input_value or "").startswith("sha256:") else input_hash(input_value),
        "error": str(error or "").strip(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def failure_category(code: object) -> str:
    value = str(code or "").strip().lower()
    if value.startswith(("schema", "verdict", "prompt_incomplete")):
        return "schema"
    if value.startswith(("runtime", "session_", "provider_", "timeout")):
        return "runtime"
    if value.startswith(("board", "projection")):
        return "board"
    if value.startswith(("finish_not_committed", "decompose_tree", "gate_")):
        return "workflow"
    return "product"


def _iter_files(project: Path, *, ignore_paths: Iterable[Path] = ()) -> Iterable[Path]:
    root = project.resolve()
    ignored = tuple(path.resolve() for path in ignore_paths)
    for root, dirs, files in os.walk(project):
        dirs[:] = sorted(name for name in dirs if name not in _IGNORED_DIRS and not name.startswith(".loop-runtime"))
        for name in sorted(files):
            path = Path(root) / name
            if path.is_file():
                resolved = path.resolve()
                if any(resolved == ignored_path or ignored_path in resolved.parents for ignored_path in ignored):
                    continue
                if path.relative_to(project).as_posix() == "memory-bank/activeContext.md":
                    continue
                yield path


def project_fingerprint(project: Path, *, ignore_paths: Iterable[Path] = ()) -> str:
    digest = hashlib.sha256()
    root = project.resolve()
    for path in _iter_files(root, ignore_paths=ignore_paths):
        try:
            relative = path.resolve().relative_to(root).as_posix()
            stat = path.stat()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            if stat.st_size <= 2_000_000:
                digest.update(path.read_bytes())
            else:
                digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode("ascii"))
            digest.update(b"\0")
        except (OSError, UnicodeError, ValueError):
            continue
    return "sha256:" + digest.hexdigest()


def no_progress_count(events: Iterable[dict[str, Any]], fingerprint: str, filesystem_before: str) -> int:
    count = 0
    for event in events:
        if event.get("event") != "retry":
            continue
        details = event.get("details")
        if not isinstance(details, dict):
            continue
        if details.get("failure_fingerprint") != fingerprint:
            continue
        if details.get("filesystem_after") != filesystem_before:
            continue
        count = max(count, int(details.get("no_progress_count") or 0))
    return count


__all__ = [
    "MAX_NO_PROGRESS_REPEATS",
    "failure_category",
    "input_hash",
    "no_progress_count",
    "operation_fingerprint",
    "project_fingerprint",
]
