"""Disposable loop runtime cleanup.

Safe targets only: session logs, pre-emit stamps, hub test_* dirs,
product junit XML under memory-bank/**/evidence/, and (on new-epic start)
developer caches: npm/_npx, Playwright browsers, browser cache, Cursor snapshots.
Never touches cursor/events/boundary-state, qa yaml, or hashed evidence JSON.
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .store import LoopPaths

DEFAULT_MAX_AGE_DAYS = 7
DEFAULT_KEEP_RECENT_PER_STEP = 3
_THROTTLE_SECONDS = 3600
_THROTTLE_NAME = ".last-runtime-prune"
_DEV_CACHE_DISABLED = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class PruneReport:
    removed: tuple[str, ...]
    skipped_throttle: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "removed": list(self.removed),
            "removed_count": len(self.removed),
            "skipped_throttle": self.skipped_throttle,
        }


def max_age_days_from_env() -> int:
    raw = str(os.environ.get("LOOP_RUNTIME_MAX_AGE_DAYS") or DEFAULT_MAX_AGE_DAYS).strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_AGE_DAYS
    return max(1, value)


def keep_recent_from_env() -> int:
    raw = str(os.environ.get("LOOP_RUNTIME_KEEP_RECENT") or DEFAULT_KEEP_RECENT_PER_STEP).strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_KEEP_RECENT_PER_STEP
    return max(1, value)


def _is_older(path: Path, *, cutoff: float) -> bool:
    try:
        return path.stat().st_mtime < cutoff
    except OSError:
        return False


def _remove_path(path: Path, removed: list[str]) -> None:
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        removed.append(str(path))
    except OSError:
        return


def _prune_aged_files(directory: Path, *, cutoff: float, removed: list[str], suffixes: tuple[str, ...]) -> None:
    if not directory.is_dir():
        return
    for path in directory.iterdir():
        if not path.is_file():
            continue
        if suffixes and not any(path.name.endswith(suffix) for suffix in suffixes):
            continue
        if _is_older(path, cutoff=cutoff):
            _remove_path(path, removed)


def _prune_session_keep_recent(directory: Path, *, keep: int, removed: list[str]) -> None:
    if not directory.is_dir() or keep < 1:
        return
    import re
    from collections import defaultdict

    pat = re.compile(
        r"^session-[^-]+-(?P<phase>[^-]+)-(?P<step>.+)-attempt-(?P<n>\d+)\.log(?:\.gz)?$"
    )
    groups: dict[tuple[str, str], list[Path]] = defaultdict(list)
    for path in directory.iterdir():
        if not path.is_file():
            continue
        match = pat.match(path.name)
        if not match:
            continue
        groups[(match.group("phase"), match.group("step"))].append(path)
    for items in groups.values():
        items.sort(key=lambda item: item.stat().st_mtime if item.exists() else 0.0, reverse=True)
        for path in items[keep:]:
            _remove_path(path, removed)


def _prune_test_runtime_dirs(
    runtime_root: Path,
    removed: list[str],
    *,
    protected: Path | None = None,
) -> None:
    if not runtime_root.is_dir():
        return
    protected_resolved = protected.resolve() if protected is not None else None
    for path in runtime_root.iterdir():
        if protected_resolved is not None and path.resolve() == protected_resolved:
            continue
        if path.is_dir() and path.name.startswith("test_"):
            _remove_path(path, removed)


def _prune_product_junit_xml(project: Path, *, cutoff: float, removed: list[str]) -> None:
    memory_bank = project / "memory-bank"
    if not memory_bank.is_dir():
        return
    for path in memory_bank.rglob("evidence"):
        if not path.is_dir():
            continue
        for xml_path in path.glob("*.xml"):
            if xml_path.is_file() and _is_older(xml_path, cutoff=cutoff):
                _remove_path(xml_path, removed)
    for path in memory_bank.rglob("*-junit.xml"):
        if path.is_file() and _is_older(path, cutoff=cutoff):
            _remove_path(path, removed)


def _throttle_path(paths: LoopPaths) -> Path:
    return paths.runtime / _THROTTLE_NAME


def _should_throttle(paths: LoopPaths, *, force: bool, now: float) -> bool:
    if force:
        return False
    stamp = _throttle_path(paths)
    if not stamp.is_file():
        return False
    try:
        return (now - stamp.stat().st_mtime) < _THROTTLE_SECONDS
    except OSError:
        return False


def _touch_throttle(paths: LoopPaths, *, now: float) -> None:
    stamp = _throttle_path(paths)
    try:
        paths.runtime.mkdir(parents=True, exist_ok=True)
        stamp.write_text(f"{now}\n", encoding="utf-8")
    except OSError:
        return


def _env_flag_enabled(name: str, *, default: bool = True) -> bool:
    raw = str(os.environ.get(name, "")).strip().lower()
    if not raw:
        return default
    return raw not in _DEV_CACHE_DISABLED


def _dev_cache_targets(home: Path, *, include_cursor_snapshots: bool) -> tuple[Path, ...]:
    targets = [
        home / ".npm" / "_cacache",
        home / ".npm" / "_npx",
        home / ".npm" / "_logs",
        home / ".cache" / "ms-playwright",
        home / ".cache" / "yandex-browser",
        home / ".cache" / "pip",
    ]
    if include_cursor_snapshots:
        targets.append(home / ".config" / "Cursor" / "snapshots")
    return tuple(targets)


def prune_dev_caches(
    *,
    home: Path | None = None,
    include_cursor_snapshots: bool | None = None,
) -> PruneReport:
    """Wipe disposable developer caches at new-epic loop start.

    Opt-out: LOOP_DEV_CACHE_PRUNE=0
    Cursor snapshots opt-out: LOOP_CURSOR_SNAPSHOT_PRUNE=0
    """

    if not _env_flag_enabled("LOOP_DEV_CACHE_PRUNE", default=True):
        return PruneReport(removed=(), skipped_throttle=False)

    root = Path(home) if home is not None else Path.home()
    snapshots = (
        include_cursor_snapshots
        if include_cursor_snapshots is not None
        else _env_flag_enabled("LOOP_CURSOR_SNAPSHOT_PRUNE", default=True)
    )
    removed: list[str] = []
    for path in _dev_cache_targets(root, include_cursor_snapshots=snapshots):
        if path.exists():
            _remove_path(path, removed)
    return PruneReport(removed=tuple(removed), skipped_throttle=False)


def prune_runtime(
    paths: LoopPaths,
    *,
    max_age_days: int | None = None,
    keep_recent_per_step: int | None = None,
    force: bool = False,
    now: float | None = None,
) -> PruneReport:
    """Delete disposable runtime artifacts older than max_age_days.

    Also keeps only the newest keep_recent_per_step session logs per phase/step
    and always removes hub/product runtime/test_* leftovers.
    """

    current = time.time() if now is None else now
    if _should_throttle(paths, force=force, now=current):
        return PruneReport(removed=(), skipped_throttle=True)

    age_days = max_age_days if max_age_days is not None else max_age_days_from_env()
    keep = keep_recent_per_step if keep_recent_per_step is not None else keep_recent_from_env()
    cutoff = current - (max(1, age_days) * 86400)
    removed: list[str] = []

    _prune_aged_files(
        paths.sessions,
        cutoff=cutoff,
        removed=removed,
        suffixes=(".log", ".log.gz"),
    )
    _prune_session_keep_recent(paths.sessions, keep=max(1, keep), removed=removed)
    _prune_aged_files(
        paths.runtime / "pre-emit",
        cutoff=cutoff,
        removed=removed,
        suffixes=(".json",),
    )
    _prune_test_runtime_dirs(paths.hub / "runtime", removed, protected=paths.runtime.parent)
    _prune_test_runtime_dirs(paths.project / "runtime", removed)
    _prune_product_junit_xml(paths.project, cutoff=cutoff, removed=removed)

    _touch_throttle(paths, now=current)
    return PruneReport(removed=tuple(removed), skipped_throttle=False)


__all__ = [
    "DEFAULT_KEEP_RECENT_PER_STEP",
    "DEFAULT_MAX_AGE_DAYS",
    "PruneReport",
    "keep_recent_from_env",
    "max_age_days_from_env",
    "prune_dev_caches",
    "prune_runtime",
]
