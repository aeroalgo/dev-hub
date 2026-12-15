from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any
import pytest
import yaml

from loop.board_projection.mapping import (
    BoardEpicMap,
    EpicMapEntry,
    load_board_epic_map,
    save_board_epic_map,
)
from loop.board_projection.protocol import BoardProjectionAdapter, EpicRef
from loop.kernel.cli import main
from loop.kernel.engine import LoopEngine
from loop.kernel.model import Cursor, CursorStatus, Transition
from loop.kernel.session import SessionOutcome, SessionRun
from loop.kernel.store import CursorStore, LoopPaths, TransactionPlan
from loop.kernel.verdict import GateVerdict, SCHEMA_LOOP_RESULT


class MockAdapter(BoardProjectionAdapter):
    def __init__(self, provider: str = "plane") -> None:
        self._provider = provider
        self.created: list[EpicRef] = []
        self.moved: list[tuple[str, str]] = []

    @property
    def provider_name(self) -> str:
        return self._provider

    def ensure_card(self, epic: EpicRef) -> str:
        self.created.append(epic)
        return f"ext-{epic.epic_id}"

    def move_card(self, external_id: str, phase: str) -> None:
        self.moved.append((external_id, phase))


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _seed_project(root: Path, epic_id: str = "E1") -> LoopPaths:
    _write(
        root / f"memory-bank/app/plan/{epic_id}/md/plan.md",
        f"# Plan: {epic_id}\n\n- **AC-001:** seeded board projection.\n",
    )
    _write(root / f"memory-bank/app/plan/{epic_id}/yaml/decompose-index.yaml", f"""
schema: epic-decompose-index/v1
epic_id: {epic_id}
plan_id: {epic_id}
requirements_coverage:
  - id: AC-001
    step: s01
steps:
  - id: s01
    file: s01-one.yaml
    title: seeded step
    next_phase: APP IMPLEMENT
    status: pending
""")
    _write(root / f"memory-bank/app/plan/{epic_id}/yaml/steps/s01-one.yaml", f"""
schema: epic-decompose/v1
role: app
step_id: s01
plan_id: {epic_id}
title: seeded step
next_phase: APP IMPLEMENT
goal: seeded board projection
plan_contract:
  fr_ids: []
  ac_ids: [AC-001]
  nouns: [board projection]
  layout_paths: [implementation/app.txt]
  ac_quotes: ["AC-001: seeded board projection"]
  plan_jumps: []
context:
  consumes: []
  produces:
    - path: implementation/app.txt
      reason: seeded board projection
files:
  - implementation/app.txt
as_built: []
delta:
  - seeded board projection
deletes: []
out_of_scope: []
skills:
  impl: [test]
checkpoints:
  - id: cp1
    criterion: seeded board projection is executable
    verify: python3 -c "print('seeded')"
verify:
  - python3 -c "print('seeded')"
tdd: [red, green]
""")

    impl_yaml = f"""schema: epic-implement/v1
role: app
step_id: s01
plan_id: {epic_id}
task_id: {epic_id}
title: s01 — seeded step
date: 2026-09-21
status: in_progress
done:
  - seeded evidence
files: []
deletes: []
tests: []
integration_check: []
checkpoints:
  - id: cp1
    criterion: seeded
    status: in_progress
"""
    _write(root / f"memory-bank/app/implement/{epic_id}/s01-one.yaml", impl_yaml)
    return LoopPaths.for_project(root)


def test_checklist_ref_reports_live_decompose_reference(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _seed_project(tmp_path)
    LoopEngine(paths).start("E1", role="app")

    assert main(["checklist-ref", "--project", str(tmp_path), "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["agent_id"] == "verify-decompose"
    assert payload["checklist_ref"].startswith("CHECKLIST_REF id=decompose:app:E1")
    assert "evidence_class=decompose_tree" in payload["checklist_ref"]


def _write_projection_config(root: Path, provider: str = "plane") -> None:
    cfg = {
        "schema": "loop-board-projection/v1",
        "provider": provider,
        "phase_alias": {
            "QUEUED": "backlog",
            "PLAN": "design",
            "IMPLEMENT": "build",
            "QA": "verify",
            "DONE": "done",
            "HALT": "blocked",
        },
        "providers": {
            "bitrix24": {
                "webhook_url": "https://bx.example.com/rest/1/webhook",
                "group_id": 42,
                "responsible_id": 1,
                "stage_map": {"backlog": "1", "design": "2", "build": "3", "verify": "4", "done": "5", "blocked": "6"},
            },
            "plane": {
                "base_url": "https://plane.example.com",
                "api_key": "plane-key-123",
                "workspace_slug": "ws-demo",
                "project_id": "proj-999",
                "state_map": {"backlog": "s-1", "design": "s-2", "build": "s-3", "verify": "s-4", "done": "s-5", "blocked": "s-6"},
            },
        },
    }
    _write(root / ".loop" / "board-projection.yaml", yaml.safe_dump(cfg))


def test_cli_no_direct_vendor_imports():
    """Verify that loop/kernel/cli.py does not import vendor modules directly (AC-7, TM-009)."""
    cli_path = Path("loop/kernel/cli.py")
    tree = ast.parse(cli_path.read_text(encoding="utf-8"))
    forbidden_modules = {
        "loop.board_projection.adapters.bitrix24",
        "loop.board_projection.adapters.plane",
        "bitrix24",
        "plane",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for forbidden in forbidden_modules:
                    assert forbidden not in alias.name, f"Forbidden direct vendor import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for forbidden in forbidden_modules:
                assert forbidden not in mod, f"Forbidden direct vendor from-import: {mod}"


def test_cli_finish_halt_wire(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """finish and halt trigger project_after_transition without breaking on error (FR-004, AC-7, TM-009)."""
    paths = _seed_project(tmp_path, epic_id="E1")
    engine = LoopEngine(paths)
    engine.start("E1")

    cursor = engine.store.read()
    assert cursor is not None
    assert cursor.phase == "DECOMPOSE"
    assert cursor.step_id == "DECOMPOSE"

    # Bypass gate check for CLI finish command test
    monkeypatch.setattr(LoopEngine, "_require_gate_pass", lambda *args, **kwargs: None)

    calls = []

    def mock_project_after_transition(**kwargs: Any):
        calls.append(kwargs)
        if kwargs.get("phase") == "HALT":
            raise RuntimeError("simulated projection network error during halt")

    monkeypatch.setattr("loop.kernel.cli.project_after_transition", mock_project_after_transition)

    # 1. Test finish command wires projection
    rc = main(["finish", "--project", str(tmp_path), "--step", "DECOMPOSE", "--json"])
    assert rc == 0
    assert len(calls) == 1
    call = calls[0]
    assert call["epic_id"] == "E1"
    assert call["role"] == "app"
    # Transition moved to next step s02 in IMPLEMENT
    assert call["phase"] == "IMPLEMENT"

    # 2. Test halt command wires projection and soft-fails gracefully even if projection raises
    rc_halt = main(["halt", "--project", str(tmp_path), "--reason", "blocked on external dep", "--json"])
    assert rc_halt == 0
    assert len(calls) == 2
    halt_call = calls[1]
    assert halt_call["epic_id"] == "E1"
    assert halt_call["phase"] == "HALT"

    # Verify cursor state was successfully updated to HALTED despite projection error
    cur_halted = engine.store.read()
    assert cur_halted is not None
    assert cur_halted.status == CursorStatus.HALTED


def test_finish_projects_completed_epic_before_next_epic(monkeypatch: pytest.MonkeyPatch):
    """A roadmap boundary closes the old board card and opens the next phase."""
    from loop.kernel import cli

    before = Cursor(
        epic_id="E1",
        role="app",
        kind="feature",
        phase="QA",
        step_id="QA",
    )
    after = Cursor(
        epic_id="E2",
        role="app",
        kind="feature",
        phase="DECOMPOSE",
        step_id="DECOMPOSE",
    )
    transition = Transition(
        event="finish",
        reason="roadmap advance",
        phase="DECOMPOSE",
        step_id="DECOMPOSE",
        status=CursorStatus.ACTIVE,
        attempt=0,
    )
    calls: list[dict[str, Any]] = []

    def capture(**kwargs: Any):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(cli, "_project_transition", capture)

    active_projection, completed_projection = cli._project_finish_transition(
        project_root=Path("/tmp/project"),
        cursor_before=before,
        cursor_after=after,
        transition=transition,
    )

    assert active_projection is None
    assert completed_projection is None
    assert [(call["epic_id"], call["phase"], call["source"]) for call in calls] == [
        ("E1", "DONE", "finish:completed-epic"),
        ("E2", "DECOMPOSE", "finish:next-epic"),
    ]


def test_cli_start_projects_initial_phase(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Starting an epic after PLAN mirrors DECOMPOSE (the design column)."""
    _write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# plan\n")
    calls: list[dict[str, Any]] = []

    def capture(**kwargs: Any):
        calls.append(kwargs)

    monkeypatch.setattr("loop.kernel.cli.project_after_transition", capture)

    rc = main(["start", "--project", str(tmp_path), "--epic", "E2", "--json"])

    assert rc == 0
    assert calls[0]["phase"] == "DECOMPOSE"
    assert calls[0]["role"] == "app"


def test_cli_run_projects_auto_committed_transition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The normal run path mirrors transitions committed by SessionSupervisor."""
    _seed_project(tmp_path, epic_id="E1")
    monkeypatch.setattr(LoopEngine, "_require_gate_pass", lambda *args, **kwargs: None)
    monkeypatch.setattr("loop.kernel.cli.activate_loop_process", lambda **kwargs: None)

    calls: list[dict[str, Any]] = []

    def capture(**kwargs: Any):
        calls.append(kwargs)

    monkeypatch.setattr("loop.kernel.cli.project_after_transition", capture)
    monkeypatch.setattr("loop.kernel.cli.runtime_for", lambda *args, **kwargs: object())

    class FakeSupervisor:
        def __init__(self, engine, runtime, **kwargs: Any):
            self.engine = engine

        def run_step(self, prompt: str, *, model: str, project, session_id: str | None = None):
            transition = self.engine.finish(step_id="DECOMPOSE")
            return SessionRun(SessionOutcome.COMMITTED, None, transition, "done", 0)

    monkeypatch.setattr("loop.kernel.cli.SessionSupervisor", FakeSupervisor)

    rc = main(
        [
            "run",
            "--project",
            str(tmp_path),
            "--epic",
            "E1",
            "--model",
            "test-model",
            "--max-steps",
            "1",
            "--json",
        ]
    )

    assert rc == 0
    assert [call["phase"] for call in calls] == ["DECOMPOSE", "IMPLEMENT"]


def test_cli_run_continues_after_qa_to_bugfix_state_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Live QA→BUGFIX advance must not exit run(); next step is BUGFIX."""
    _seed_project(tmp_path, epic_id="E1")
    monkeypatch.setattr(LoopEngine, "_require_gate_pass", lambda *args, **kwargs: None)
    monkeypatch.setattr("loop.kernel.cli.activate_loop_process", lambda **kwargs: None)
    monkeypatch.setattr("loop.kernel.cli.project_after_transition", lambda **kwargs: None)
    monkeypatch.setattr("loop.kernel.cli.runtime_for", lambda *args, **kwargs: object())

    seen_phases: list[str] = []

    class FakeSupervisor:
        def __init__(self, engine, runtime, **kwargs: Any):
            self.engine = engine
            self.calls = 0

        def run_step(self, prompt: str, *, model: str, project, session_id: str | None = None):
            self.calls += 1
            cursor = self.engine.store.read()
            assert cursor is not None
            seen_phases.append(cursor.phase)
            if self.calls == 1:
                def planner(current, transaction):
                    candidate = Cursor.from_dict(current.to_dict())
                    candidate.phase = "BUGFIX"
                    candidate.step_id = "BUGFIX"
                    return TransactionPlan(candidate, {"event": "qa_failed"})

                self.engine.store.transact(planner)
                transition = Transition(
                    event="qa_failed",
                    reason="session-auto-finish:qa-fail",
                    phase="BUGFIX",
                    step_id="BUGFIX",
                    status=CursorStatus.ACTIVE,
                    attempt=0,
                )
                # STATE_CHANGED keeps run() alive; COMMITTED would exit before BUGFIX.
                return SessionRun(
                    SessionOutcome.STATE_CHANGED,
                    object(),  # type: ignore[arg-type]
                    transition,
                    "session-auto-finish:qa-fail",
                    0,
                )
            assert cursor.phase == "BUGFIX"
            return SessionRun(SessionOutcome.COMMITTED, None, None, "bugfix session started", 0)

    monkeypatch.setattr("loop.kernel.cli.SessionSupervisor", FakeSupervisor)

    rc = main(
        [
            "run",
            "--project",
            str(tmp_path),
            "--epic",
            "E1",
            "--model",
            "test-model",
            "--max-steps",
            "2",
            "--json",
        ]
    )

    assert rc == 0
    assert seen_phases[0] == "DECOMPOSE"
    assert seen_phases[1] == "BUGFIX"


def test_cli_run_projects_context_sync_pending_as_qa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An accepted QA pass waiting for its worker stays on the QA column."""
    _seed_project(tmp_path, epic_id="E1")
    monkeypatch.setattr("loop.kernel.cli.activate_loop_process", lambda **kwargs: None)

    calls: list[dict[str, Any]] = []

    def capture(**kwargs: Any):
        calls.append(kwargs)

    monkeypatch.setattr("loop.kernel.cli.project_after_transition", capture)
    monkeypatch.setattr("loop.kernel.cli.runtime_for", lambda *args, **kwargs: object())

    class FakeSupervisor:
        def __init__(self, engine, runtime, **kwargs: Any):
            self.engine = engine

        def run_step(self, prompt: str, *, model: str, project, session_id: str | None = None):
            transition = Transition(
                event="verdict_accepted",
                reason="qa pass; context-sync required",
                phase="QA",
                step_id="QA",
                status=CursorStatus.ACTIVE,
                attempt=0,
                metadata={"context_sync_required": True},
            )
            return SessionRun(SessionOutcome.COMMITTED, None, transition, "done", 0)

    monkeypatch.setattr("loop.kernel.cli.SessionSupervisor", FakeSupervisor)

    rc = main(
        [
            "run",
            "--project",
            str(tmp_path),
            "--epic",
            "E1",
            "--model",
            "test-model",
            "--max-steps",
            "1",
            "--json",
        ]
    )

    assert rc == 0
    assert calls[-1]["phase"] == "QA"


def test_cli_run_projects_implicit_roadmap_boundary_without_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A boundary hook that rotates the cursor still projects the completed epic."""
    _seed_project(tmp_path, epic_id="E1")
    _seed_project(tmp_path, epic_id="E2")
    monkeypatch.setattr("loop.kernel.cli.activate_loop_process", lambda **kwargs: None)

    calls: list[dict[str, Any]] = []

    def capture(**kwargs: Any):
        calls.append(kwargs)

    monkeypatch.setattr("loop.kernel.cli.project_after_transition", capture)
    monkeypatch.setattr("loop.kernel.cli.runtime_for", lambda *args, **kwargs: object())

    class FakeSupervisor:
        def __init__(self, engine, runtime, **kwargs: Any):
            self.engine = engine
            self.calls = 0

        def run_step(self, prompt: str, *, model: str, project, session_id: str | None = None):
            self.calls += 1
            if self.calls == 1:
                def planner(current, transaction):
                    candidate = Cursor.from_dict(current.to_dict())
                    candidate.epic_id = "E2"
                    candidate.phase = "DECOMPOSE"
                    candidate.step_id = "DECOMPOSE"
                    candidate.session_id = "session-e2"
                    return TransactionPlan(candidate, {"event": "context_sync_completed"})

                self.engine.store.transact(planner)
                return SessionRun(SessionOutcome.SESSION_ROTATED, None, None, "boundary rotated", 0)
            return SessionRun(SessionOutcome.COMMITTED, None, None, "done", 0)

    monkeypatch.setattr("loop.kernel.cli.SessionSupervisor", FakeSupervisor)

    rc = main(
        [
            "run",
            "--project",
            str(tmp_path),
            "--epic",
            "E1",
            "--model",
            "test-model",
            "--max-steps",
            "2",
            "--json",
        ]
    )

    assert rc == 0
    assert [(call["epic_id"], call["phase"]) for call in calls[-2:]] == [
        ("E1", "DONE"),
        ("E2", "DECOMPOSE"),
    ]


def test_cli_board_sync_uses_plan_phase_without_cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Manual catch-up after PLAN starts the card in design, not backlog."""
    _write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# plan\n")
    _write_projection_config(tmp_path, provider="plane")
    fake_adapter = MockAdapter(provider="plane")
    monkeypatch.setattr("loop.board_projection.service.get_adapter", lambda cfg: fake_adapter)

    rc = main(["board-sync", "--project", str(tmp_path), "--epic", "E2", "--json"])

    assert rc == 0
    assert len(fake_adapter.created) == 1
    assert fake_adapter.created[0].phase == "PLAN"


def test_cli_board_sync_persists_unexpected_exception_diagnostic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _seed_project(tmp_path, epic_id="E1")
    _write_projection_config(tmp_path, provider="plane")

    def fail_projection(**kwargs: Any):
        raise RuntimeError("projection transport exploded")

    monkeypatch.setattr("loop.kernel.cli.project_epic_phase", fail_projection)

    rc = main(["board-sync", "--project", str(tmp_path), "--epic", "E1", "--json"])

    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["diagnostic_id"]
    diagnostic_path = Path(payload["diagnostic_path"])
    assert diagnostic_path.is_file()
    assert "projection transport exploded" in diagnostic_path.read_text(encoding="utf-8")


def test_cli_finish_without_config_no_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """finish without config succeeds with explicit disabled status and zero HTTP (AC-5, SC-002, TM-001)."""
    paths = _seed_project(tmp_path, epic_id="E1")
    engine = LoopEngine(paths)
    engine.start("E1")

    # Bypass gate check for CLI finish test
    monkeypatch.setattr(LoopEngine, "_require_gate_pass", lambda *args, **kwargs: None)

    # Ensure no config file exists
    cfg_file = tmp_path / ".loop" / "board-projection.yaml"
    assert not cfg_file.exists()

    # Track if any adapter or http call was attempted
    import httpx
    monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: pytest.fail("HTTP call attempted when config missing!"))

    rc = main(["finish", "--project", str(tmp_path), "--step", "DECOMPOSE", "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["projection_status"] == "disabled"
    assert payload["projection_disabled_reason"] == "missing_config"


def test_cli_halt_without_config_exposes_disabled_reason(tmp_path: Path, capsys: pytest.CaptureFixture):
    """halt without config exposes explicit disabled reason in output."""
    paths = _seed_project(tmp_path, epic_id="E1")
    engine = LoopEngine(paths)
    engine.start("E1")

    rc = main(["halt", "--project", str(tmp_path), "--reason", "blocked", "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["projection_status"] == "disabled"
    assert payload["projection_disabled_reason"] == "missing_config" 


def test_cli_board_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """board-sync subcommand performs projection catch-up and clears sync_error (FR-012, TM-008)."""
    paths = _seed_project(tmp_path, epic_id="E1")
    engine = LoopEngine(paths)
    engine.start("E1")

    _write_projection_config(tmp_path, provider="plane")
    map_path = tmp_path / ".loop" / "board-epic-map.yaml"

    # Seed map with existing error
    initial_map = BoardEpicMap(
        provider="plane",
        epics={
            "E1": EpicMapEntry(
                external_id="ext-E1",
                last_phase="PLAN",
                sync_error="Network timeout: Connection refused",
            )
        },
    )
    save_board_epic_map(initial_map, map_path)

    fake_adapter = MockAdapter(provider="plane")

    monkeypatch.setattr("loop.board_projection.service.get_adapter", lambda cfg: fake_adapter)

    # Run board-sync with explicit --epic
    rc = main(["board-sync", "--project", str(tmp_path), "--epic", "E1", "--json"])
    assert rc == 0

    # Verify fake_adapter moved card
    assert len(fake_adapter.moved) == 1
    assert fake_adapter.moved[0][0] == "ext-E1"

    # Verify sync_error was cleared in the sidecar mapping
    reloaded_map = load_board_epic_map(map_path)
    entry = reloaded_map.epics.get("E1")
    assert entry is not None
    assert entry.sync_error is None
