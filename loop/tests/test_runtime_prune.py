from __future__ import annotations

import os
import time
from pathlib import Path

from loop.kernel.runtime_prune import prune_dev_caches, prune_runtime
from loop.kernel.store import LoopPaths


def _paths(tmp_path: Path) -> LoopPaths:
    project = tmp_path / "product"
    hub = tmp_path / "hub"
    (project / "memory-bank").mkdir(parents=True)
    hub.mkdir(parents=True)
    return LoopPaths(project=project, hub=hub)


def test_prune_runtime_removes_aged_logs_and_keeps_recent(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    sessions = paths.sessions
    sessions.mkdir(parents=True)
    old = sessions / "session-aaaa-implement-s01-attempt-1.log"
    new = sessions / "session-bbbb-implement-s01-attempt-2.log"
    old.write_text("old\n", encoding="utf-8")
    new.write_text("new\n", encoding="utf-8")
    aged = time.time() - (8 * 86400)
    recent = time.time() - 60
    Path(old).touch()
    Path(new).touch()
    import os

    os.utime(old, (aged, aged))
    os.utime(new, (recent, recent))

    pre_emit = paths.runtime / "pre-emit"
    pre_emit.mkdir(parents=True)
    stamp = pre_emit / "old-stamp.json"
    stamp.write_text("{}\n", encoding="utf-8")
    os.utime(stamp, (aged, aged))

    evidence = (
        paths.project
        / "memory-bank/app/qa/E1/evidence"
    )
    evidence.mkdir(parents=True)
    xml = evidence / "backend-qa-old.xml"
    json_evidence = evidence / "wire-runtime.json"
    xml.write_text("<testsuites/>", encoding="utf-8")
    json_evidence.write_text('{"ok":true}\n', encoding="utf-8")
    os.utime(xml, (aged, aged))
    os.utime(json_evidence, (aged, aged))

    test_dir = paths.hub / "runtime" / "test_leftover_abc"
    test_dir.mkdir(parents=True)
    (test_dir / "epic").mkdir()

    report = prune_runtime(paths, max_age_days=7, keep_recent_per_step=3, force=True)

    assert not old.exists()
    assert new.exists()
    assert not stamp.exists()
    assert not xml.exists()
    assert json_evidence.exists()
    assert not test_dir.exists()
    assert old.as_posix() in report.removed
    assert stamp.as_posix() in report.removed


def test_prune_runtime_does_not_remove_active_test_project_runtime(tmp_path: Path) -> None:
    project = tmp_path / "test_current_project"
    hub = tmp_path / "hub"
    (project / "memory-bank").mkdir(parents=True)
    hub.mkdir(parents=True)
    paths = LoopPaths(project=project, hub=hub)
    paths.runtime.mkdir(parents=True)
    paths.cursor.write_text("{}\n", encoding="utf-8")

    prune_runtime(paths, force=True)

    assert paths.cursor.is_file()


def test_prune_runtime_throttles_within_hour(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.sessions.mkdir(parents=True)
    first = prune_runtime(paths, force=True)
    assert first.skipped_throttle is False
    second = prune_runtime(paths, force=False)
    assert second.skipped_throttle is True
    assert second.removed == ()


def test_prune_dev_caches_removes_npm_playwright_and_cursor_snapshots(tmp_path: Path) -> None:
    home = tmp_path / "home"
    npm_npx = home / ".npm" / "_npx"
    playwright = home / ".cache" / "ms-playwright"
    yandex = home / ".cache" / "yandex-browser"
    snapshots = home / ".config" / "Cursor" / "snapshots"
    keep = home / ".config" / "Cursor" / "User"
    for path in (npm_npx, playwright, yandex, snapshots, keep):
        path.mkdir(parents=True)
        (path / "marker").write_text("x\n", encoding="utf-8")

    report = prune_dev_caches(home=home, include_cursor_snapshots=True)

    assert not npm_npx.exists()
    assert not playwright.exists()
    assert not yandex.exists()
    assert not snapshots.exists()
    assert keep.exists()
    assert npm_npx.as_posix() in report.removed
    assert snapshots.as_posix() in report.removed


def test_prune_dev_caches_respects_opt_out(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    target = home / ".cache" / "ms-playwright"
    target.mkdir(parents=True)
    (target / "browser").write_text("x\n", encoding="utf-8")
    monkeypatch.setenv("LOOP_DEV_CACHE_PRUNE", "0")

    report = prune_dev_caches(home=home)

    assert target.exists()
    assert report.removed == ()
    monkeypatch.delenv("LOOP_DEV_CACHE_PRUNE", raising=False)
