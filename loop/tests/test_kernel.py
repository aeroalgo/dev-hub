from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from loop.kernel.engine import LoopEngine, TransitionError
from loop.kernel.checklist import checklist_prompt_block
from loop.kernel.cli import (
    _role_rules_dir,
    _bugfix_gate_paths,
    _gate_protocol,
    _gate_recovery_prompt,
    _context_sync_parent_pack,
    _phase_gate_agent,
    _phase_instruction,
    _qa_gate_context,
)
from loop.kernel.verdict import extract_json_fence
from loop.kernel.index import (
    Queue,
    Step,
    _load_yaml_mapping,
    implement_path,
    load_step_decompose,
    normalize_decompose_list_fields,
    phase_payload,
    repair_yaml_double_quoted_escapes,
    validate_decompose_tree,
)
from loop.kernel.lifecycle import SubagentLifecycle
from loop.kernel.model import CursorStatus, RuntimeResult
from loop.kernel.runtime import (
    CodexRuntime,
    Runtime,
    _collaboration_state,
    _inflight_tool_state,
    _progress_seen,
)
from loop.kernel.recovery import resolve_recovery_route
from loop.kernel.session import SessionOutcome, SessionSupervisor
from loop.kernel.store import CursorStore, LoopPaths, TransactionPlan, harness_reference
from loop.kernel.verdict import (
    BoundaryIdentity,
    ContextSyncResult,
    GateVerdict,
    SCHEMA_LOOP_RESULT,
    SCHEMA_SUNSET_INVENTORY,
    validate_boundary,
    validate_sync_message,
    validate_gate_message,
)
from loop.kernel.inventory import read_sunset_sidecar
from loop.config import LoopSettings


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _fail_blockers(*rows: str) -> list[str]:
    if rows:
        return list(rows)
    return [
        "test_blocker | memory-bank/app/plan/E1/yaml/decompose-index.yaml | apply the fixture repair described by the test"
    ]


def _seed_implement(
    root: Path,
    *,
    step_id: str,
    filename: str,
    epic_id: str = "E1",
    status: str = "in_progress",
    checkpoint_status: str = "pending",
) -> None:
    write(
        root / f"memory-bank/app/implement/{epic_id}/{filename}",
        f"""
schema: epic-implement/v1
role: app
step_id: {step_id}
plan_id: {epic_id}
task_id: {epic_id}
title: {step_id} — seeded step
date: 2026-09-21
status: {status}
done:
  - seeded evidence
files: []
deletes: []
tests: []
integration_check: []
checkpoints:
  - id: cp1
    criterion: seeded
    status: {checkpoint_status}
wire_complete:
  deny_old_proven: true
  call_sites: [implementation/app.txt]
  enforce_path: [implementation/app.txt]
  dual_path_rg: [seeded]
  instruction_rg: [seeded]
""",
    )


def _seed_queue_implement_complete(root: Path, *, epic_id: str = "E1") -> None:
    """Mark all seeded implement artifacts completed — required before QA routing."""
    _seed_implement(
        root,
        step_id="s01",
        filename="s01-one.yaml",
        epic_id=epic_id,
        status="completed",
        checkpoint_status="done",
    )
    _seed_implement(
        root,
        step_id="s02",
        filename="s02-two.yaml",
        epic_id=epic_id,
        status="completed",
        checkpoint_status="done",
    )


def _seed_context_sync(root: Path, *, epic_id: str = "E1") -> None:
    del root, epic_id


def _context_sync_message(cursor, sync_path: str | None = None, *, status: str = "done") -> str:
    body: dict[str, object] = {}
    if sync_path:
        body = {"sync_path": sync_path}
    payload = {
        "schema": SCHEMA_LOOP_RESULT,
        "kind": "sync",
        "outcome": status,
        "agent_id": "context-sync",
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "step_id": cursor.step_id,
        "recorded_at": "2026-09-21T00:00:00+00:00",
        "payload": body,
    }
    return "```json\n" + json.dumps(payload) + "\n```"


def _sync_result(
    *,
    agent_id: str,
    epic_id: str,
    status: str,
    session_id: str,
    recorded_at: str,
    step_id: str = "QA",
    sync_path: str | None = None,
    **_ignored: object,
) -> ContextSyncResult:
    body: dict[str, object] = {}
    if sync_path:
        body = {"sync_path": sync_path}
    return ContextSyncResult(
        schema=SCHEMA_LOOP_RESULT,
        kind="sync",
        outcome=status,
        agent_id=agent_id,
        epic_id=epic_id,
        session_id=session_id,
        step_id=step_id,
        recorded_at=recorded_at,
        payload=body,
    )


def _repair_payload(
    cursor,
    *,
    outcome: str,
    fixed_blockers: list[str],
    remaining_blockers: list[str],
    recorded_at: str,
    agent_id: str = "gate-repair",
    parent_evidence_id: str | None = None,
    repair: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "schema": SCHEMA_LOOP_RESULT,
        "kind": "repair",
        "outcome": outcome,
        "agent_id": agent_id,
        "session_id": cursor.session_id,
        "epic_id": cursor.epic_id,
        "step_id": cursor.step_id,
        "recorded_at": recorded_at,
        "payload": {
            "parent_evidence_id": parent_evidence_id or cursor.session_id,
            "fixed_blockers": fixed_blockers,
            "remaining_blockers": remaining_blockers,
            **({"repair": repair} if repair is not None else {}),
        },
    }


def seed_project(root: Path) -> LoopPaths:
    write(root / "memory-bank/app/plan/E1/md/plan.md", """
# Plan: E1

- **AC-001:** seeded loop lifecycle.
- **AC-002:** seeded loop continuation.
""")
    write(root / "memory-bank/app/plan/E1/yaml/decompose-index.yaml", """
schema: epic-decompose-index/v1
epic_id: E1
plan_id: E1
requirements_coverage:
  - id: AC-001
    step: s01
  - id: AC-002
    step: s02
effort_probe:
  independent_outcomes: [s01, s02]
  split_seams: [implementation/app.txt]
split_rationale: seeded multi-step lifecycle
steps:
  - id: s01
    file: s01-one.yaml
    title: s01
    next_phase: APP IMPLEMENT
    status: pending
  - id: s02
    file: s02-two.yaml
    title: s02
    next_phase: APP IMPLEMENT
    status: pending
""")
    for step_id, filename, ac_id in (
        ("s01", "s01-one.yaml", "AC-001"),
        ("s02", "s02-two.yaml", "AC-002"),
    ):
        write(root / f"memory-bank/app/plan/E1/yaml/steps/{filename}", f"""
schema: epic-decompose/v1
role: app
step_id: {step_id}
plan_id: E1
title: {step_id}
next_phase: APP IMPLEMENT
goal: seeded loop lifecycle
plan_contract:
  fr_ids: []
  ac_ids: [{ac_id}]
  nouns: [loop lifecycle]
  layout_paths: [implementation/app.txt]
  ac_quotes: ["{ac_id}: seeded loop lifecycle"]
  plan_jumps: []
context:
  consumes: []
  produces:
    - path: implementation/app.txt
      reason: seeded loop lifecycle
files:
  - implementation/app.txt
as_built: []
delta:
  - seeded loop lifecycle
deletes: []
out_of_scope: []
skills:
  impl: [test]
checkpoints:
  - id: cp1
    criterion: seeded loop lifecycle is executable
    verify: python3 -c "print('seeded')"
verify:
  - python3 -c "print('seeded')"
tdd: [red, green]
""")
    _seed_implement(root, step_id="s01", filename="s01-one.yaml")
    _seed_implement(root, step_id="s02", filename="s02-two.yaml")
    paths = LoopPaths(project=root, hub=root / "hub")
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-decompose",
            verdict="PASS",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-09-18T18:59:00+00:00",
        ),
        expected_agent_id="verify-decompose",
    )
    return paths


def _finish_via_gate(engine: LoopEngine, *, recorded_at: str = "2026-09-18T19:00:00+00:00"):
    cursor = engine.store.read()
    assert cursor is not None
    if cursor.phase == "QA":
        qa_root = engine.paths.project / f"memory-bank/app/qa/{cursor.epic_id}"
        artifacts = sorted(qa_root.glob("qa-*.yaml"), key=lambda path: path.stat().st_mtime_ns)
        latest = artifacts[-1].read_text(encoding="utf-8") if artifacts else ""
        qa_requires_own_contract = (
            "schema: app-qa/v1" in latest
            or "qa_result: fail" in latest
            or "qa_result: blocked" in latest
            or "browser:" in latest
            or "live_smoke:" in latest
        )
        if not qa_requires_own_contract:
            write(
                qa_root / "qa-app-default.yaml",
                f"""schema: app-qa/v1
role: app
epic_id: {cursor.epic_id}
qa_result: pass
checklist_sha256: sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
ac_plus: []
ac_minus: []
section_011: []
prior_blockers: []
test_plan: {{catalog: .cursor/templates/qa/test-catalog.yaml, selected: [], not_applicable: [], not_run: []}}
coverage_map: []
review: {{status: skip, findings: []}}
test_audit: {{status: skip, findings: []}}
browser: {{status: n/a, journeys: [], artifacts: []}}
retro: {{status: done, defect_missed: none, redundant_gate: none, flaky_test: none, next_cycle_change: none}}
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: seeded backend pass
""",
            )
    agent = {
        "DECOMPOSE": "verify-decompose",
        "IMPLEMENT": "verify-implement",
        "TASK": "verify-implement",
        "REFACTOR": "verify-implement",
        "BUGFIX": "verify-bugfix",
        "QA": "verify-qa",
    }.get(cursor.phase)
    assert agent is not None
    return engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id=agent,
            verdict="PASS",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at=recorded_at,
        ),
        expected_agent_id=agent,
    )


def _start_decompose_gate_project(
    root: Path,
    *,
    epic_id: str = "E-DECOMPOSE-GATE",
) -> tuple[LoopPaths, LoopEngine]:
    write(
        root / f"memory-bank/app/plan/{epic_id}/md/plan.md",
        f"# Plan: {epic_id}\n\n- **AC-001:** decompose gate.\n",
    )
    paths = LoopPaths(project=root, hub=root / "hub")
    engine = LoopEngine(paths)
    cursor = engine.start(epic_id)
    assert cursor.phase == "DECOMPOSE"
    write(
        root / f"memory-bank/app/plan/{epic_id}/yaml/decompose-index.yaml",
        f"""schema: epic-decompose-index/v1
plan_id: {epic_id}
requirements_coverage:
  - id: AC-001
    step: s01
steps:
  - id: s01
    file: s01.yaml
    title: s01
    next_phase: APP IMPLEMENT
    status: pending
""",
    )
    write(
        root / f"memory-bank/app/plan/{epic_id}/yaml/steps/s01.yaml",
        _minimal_decompose_shard(
            step_id="s01",
            plan_id=epic_id,
            verify_line='python3 -c "print(1)"',
        ),
    )
    return paths, engine


def test_cursor_is_the_only_runtime_state_and_finish_advances_index(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)

    cursor = engine.start("E1")
    assert cursor.phase == "IMPLEMENT"
    assert cursor.step_id == "s01"
    assert paths.cursor.is_file()
    assert not (paths.runtime / "state.json").exists()
    assert not (paths.runtime / "checkpoint.json").exists()
    assert not (paths.runtime / "last-session.json").exists()

    transition = _finish_via_gate(engine)
    assert transition.phase == "IMPLEMENT"
    assert transition.step_id == "s02"
    index = (tmp_path / "memory-bank/app/plan/E1/yaml/decompose-index.yaml").read_text()
    assert "id: s01" in index and "status: completed" in index


def test_verify_implement_rejects_agent_written_completion_status(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)

    assert lifecycle.start_context(
        {"cwd": str(tmp_path), "agent_type": "verify-implement"}
    )
    artifact_path = tmp_path / "memory-bank/app/implement/E1/s01-one.yaml"
    artifact_path.write_text(
        artifact_path.read_text(encoding="utf-8").replace(
            "status: in_progress", "status: completed", 1
        ),
        encoding="utf-8",
    )

    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": _verdict_message(cursor),
        }
    )

    assert not action.ok
    assert "step_status_machine_owned" in action.diagnostic_codes
    assert engine.store.read().step_id == "s01"

    artifact_path.write_text(
        artifact_path.read_text(encoding="utf-8")
        .replace("status: completed", "status: in_progress", 1)
        .replace("status: done", "status: pending", 1),
        encoding="utf-8",
    )
    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": _verdict_message(cursor),
        }
    )

    assert not action.ok
    assert "checkpoint_status_machine_owned" in action.diagnostic_codes


def test_native_verifier_spawn_flushes_machine_owned_implement_status(tmp_path: Path) -> None:
    from loop.kernel.implement_schema import validate_implement_artifact

    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    artifact_path = tmp_path / "memory-bank/app/implement/E1/s01-one.yaml"
    artifact_path.write_text(
        artifact_path.read_text(encoding="utf-8")
        .replace("status: in_progress", "status: completed", 1)
        .replace("status: pending", "status: done", 1),
        encoding="utf-8",
    )

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    prompt = _gate_protocol(cursor, tmp_path, "verify-implement", engine=engine).replace(
        "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
        checklist_prompt_block(
            tmp_path,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            agent_id="verify-implement",
            kind=cursor.kind,
        ),
    )

    assert runtime._guard_native_spawn(
        {"prompt": prompt}, "verify-implement"
    ) is None
    artifact = validate_implement_artifact(
        artifact_path,
        expected_step_id="s01",
        expected_plan_id="E1",
        rewrite=False,
    )
    assert artifact.status == "in_progress"
    assert all(checkpoint.status == "done" for checkpoint in artifact.checkpoints)
    assert engine.store.event_match_count(
        "machine_status_flushed",
        {
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "step_id": cursor.step_id,
            "agent_id": "verify-implement",
        },
    ) == 1


def test_verifier_child_receives_checklist_recomputed_after_implement_flush(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    artifact_path = tmp_path / "memory-bank/app/implement/E1/s01-one.yaml"
    artifact_text = artifact_path.read_text(encoding="utf-8")
    artifact_path.unlink()

    initial = checklist_prompt_block(
        tmp_path,
        role=cursor.role,
        epic_id=cursor.epic_id,
        step_id=cursor.step_id,
        agent_id="verify-implement",
    )
    assert initial.startswith("CHECKLIST_REF invalid:")
    artifact_path.write_text(artifact_text, encoding="utf-8")

    context = SubagentLifecycle(paths).start_context(
        {"cwd": str(tmp_path), "agent_type": "verify-implement"}
    )

    assert context is not None
    assert "Machine-current CHECKLIST_REF id=feature:app:E1:s01" in context
    assert "evidence_class=implement_evidence" in context
    assert "supersedes any earlier parent CHECKLIST_REF value or diagnostic" in context


def test_new_plan_starts_decompose_before_index_exists(tmp_path: Path) -> None:
    write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# Plan: E2\n")
    paths = LoopPaths(project=tmp_path, hub=tmp_path / "hub")

    cursor = LoopEngine(paths).start("E2")

    assert cursor.phase == "DECOMPOSE"
    assert cursor.step_id == "DECOMPOSE"
    assert cursor.status == CursorStatus.ACTIVE
    context = paths.active_context.read_text(encoding="utf-8")
    assert "memory-bank/app/plan/E2/md/plan.md" in context


def test_active_context_uses_canonical_harness_when_project_link_is_unavailable(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    canonical = paths.hub / "harness/cursor/rules/app_developer/isolation_rules/_lean/decompose.mdc"
    write(canonical, "# canonical gate\n")

    cursor = LoopEngine(paths).start("E1")
    cursor = replace(cursor, phase="DECOMPOSE", step_id="DECOMPOSE")

    assert harness_reference(
        tmp_path,
        ".cursor/rules/app_developer/isolation_rules/_lean/decompose.mdc",
        hub=paths.hub,
    ) == str(canonical)
    assert f"{canonical} — phase Gates" in LoopEngine(paths)._render_body(cursor)


def test_rewind_to_decompose_after_implementation_progress(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)

    transition = engine.rewind("DECOMPOSE")

    assert transition.phase == "DECOMPOSE"
    assert transition.step_id == "DECOMPOSE"
    assert engine.store.read().status == CursorStatus.ACTIVE


def test_verify_decompose_pass_atomically_promotes_without_analyze_artifact(tmp_path: Path) -> None:
    paths, engine = _start_decompose_gate_project(tmp_path)
    cursor = engine.store.read()
    assert cursor is not None

    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-decompose",
                "last_assistant_message": _verdict_message(
                    cursor,
                    agent_id="verify-decompose",
                ),
        }
    )

    assert action.ok
    assert action.continue_session is False
    assert action.transition["phase"] == "IMPLEMENT"
    assert action.transition["changed"] is True
    after = engine.store.read()
    assert after is not None
    assert after.phase == "IMPLEMENT"
    assert after.step_id == "s01"
    assert '"event": "verdict_accepted"' in paths.events.read_text(encoding="utf-8")


def test_codex_runtime_ends_after_verify_decompose_pass(tmp_path: Path) -> None:
    paths, engine = _start_decompose_gate_project(tmp_path)
    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    cursor = engine.store.read()
    assert cursor is not None

    verify_output = runtime._child_verdict(
        "verify-thread",
        "verify-decompose",
        _verdict_message(cursor, agent_id="verify-decompose"),
    )
    assert verify_output is not None
    assert runtime._end_session_requested is True
    assert engine.store.read().phase == "IMPLEMENT"


def test_codex_runtime_keeps_parent_alive_after_product_gate_failure(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    message = "```json\n" + json.dumps(
        {
            "schema": SCHEMA_LOOP_RESULT,
            "kind": "gate",
            "outcome": "fail",
            "agent_id": "verify-implement",
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "step_id": cursor.step_id,
            "recorded_at": "2026-09-18T19:00:00+00:00",
            "payload": {
                "blockers": [
                    "product_contract | memory-bank/app/plan/E1/yaml/steps/s01.yaml | repair the missing contract"
                ]
            },
        }
    ) + "\n```"

    output = runtime._child_verdict("verify-thread", "verify-implement", message)

    assert output is not None and "FAIL" in output
    assert runtime._end_session_requested is False
    assert engine.latest_gate_failure(engine.store.read()) is not None


def test_codex_runtime_keeps_malformed_gate_in_same_step_for_reemit(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)

    for index in range(3):
        output = runtime._child_verdict(
            f"verify-thread-{index}",
            "verify-implement",
            f"invalid verdict {index}",
        )
        assert output is not None
        assert "PRE_KERNEL_CORRECTION=" in output
        assert "STEP RESTARTED" not in output
        assert runtime._end_session_requested is False

    assert engine.store.read().step_id == "s01"
    assert engine.store.latest_event("step_restarted") is None


def test_codex_runtime_keeps_gate_close_after_wrong_verifier(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)

    output = runtime._child_verdict(
        "verify-thread",
        "verify-qa",
        _verdict_message(cursor, agent_id="verify-qa"),
    )

    assert output is not None
    assert "PRE_KERNEL_CORRECTION" in output
    assert "agent_type=verify-implement" in output
    assert runtime._end_session_requested is False
    assert engine.store.read().step_id == cursor.step_id
    assert engine.store.latest_event("verdict_recorded") is None


def test_codex_runtime_rejects_context_sync_prose_under_live_contract(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml",
        "schema: epic-qa/v1\nqa_result: pass\n",
    )
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    runtime._expected_subagent_type = "verify-qa"
    runtime._collab_agents["sync-thread"] = "context-sync"

    assert runtime._collaboration_label({}) == "unknown"
    output = runtime._child_verdict(
        "sync-thread",
        "context-sync",
        "Синхронизация корневого канона завершена.",
    )

    assert output is not None
    assert "gate context-sync handoff REJECTED" in output
    assert SCHEMA_LOOP_RESULT in output
    assert runtime._end_session_requested is False
    assert engine.store.read().phase == "QA"
    assert engine.store.latest_event("context_sync_rejected") is not None


def test_runtime_bootstrap_stop_records_repair_not_gate_verdict(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    lifecycle = SubagentLifecycle(paths)
    message = (
        "```json\n"
        + json.dumps(
            {
                "schema": SCHEMA_LOOP_RESULT,
                "kind": "repair",
                "outcome": "done",
                "agent_id": "runtime-bootstrap",
                "session_id": cursor.session_id,
                "epic_id": cursor.epic_id,
                "step_id": cursor.step_id,
                "recorded_at": "2026-11-17T08:39:54Z",
                "payload": {
                    "parent_evidence_id": cursor.session_id,
                    "fixed_blockers": ["wire_evidence_missing"],
                    "remaining_blockers": [],
                },
            }
        )
        + "\n```"
    )
    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "runtime-bootstrap",
            "last_assistant_message": message,
        }
    )
    assert action.ok
    recorded = engine.store.latest_event("repair_recorded")
    assert recorded is not None
    assert recorded["agent_id"] == "runtime-bootstrap"
    assert recorded["status"] == "done"
    assert engine.store.latest_event("verdict_rejected") is None


def test_spawn_complete_labels_runtime_bootstrap_not_phase_gate(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    runtime._expected_subagent_type = "verify-qa"
    prompt = (
        "agent_type=runtime-bootstrap\n"
        "NEED:\n- wire_evidence_missing | qa/wire.json | seed learner\n"
        "GOAL:\n- expose ELMS_BROWSER_TEST_*\n"
        "ALLOW OPS:\n- seed/login env\n"
        "VERIFY:\n- env -u\n"
    )
    # Codex often starts spawn with empty receiver ids.
    started = runtime._collaboration_progress(
        {"tool": "spawn_agent", "prompt": prompt, "receiver_thread_ids": []}
    )
    assert "type=runtime-bootstrap" in started
    completed = runtime._completed_collaboration_progress(
        {
            "tool": "spawn_agent",
            "prompt": prompt,
            "receiver_thread_ids": ["child-1"],
            "agents_states": {"child-1": {"status": "pending_init", "message": None}},
        }
    )
    assert "← subagent runtime-bootstrap id=child-1 status=pending_init" in completed
    assert "verify-qa" not in completed


def test_codex_runtime_context_sync_result_advances_roadmap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    write(tmp_path / "memory-bank/app/plan/E1/md/plan.md", "# E1\n")
    write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# E2\n")
    write(
        tmp_path / "memory-bank/app/roadmap/queue.yaml",
        """version: roadmap-queue/v2
role: app
queue:
- id: T-E1
  epic_id: E1
  kind: feature
  plan: plan-E1.md
- id: T-E2
  epic_id: E2
  kind: feature
  plan: plan-E2.md
done: []
""",
    )
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml",
        "schema: epic-qa/v1\nqa_result: pass\n",
    )
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    sync_path = "memory-bank/app/context-sync/E1/sync-20260921-current.md"
    write(tmp_path / sync_path, "# Context sync\n")

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    runtime._expected_subagent_type = "verify-qa"
    runtime._collab_agents["sync-thread"] = "verify-qa"
    output = runtime._child_verdict(
        "sync-thread",
        "verify-qa",
        _context_sync_message(cursor, sync_path),
    )

    assert output is not None
    assert "context_sync_completed" in output
    assert runtime._end_session_requested is True
    after = engine.store.read()
    assert after is not None
    assert after.epic_id == "E2"
    assert after.phase == "DECOMPOSE"


def test_context_sync_parent_pack_binds_worker_type_explicitly(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"

    pack = _context_sync_parent_pack(tmp_path, cursor)
    assert pack.startswith("Context-sync parent pack")
    assert "agent_type=context-sync" in pack
    assert "agent_type=verify-decompose" not in pack

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    runtime._expected_subagent_type = "verify-qa"
    started = runtime._collaboration_progress(
        {
            "tool": "spawn_agent",
            "prompt": _phase_instruction(cursor, tmp_path, engine),
            "receiver_thread_ids": [],
        }
    )
    assert "type=context-sync" in started
    mislabeled = runtime._collaboration_progress(
        {
            "tool": "spawn_agent",
            "prompt": "agent_type=verify-decompose\nQA PASS is accepted; sync worker only",
            "receiver_thread_ids": [],
        }
    )
    assert "type=context-sync" in mislabeled


def test_context_sync_spawn_is_denied_until_qa_pass_is_accepted(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    lifecycle = SubagentLifecycle(paths)

    with pytest.raises(TransitionError, match="expected agent_type=verify-qa"):
        lifecycle.start_context(
            {
                "cwd": str(tmp_path),
                "agent_type": "context-sync",
                "prompt": "agent_type=context-sync",
            }
        )

    rejected = engine.store.latest_event("managed_child_spawn_rejected")
    assert rejected is not None
    assert rejected["expected_agent_id"] == "verify-qa"
    assert rejected["agent_id"] == "context-sync"
    verify_context = lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-qa",
            "prompt": "agent_type=verify-qa",
        }
    )
    assert verify_context is not None

    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml",
        "schema: epic-qa/v1\nqa_result: pass\n",
    )
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None
    context = lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "context-sync",
            "prompt": "agent_type=context-sync",
        }
    )
    assert context is not None
    assert "Run only after the parent has received accepted gate outcome=pass from verify-qa" in context
    assert f"GATE_IDENTITY session_id={cursor.session_id} epic_id=E1 step_id=QA" in context
    assert "exact session_id, epic_id, and step_id copied verbatim" in context
    assert "ALLOW WRITE: memory-bank/techContext.md" in context
    assert "valid no-op and return outcome=done" in context


def test_native_context_sync_spawn_uses_the_same_kernel_guard(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    denied = runtime._collaboration_progress(
        {
            "tool": "spawn_agent",
            "prompt": "agent_type=context-sync\nQA PASS is not accepted",
            "receiver_thread_ids": ["sync-thread"],
        }
    )

    assert "managed child spawn denied" in denied
    assert "PRE_KERNEL_CORRECTION" in denied
    assert "immediately spawn ONLY agent_type=verify-qa" in denied
    assert "REQUIRED SPAWN agent_type=verify-qa" in denied
    assert runtime._end_session_requested is False
    event = engine.store.latest_event("managed_child_spawn_rejected")
    assert event is not None
    assert event["expected_agent_id"] == "verify-qa"
    assert event["agent_id"] == "context-sync"


def test_gate_close_denied_verifier_result_is_discarded_in_same_step_life(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    blocker = "ownership_gap | s03.yaml | assign the dashboard contract to s03"
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-implement",
            "verdict": "FAIL",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "verdict_phase_epoch": str(cursor.phase_epoch),
            "blockers": [blocker],
        }
    )

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    denied = runtime._collaboration_progress(
        {
            "tool": "spawn_agent",
            "agent_type": "verify-implement",
            "prompt": "agent_type=verify-implement",
            "receiver_thread_ids": ["verify-thread"],
        }
    )
    assert "PRE_KERNEL_CORRECTION" in denied
    assert "fix the accepted blockers in parent" in denied
    assert blocker in denied
    assert "REQUIRED SPAWN agent_type=verify-implement" in denied
    assert runtime._end_session_requested is False

    fence = (
        "```json\n"
        "{\n"
        '  "schema": "loop-result/v1",\n'
        '  "kind": "gate",\n'
        '  "outcome": "fail",\n'
        '  "agent_id": "verify-implement",\n'
        f'  "session_id": "{cursor.session_id}",\n'
        f'  "epic_id": "{cursor.epic_id}",\n'
        f'  "step_id": "{cursor.step_id}",\n'
        '  "recorded_at": "2026-09-01T12:00:00Z",\n'
        '  "payload": {"blockers": ["stale | x.py | should not be accepted"]}\n'
        "}\n"
        "```"
    )
    discarded = runtime._child_verdict("verify-thread", "verify-implement", fence)
    assert discarded is not None
    assert "managed child result discarded" in discarded
    assert "fix the accepted blockers in parent" in discarded
    assert runtime._end_session_requested is False
    assert engine.store.latest_event("verdict_recorded")["blockers"] == [blocker]


def test_native_spawn_without_agent_type_uses_live_kernel_worker(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml",
        "schema: epic-qa/v1\nqa_result: pass\n",
    )
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    assert engine.qa_context_sync_pending(cursor)

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    denied = runtime._collaboration_progress(
        {
            "tool": "spawn_agent",
            "prompt": "Run the required post-accepted-QA context-sync worker only.",
            "receiver_thread_ids": ["sync-thread"],
        }
    )

    assert "subagent spawn type=context-sync" in denied
    assert engine.store.latest_event("managed_child_spawn_rejected") is None

    context = runtime._collab_lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "prompt": "Run the required post-accepted-QA context-sync worker only.",
        }
    )
    assert context is not None
    assert context.startswith("agent_type=context-sync\n")


def test_native_verifier_spawn_rejects_missing_required_allow_read_path(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    parent_prompt = _gate_protocol(cursor, tmp_path, "verify-decompose", engine=engine)
    prompt = parent_prompt.replace(
        "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
        checklist_prompt_block(
            tmp_path,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            agent_id="verify-decompose",
            kind=cursor.kind,
        ),
    )

    lifecycle.guard_native_spawn("verify-decompose", prompt)

    incomplete = prompt.replace(
        "- memory-bank/app/plan/E1/yaml/decompose-index.yaml\n", "", 1
    )
    with pytest.raises(TransitionError, match="allow_read_missing"):
        lifecycle.guard_native_spawn("verify-decompose", incomplete)

    rejected = engine.store.latest_event("managed_child_spawn_rejected")
    assert rejected is not None
    assert rejected["agent_id"] == "verify-decompose"
    assert "verifier_pack_incomplete" in rejected["diagnostic_codes"]



def test_native_verifier_spawn_rejects_empty_prompt_as_prompt_empty(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    lifecycle = SubagentLifecycle(paths)

    with pytest.raises(TransitionError, match="prompt_empty"):
        lifecycle.guard_native_spawn("verify-decompose", "")

    rejected = engine.store.latest_event("managed_child_spawn_rejected")
    assert rejected is not None
    assert "prompt_empty" in rejected["diagnostic_codes"]
    assert "verifier_pack_incomplete" in rejected["diagnostic_codes"]


def test_denied_spawn_correction_includes_gate_close_contract() -> None:
    from loop.kernel.repair_policy import denied_spawn_pre_kernel_correction, gate_spawn_ritual_block

    ritual = gate_spawn_ritual_block(agent_id="verify-implement")
    assert "GATE CLOSE CONTRACT (HARD, one life)" in ritual
    assert "checklist-ref" in ritual
    correction = denied_spawn_pre_kernel_correction(
        denial_message="managed child spawn denied: prompt_empty; rebuild the canonical verifier pack",
        expected_agent="verify-implement",
    )
    assert "GATE CLOSE CONTRACT" in correction
    assert "same step life" in correction
    assert "prompt_empty" in correction
    assert "FORBIDDEN now: open-ended product/porting work" in correction


def test_managed_child_spawn_rejected_recovery_includes_close_contract(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "managed_child_spawn_rejected",
            "agent_id": "verify-implement",
            "expected_agent_id": "verify-implement",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "diagnostic_codes": ["managed_child_spawn_rejected", "prompt_empty"],
            "errors": [
                "managed child spawn denied: prompt_empty; rebuild the canonical verifier pack"
            ],
        }
    )
    recovery = _gate_recovery_prompt(cursor, engine)
    assert "GATE CLOSE CONTRACT" in recovery
    assert "next_action: spawn verify-implement now" in recovery
    assert "FORBIDDEN wait for user" in recovery


def test_active_context_handoff_embeds_close_contract_after_spawn_reject(tmp_path: Path) -> None:
    from loop.kernel.engine import _PHASE_GATE_AGENTS

    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "managed_child_spawn_rejected",
            "agent_id": "verify-decompose",
            "expected_agent_id": "verify-decompose",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "diagnostic_codes": ["managed_child_spawn_rejected", "prompt_empty"],
            "errors": ["managed child spawn denied: prompt_empty"],
        }
    )
    body = engine._render_body(cursor)
    assert cursor.phase in _PHASE_GATE_AGENTS
    assert "GATE CLOSE CONTRACT" in body
    assert "last_gate_event: managed_child_spawn_rejected" in body
    assert "next_action: spawn verify-decompose under GATE CLOSE CONTRACT now" in body


def test_native_verifier_spawn_accepts_annotated_allow_read_heading(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    prompt = _gate_protocol(cursor, tmp_path, "verify-decompose", engine=engine)
    prompt = prompt.replace(
        "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
        checklist_prompt_block(
            tmp_path,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            agent_id="verify-decompose",
            kind=cursor.kind,
        ),
    )
    prompt = prompt.replace(
        "ALLOW READ:", "ALLOW READ (bounded, repo-relative):", 1
    )

    lifecycle.guard_native_spawn("verify-decompose", prompt)
    malformed = prompt.replace(
        "ALLOW READ (bounded, repo-relative):", "ALLOW READ — full repo:", 1
    )
    with pytest.raises(TransitionError, match="allow_read_missing"):
        lifecycle.guard_native_spawn("verify-decompose", malformed)


def test_rejected_qa_repair_forces_gate_repair_child(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.record_event(
        {
            "event": "repair_result_rejected",
            "agent_id": "gate-repair",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "diagnostic_codes": ["qa_repair_not_verified"],
            "errors": ["runtime_evidence_type_missing"],
        }
    )

    lifecycle = SubagentLifecycle(paths)
    with pytest.raises(TransitionError, match="expected agent_type=gate-repair"):
        lifecycle.start_context(
            {
                "cwd": str(tmp_path),
                "agent_type": "context-sync",
                "prompt": "agent_type=context-sync",
            }
        )

    repair_context = lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "prompt": "agent_type=gate-repair\nBLOCKERS:\n- runtime_evidence_type_missing",
        }
    )
    assert repair_context is not None


def test_decompose_finish_cannot_bypass_verify_decompose_verdict(tmp_path: Path) -> None:
    paths, engine = _start_decompose_gate_project(tmp_path)
    with pytest.raises(TransitionError, match="accepted verify-decompose PASS"):
        engine.finish(step_id="DECOMPOSE")

    after = engine.store.read()
    assert after is not None and after.phase == "DECOMPOSE"


def test_verify_decompose_fail_keeps_decompose_open_for_repair(tmp_path: Path) -> None:
    paths, engine = _start_decompose_gate_project(tmp_path)
    cursor = engine.store.read()
    assert cursor is not None
    lifecycle = SubagentLifecycle(paths)

    fail = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-decompose",
            "last_assistant_message": _verdict_message(
                cursor,
                agent_id="verify-decompose",
                verdict="FAIL",

            ),
        }
    )

    assert fail.ok
    assert fail.transition["event"] == "verdict_recorded"
    assert fail.transition["phase"] == "DECOMPOSE"
    after = engine.store.read()
    assert after is not None
    assert after.phase == "DECOMPOSE"
    assert after.status == CursorStatus.ACTIVE


def test_decompose_finish_hands_off_without_analyze_artifact(tmp_path: Path) -> None:
    _paths, engine = _start_decompose_gate_project(tmp_path, epic_id="E2")
    transition = _finish_via_gate(engine)
    assert transition.phase == "IMPLEMENT"
    assert transition.step_id == "s01"



def test_decompose_finish_rejects_incomplete_tree(tmp_path: Path) -> None:
    write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# Plan: E2\n")
    paths = LoopPaths(project=tmp_path, hub=tmp_path / "hub")
    engine = LoopEngine(paths)
    engine.start("E2")
    write(
        tmp_path / "memory-bank/app/plan/E2/yaml/decompose-index.yaml",
        """
schema: epic-decompose-index/v1
plan_id: E2
steps:
  - id: s01
    file: s01.yaml
    title: s01
    next_phase: APP IMPLEMENT
    status: pending
""",
    )

    with pytest.raises(TransitionError, match="cannot accept verify-decompose PASS: invalid decompose tree"):
        _finish_via_gate(engine)

    assert engine.store.read().phase == "DECOMPOSE"


def test_decompose_finish_rejects_false_completed_status(tmp_path: Path) -> None:
    write(tmp_path / "memory-bank/app/plan/E-FALSE/md/plan.md", "# Plan: E-FALSE\n")
    paths = LoopPaths(project=tmp_path, hub=tmp_path / "hub")
    engine = LoopEngine(paths)
    engine.start("E-FALSE")
    write(
        tmp_path / "memory-bank/app/plan/E-FALSE/yaml/decompose-index.yaml",
        """
schema: epic-decompose-index/v1
plan_id: E-FALSE
steps:
  - id: s01
    file: s01.yaml
    title: s01
    next_phase: APP IMPLEMENT
    status: completed
""",
    )
    write(
        tmp_path / "memory-bank/app/plan/E-FALSE/yaml/steps/s01.yaml",
        _minimal_decompose_shard(step_id="s01", plan_id="E-FALSE", verify_line="true"),
    )

    with pytest.raises(TransitionError, match="completed prefix"):
        _finish_via_gate(engine)

    assert engine.store.read().phase == "DECOMPOSE"


def test_decompose_does_not_skip_to_qa_without_implement_artifacts(tmp_path: Path) -> None:
    """Hole regression: false completed in index must not skip to QA without implement evidence."""
    paths = seed_project(tmp_path)
    write(
        tmp_path / "memory-bank/app/plan/E1/yaml/decompose-index.yaml",
        """schema: epic-decompose-index/v1
epic_id: E1
plan_id: E1
steps:
  - id: s01
    file: s01-one.yaml
    title: s01
    next_phase: APP IMPLEMENT
    status: completed
  - id: s02
    file: s02-two.yaml
    title: s02
    next_phase: APP IMPLEMENT
    status: completed
""",
    )
    engine = LoopEngine(paths)
    engine.start("E1")
    # Without implement evidence, cannot reach QA
    from loop.kernel.index import load_queue, queue_ready_for_qa
    queue = load_queue(tmp_path, "app", "E1")
    ready, reason = queue_ready_for_qa(tmp_path, queue)
    assert ready is False
    assert "implement incomplete" in reason



def test_phase_after_queue_rejects_qa_without_implement_artifacts(tmp_path: Path) -> None:
    from loop.kernel.index import Queue, Step, queue_ready_for_qa

    queue = Queue(
        path=tmp_path / "decompose-index.yaml",
        role="app",
        epic_id="E-NOIMP",
        steps=(
            Step(step_id="s01", status="completed", title="s01", shard="s01.yaml"),
        ),
    )
    ready, reason = queue_ready_for_qa(tmp_path, queue)
    assert ready is False
    assert "implement incomplete before QA" in reason


def test_repair_yaml_double_quoted_escapes_doubles_unknown() -> None:
    raw = 'verify:\n  - "timeout -k 10s 300s rg \\\\.token path"\n'
    # already valid \\. — no change
    fixed, count = repair_yaml_double_quoted_escapes(raw)
    assert count == 0 and fixed == raw

    bad = 'verify:\n  - "timeout -k 10s 300s rg \\.token path"\n'
    fixed, count = repair_yaml_double_quoted_escapes(bad)
    assert count == 1
    assert r"\\." in fixed or "\\\\." in fixed
    import yaml

    payload = yaml.safe_load(fixed)
    assert payload["verify"][0].endswith("rg \\.token path")


def test_load_yaml_mapping_rewrites_invalid_double_quoted_escapes(tmp_path: Path) -> None:
    path = tmp_path / "shard.yaml"
    path.write_text(
        'schema: epic-decompose/v1\nverify:\n  - "rg \\.css design-system/"\n',
        encoding="utf-8",
    )
    payload = _load_yaml_mapping(path)
    assert payload["verify"][0] == "rg \\.css design-system/"
    assert r"\\." in path.read_text(encoding="utf-8") or "\\\\." in path.read_text(encoding="utf-8")


def test_phase_payload_repairs_invalid_double_quoted_escapes(tmp_path: Path) -> None:
    path = tmp_path / "qa.yaml"
    path.write_text(
        'schema: epic-qa/v1\ncommand: "rg -n \'Field\\(gt=0\\)\' backend/"\n',
        encoding="utf-8",
    )

    payload = phase_payload(path)

    assert payload == {
        "schema": "epic-qa/v1",
        "command": r"rg -n 'Field\(gt=0\)' backend/",
    }
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == payload


def test_load_step_decompose_repairs_invalid_yaml_instead_of_dropping_shard(
    tmp_path: Path,
) -> None:
    shard = tmp_path / "steps" / "s01.yaml"
    shard.parent.mkdir()
    shard.write_text(
        'schema: epic-decompose/v1\nverify:\n  - "rg \\.token backend/"\n',
        encoding="utf-8",
    )
    queue = Queue(
        path=tmp_path / "decompose-index.yaml",
        role="app",
        epic_id="E1",
        steps=(Step(step_id="s01", status="pending", title="s01", shard="s01.yaml"),),
    )

    payload = load_step_decompose(tmp_path, queue, queue.steps[0])

    assert payload["verify"] == [r"rg \.token backend/"]
    assert yaml.safe_load(shard.read_text(encoding="utf-8")) == payload


def _minimal_decompose_shard(*, step_id: str, plan_id: str, verify_line: str) -> str:
    return f"""
schema: epic-decompose/v1
role: app
step_id: {step_id}
plan_id: {plan_id}
title: {step_id}
next_phase: APP IMPLEMENT
goal: outcome
plan_contract:
  fr_ids: []
  ac_ids: [AC-001]
  nouns: [decompose gate]
  layout_paths: [implementation/app.txt]
  ac_quotes: ["AC-001: decompose gate"]
  plan_jumps: []
context:
  consumes: []
  produces:
    - path: implementation/app.txt
      reason: decompose gate
files:
  - implementation/app.txt
as_built: []
delta: []
deletes: []
out_of_scope: []
skills:
  impl: [test]
checkpoints:
  - id: cp1
    criterion: decompose gate is executable
    verify: {verify_line}
verify:
  - {verify_line}
tdd: [red, green]
"""


def test_normalize_tdd_bool_to_list(tmp_path: Path) -> None:
    path = tmp_path / "s01.yaml"
    path.write_text(
        "schema: epic-decompose/v1\ntdd: true\nverify:\n  - ok\n",
        encoding="utf-8",
    )
    payload = normalize_decompose_list_fields(path, _load_yaml_mapping(path))
    assert payload["tdd"] == []
    assert "tdd: []" in path.read_text(encoding="utf-8")
    assert "tdd: true" not in path.read_text(encoding="utf-8")


def test_validate_decompose_tree_repairs_escapes_and_purges_orphans(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/plan/E-Y/md/plan.md",
        "# Plan\n\n- **AC-001:** decompose gate.\n",
    )
    write(
        tmp_path / "memory-bank/app/plan/E-Y/yaml/decompose-index.yaml",
        """
schema: epic-decompose-index/v1
plan_id: E-Y
requirements_coverage:
  - id: AC-001
    step: s01
steps:
  - id: s01
    file: s01.yaml
    title: s01
    next_phase: APP IMPLEMENT
    status: pending
""",
    )
    steps = tmp_path / "memory-bank/app/plan/E-Y/yaml/steps"
    write(
        steps / "s01.yaml",
        _minimal_decompose_shard(
            step_id="s01",
            plan_id="E-Y",
            verify_line='"timeout -k 10s 300s rg \\.token path"',
        ),
    )
    write(steps / "s01-orphan.yaml", "schema: epic-decompose/v1\nstep_id: orphan\n")

    queue = validate_decompose_tree(tmp_path, "app", "E-Y")
    assert queue.steps[0].step_id == "s01"
    assert not (steps / "s01-orphan.yaml").exists()
    text = (steps / "s01.yaml").read_text(encoding="utf-8")
    assert "rg" in text
    import yaml

    assert yaml.safe_load(text)["verify"][0].endswith("rg \\.token path")


def test_loop_decompose_promotion_does_not_depend_on_legacy_analyze_artifact(tmp_path: Path) -> None:
    _paths, engine = _start_decompose_gate_project(tmp_path, epic_id="E3")
    assert engine.start("E3").phase == "DECOMPOSE"
    transition = _finish_via_gate(engine)
    assert transition.phase == "IMPLEMENT"
    assert transition.step_id == "s01"


def test_implement_artifact_path_has_no_duplicate_epic_prefix(tmp_path: Path) -> None:
    step = Step("s01", "pending", "wire", "s01-wire.yaml")

    assert implement_path(tmp_path, "app", "E5-mode-a", step) == (
        tmp_path / "memory-bank/app/implement/E5-mode-a/s01-wire.yaml"
    )


def test_lifecycle_has_one_transition_path(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    assert engine.store.read().phase == "QA"

    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    with pytest.raises(TransitionError, match="bugfix_queue_missing"):
        _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
items:
  - id: BF-001
    status: open
""",
    )
    _finish_via_gate(engine)
    assert engine.store.read().phase == "BUGFIX"

    write(tmp_path / "memory-bank/app/bugfix/E1/bugfix-20260921-fix.md", "# root cause and fix\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
verification:
  status: pass
  command: bin/pytest -q
  last_run_at: 2026-09-21T00:00:00Z
  evidence: 1 passed
items:
  - id: BF-001
    status: done
    done_at: 2026-09-21T00:00:00Z
    evidence: bin/pytest -q --tb=line — 1 passed
""",
    )
    _finish_via_gate(engine)
    assert engine.store.read().phase == "QA"

    duplicate = _finish_via_gate(engine)
    assert duplicate.event == "verdict_duplicate"
    with pytest.raises(TransitionError, match="qa_new_artifact_required"):
        _finish_via_gate(engine, recorded_at="2026-09-21T00:00:01+00:00")
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    qa_pass = _finish_via_gate(engine, recorded_at="2026-09-21T00:00:02+00:00")
    assert qa_pass.phase == "QA"
    assert qa_pass.metadata["context_sync_required"] is True
    _seed_context_sync(tmp_path)
    cursor = engine.store.read()
    assert cursor is not None
    sync = engine.complete_context_sync(
        _sync_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="context-sync",
            epic_id=cursor.epic_id,
            status="done",
            sync_path="memory-bank/app/context-sync/E1/sync-20260921-e1.md",
            session_id=cursor.session_id,
            recorded_at="2026-09-21T00:01:00+00:00",
        )
    )
    assert sync.event == "context_sync_completed"
    assert engine.store.read().status == CursorStatus.COMPLETE


def test_stale_qa_fail_after_bugfix_cannot_bounce_even_if_queue_reopened(tmp_path: Path) -> None:
    """After BUGFIX→QA, same-path or same-digest qa cannot re-enter BUGFIX.

    Real re-QA may still route to BUGFIX only when a NEW qa-*.yaml file is written.
    """
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)

    fail_yaml = tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml"
    write(fail_yaml, "schema: epic-qa/v1\nqa_result: fail\nblockers:\n  - old_blocker | a.py | first\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
items:
  - id: BF-001
    status: open
""",
    )
    assert engine.finish(step_id="QA").phase == "BUGFIX"

    write(tmp_path / "memory-bank/app/bugfix/E1/bugfix-20260921-fix.md", "# root cause and fix\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
verification:
  status: pass
  command: bin/pytest -q
  last_run_at: 2026-09-21T00:00:00Z
  evidence: 1 passed
items:
  - id: BF-001
    status: done
    done_at: 2026-09-21T00:00:00Z
    evidence: bin/pytest -q --tb=line — 1 passed
""",
    )
    assert _finish_via_gate(engine).phase == "QA"

    # Agent mistakenly reopens queue under the same stale fail artifact.
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
items:
  - id: BF-001
    status: open
""",
    )
    with pytest.raises(TransitionError, match="qa_new_artifact_required"):
        engine.finish(step_id="QA")
    assert engine.store.read().phase == "QA"

    # Editing the baseline file in place (new content, same path) is still stale.
    write(
        fail_yaml,
        "schema: epic-qa/v1\nqa_result: fail\nblockers:\n  - edited_same_path | a.py | not a new file\n",
    )
    with pytest.raises(TransitionError, match="qa_new_artifact_required"):
        engine.finish(step_id="QA")
    assert engine.store.read().phase == "QA"

    # Fresh re-QA fail as a NEW file with open queue still routes to BUGFIX.
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-reqa-fail.yaml",
        "schema: epic-qa/v1\nqa_result: fail\nblockers:\n  - new_blocker | b.py | found on re-qa\n",
    )
    transition = engine.finish(step_id="QA")
    assert transition.event == "qa_failed"
    assert transition.phase == "BUGFIX"
    assert engine.store.read().phase == "BUGFIX"


def test_rewind_bugfix_to_qa_freezes_baseline_and_requires_new_qa_file(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)

    fail_yaml = tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml"
    write(fail_yaml, "schema: epic-qa/v1\nqa_result: fail\nblockers:\n  - old_blocker | a.py | first\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
items:
  - id: BF-001
    status: open
""",
    )
    assert engine.finish(step_id="QA").phase == "BUGFIX"

    transition = engine.rewind("QA", reason="operator re-qa after bugfix interrupt")
    assert transition.phase == "QA"
    assert transition.event == "rewind"

    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
items:
  - id: BF-001
    status: open
""",
    )
    with pytest.raises(TransitionError, match="qa_new_artifact_required"):
        engine.finish(step_id="QA")

    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-reqa.yaml",
        "schema: epic-qa/v1\nqa_result: fail\nblockers:\n  - reqa_blocker | c.py | from fresh run\n",
    )
    assert engine.finish(step_id="QA").phase == "BUGFIX"


def test_bugfix_gate_reconciles_rewritten_runtime_evidence_before_transition(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)

    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml",
        "schema: epic-qa/v1\nqa_result: fail\n",
    )
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-20260921-fix.md",
        "# Root cause\n\nThe runtime evidence path is refreshed safely.\n",
    )
    evidence_path = "docs/reports/compose-smoke.json"
    command = "bash scripts/infra/compose_smoke.sh"
    write(
        tmp_path / evidence_path,
        json.dumps(
            {
                "schema": "runtime-http-evidence/v1",
                "status": "pass",
                "live_evidence": True,
                "evidence_type": "runtime_http",
                "timestamp": "2026-09-21T00:05:00Z",
                "command": command,
                "exit_code": 0,
                "raw_http": "HTTP/1.1 200 OK",
                "observations": ["compose services healthy"],
            }
        ),
    )
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        f"""schema: epic-bugfix-queue/v1
epic_id: E1
verification:
  status: pending
  command: {command}
  last_run_at: '2026-09-21T00:00:00Z'
  evidence: compose smoke passed
  evidence_file: {evidence_path}
items:
  - id: BF-000
    status: done
    done_at: '2026-09-21T00:00:00Z'
    class: live_smoke
    verify: {command}
    evidence: prior compose smoke passed
    evidence_file: {evidence_path}
  - id: BF-001
    status: open
    class: live_smoke
    verify: {command}
    evidence: compose smoke pending
    evidence_file: {evidence_path}
""",
    )
    engine.finish(step_id="QA")
    assert engine.store.read().phase == "BUGFIX"

    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        f"""schema: epic-bugfix-queue/v1
epic_id: E1
verification:
  status: pass
  command: {command}
  last_run_at: '2026-09-21T00:00:00Z'
  evidence: compose smoke passed
  evidence_file: {evidence_path}
items:
  - id: BF-001
    status: done
    done_at: '2026-09-21T00:00:00Z'
    class: live_smoke
    verify: {command}
    evidence: compose smoke passed
    evidence_file: {evidence_path}
""",
    )

    with pytest.raises(TransitionError, match="runtime_evidence_anchor_mismatch"):
        _finish_via_gate(engine)

    queue_path = tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml"
    queue_payload = yaml.safe_load(queue_path.read_text(encoding="utf-8"))
    queue_payload["verification"]["last_run_at"] = "2026-09-21T00:05:00Z"
    queue_payload["items"][0]["done_at"] = "2026-09-21T00:05:00Z"
    queue_path.write_text(yaml.safe_dump(queue_payload, sort_keys=False), encoding="utf-8")

    transition = _finish_via_gate(engine)

    assert transition.phase == "QA"
    payload = phase_payload(tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml")
    assert payload is not None
    assert payload["verification"]["last_run_at"] == "2026-09-21T00:05:00Z"
    assert payload["items"][0]["done_at"] == "2026-09-21T00:05:00Z"
    with pytest.raises(TransitionError, match="BUGFIX already completed"):
        engine.finish(step_id="BUGFIX")


def test_qa_pass_cannot_cross_with_unverified_browser_claim(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-browser.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
checklist_sha256: sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
ac_plus: []
ac_minus: []
section_011: []
prior_blockers: []
test_plan: {catalog: .cursor/templates/qa/test-catalog.yaml, selected: [], not_applicable: [], not_run: []}
coverage_map: []
review: {status: skip, findings: []}
test_audit: {status: skip, findings: []}
browser: {status: n/a, journeys: [], artifacts: []}
retro: {status: done, defect_missed: none, redundant_gate: none, flaky_test: none, next_cycle_change: none}
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: backend passed
browser:
  status: pass
  journeys:
    - name: OAuth redirect
      status: pass
""",
    )

    with pytest.raises(TransitionError, match="qa_browser_evidence_required"):
        _finish_via_gate(engine)



def test_context_sync_finish_advances_roadmap_queue_to_next_epic(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    write(tmp_path / "memory-bank/app/plan/E1/md/plan.md", "# E1\n")
    write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# E2\n")
    write(
        tmp_path / "memory-bank/app/roadmap/queue.yaml",
        """version: roadmap-queue/v2
role: app
queue:
- id: T-E1
  epic_id: E1
  kind: feature
  plan: plan-E1.md
- id: T-E2
  epic_id: E2
  kind: feature
  plan: plan-E2.md
done: []
batches: {}
""",
    )
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    _seed_context_sync(tmp_path)
    qa_pass = _finish_via_gate(engine)
    assert qa_pass.phase == "QA"
    sync_path = "memory-bank/app/context-sync/E1/sync-20260921-e1-current.md"
    write(tmp_path / sync_path, "# Current context sync\n")
    cursor = engine.store.read()
    assert cursor is not None
    sync = engine.complete_context_sync(
        _sync_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="context-sync",
            epic_id=cursor.epic_id,
            status="done",
            sync_path=sync_path,
            session_id=cursor.session_id,
            recorded_at="2026-09-21T00:01:00+00:00",
        )
    )
    assert sync.event == "context_sync_completed"
    cursor = engine.store.read()
    assert cursor is not None
    assert cursor.status == CursorStatus.ACTIVE
    assert cursor.epic_id == "E2"
    assert cursor.phase == "DECOMPOSE"
    queue_doc = (tmp_path / "memory-bank/app/roadmap/queue.yaml").read_text(encoding="utf-8")
    assert "epic_id: E1" in queue_doc
    assert "done:" in queue_doc


def test_start_closed_epic_resolves_done_not_qa_after_roadmap_advance(tmp_path: Path) -> None:
    """Re-running --epic on a roadmap-done epic must not zombie-reopen QA."""
    paths = seed_project(tmp_path)
    write(tmp_path / "memory-bank/app/plan/E1/md/plan.md", "# E1\n")
    write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# E2\n")
    write(
        tmp_path / "memory-bank/app/roadmap/queue.yaml",
        """version: roadmap-queue/v2
role: app
queue:
- id: T-E1
  epic_id: E1
  kind: feature
  plan: plan-E1.md
- id: T-E2
  epic_id: E2
  kind: feature
  plan: plan-E2.md
done: []
batches: {}
""",
    )
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    _seed_context_sync(tmp_path)
    _finish_via_gate(engine)
    sync_path = "memory-bank/app/context-sync/E1/sync-20260921-e1-reopen.md"
    write(tmp_path / sync_path, "# Current context sync\n")
    cursor = engine.store.read()
    assert cursor is not None
    engine.complete_context_sync(
        _sync_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="context-sync",
            epic_id=cursor.epic_id,
            status="done",
            sync_path=sync_path,
            session_id=cursor.session_id,
            recorded_at="2026-09-21T00:02:00+00:00",
        )
    )
    cursor = engine.store.read()
    assert cursor is not None
    assert cursor.epic_id == "E2"
    engine.halt("user_interrupt")
    reopened = engine.start("E1")
    assert reopened.epic_id == "E1"
    assert reopened.phase == "DONE"
    assert reopened.status == CursorStatus.COMPLETE
    assert "already closed" in (engine.store.latest_event("start") or {}).get("reason", "")

    reqa = engine.reopen_after_post_acceptance_defect(
        "E1",
        reason="post-acceptance regression failure",
    )

    assert reqa.event == "reopen"
    assert reqa.phase == "QA"
    cursor = engine.store.read()
    assert cursor is not None
    assert cursor.epic_id == "E1"
    assert cursor.phase == "QA"
    queue_doc = yaml.safe_load((tmp_path / "memory-bank/app/roadmap/queue.yaml").read_text())
    assert queue_doc["queue"][0]["epic_id"] == "E1"
    assert not any(row.get("epic_id") == "E1" for row in queue_doc["done"])


def test_resume_zombie_qa_on_closed_epic_collapses_to_done(tmp_path: Path) -> None:
    """Halted QA cursor on an already-closed epic must resume as DONE, not re-QA."""
    paths = seed_project(tmp_path)
    write(tmp_path / "memory-bank/app/plan/E1/md/plan.md", "# E1\n")
    write(
        tmp_path / "memory-bank/app/roadmap/queue.yaml",
        """version: roadmap-queue/v2
role: app
queue: []
done:
- id: T-E1
  epic_id: E1
  kind: feature
  plan: plan-E1.md
batches: {}
""",
    )
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    write(tmp_path / "memory-bank/app/context-sync/E1/sync-20260921-closed.md", "# sync\n")
    engine = LoopEngine(paths)
    # Simulate zombie reopen: halted QA after a mistaken start of a closed epic.
    from loop.kernel.model import Cursor

    zombie = Cursor(
        epic_id="E1",
        role="app",
        kind="feature",
        session_id="session-zombieqa001",
        phase="QA",
        step_id="QA",
        status=CursorStatus.HALTED,
        phase_epoch=3,
        attempt=0,
    )
    paths.cursor.parent.mkdir(parents=True, exist_ok=True)
    paths.cursor.write_text(
        json.dumps(zombie.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    resumed = engine.start("E1")
    assert resumed.phase == "DONE"
    assert resumed.status == CursorStatus.COMPLETE
    assert "closed epic as DONE" in (engine.store.latest_event("resume") or {}).get("reason", "")


def test_phase_gate_agents_cover_all_machine_checked_modes() -> None:
    assert _phase_gate_agent("DECOMPOSE") == "verify-decompose"
    assert _phase_gate_agent("BUGFIX") == "verify-bugfix"
    assert _phase_gate_agent("QA") == "verify-qa"
    assert _phase_gate_agent("OBSOLETE") is None


def test_extract_json_fence_accepts_only_one_json_fence() -> None:
    tagged = (
        "notes\n"
        "```json\n"
        '{"schema":"loop-result/v1","kind":"gate","outcome":"pass","agent_id":"verify-qa",'
        '"step_id":"QA","session_id":"s1","epic_id":"E1","recorded_at":"2026-01-01T00:00:00Z","payload":{"blockers":[]}}\n'
        "```\n"
    )
    payload, codes = extract_json_fence(tagged)
    assert codes == ()
    assert payload is not None
    assert payload["outcome"] == "pass"

    schema_tagged = tagged.replace("```json", "```loop-result/v1")
    payload_schema, schema_codes = extract_json_fence(schema_tagged)
    assert schema_codes == ()
    assert payload_schema is not None
    assert payload_schema["schema"] == "loop-result/v1"

    mixed = (
        "```json\n{\"helper\": true}\n```\n"
        "```json\n"
        '{"schema":"loop-result/v1","kind":"gate","outcome":"pass","agent_id":"verify-qa",'
        '"step_id":"QA","session_id":"s1","epic_id":"E1","recorded_at":"2026-01-01T00:00:00Z","payload":{"blockers":[]}}\n'
        "```\n"
    )
    payload2, codes2 = extract_json_fence(mixed)
    assert payload2 is None
    assert codes2 == ("result_json_fence_multiple",)


def test_unknown_phase_is_rejected_without_implicit_remap() -> None:
    with pytest.raises(TransitionError, match="unsupported cursor phase"):
        LoopEngine._assert_live_phase("OBSOLETE")


def test_implement_prompt_exposes_workflow_defaults_and_boundaries(tmp_path: Path) -> None:
    """IMPLEMENT gets a useful starting context without prescribing every move."""
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    cursor = replace(cursor, phase="IMPLEMENT", step_id="s01")

    instruction = _phase_instruction(cursor, tmp_path)

    assert "Working model (see .cursor/rules/shared/agent-autonomy.mdc)" in instruction
    assert "Recommended starting context" in instruction
    assert ".cursor/rules/shared/_lean/implement-bootstrap.mdc" in instruction
    assert "memory-bank/activeContext.md" in instruction
    assert "IMPLEMENT PROGRESS RULE" in instruction
    assert "executes zero tests is red contract evidence" in instruction
    assert "fixture existence, string-content, or compile-only assertions" in instruction
    assert "next unverified command" in instruction
    assert "commands in listed order" in instruction
    assert "targeted test that calls a real production API" in instruction
    assert "More than two consecutive reasoning items" in instruction
    assert "write the required implement artifact and spawn the mandatory verifier" in instruction
    assert "allowlist, not a batch-read requirement" in instruction
    assert ".cursor/rules/app_developer/isolation_rules/_lean/implement.mdc" in instruction
    assert ".cursor/rules/shared/workflow-implement-scope-lock.mdc" in instruction
    assert "## Hot path" in instruction
    assert ".cursor/rules/app_developer/workflow-implement.mdc" in instruction
    assert "Start scoped, but expand search" in instruction
    assert "Full suite is normally QA-owned" in instruction
    assert f"memory-bank/{cursor.role}/implement/{cursor.epic_id}/" in instruction
    assert "without an implement- prefix" in instruction


def test_implement_prompt_requires_checkpoint_local_recovery_for_partial_work(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = replace(engine.start("E1"), phase="IMPLEMENT", step_id="s01")

    instruction = _phase_instruction(cursor, tmp_path)

    assert "RECOVERY CADENCE" in instruction
    assert "partial, uncommitted work" in instruction
    assert "later checkpoints" in instruction


def test_implement_retry_prompt_requires_direct_production_repair(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = replace(engine.start("E1"), phase="IMPLEMENT", step_id="s01", attempt=1)

    instruction = _phase_instruction(cursor, tmp_path)

    assert "RECOVERY DIRECTIVE" in instruction
    assert "Do not repeat broad architecture discovery" in instruction
    assert "patch a real production API and its contract test" in instruction
    assert "do not invoke implement-seed" in instruction
    assert "third diagnostic read or reasoning item" in instruction
    assert "never add or retain todo!/panic!/placeholder stubs" in instruction


def test_qa_prompt_requires_lean_workflow_bootstrap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"

    instruction = _phase_instruction(cursor, tmp_path, engine)

    assert "Working model (see .cursor/rules/shared/agent-autonomy.mdc)" in instruction
    assert "Recommended QA starting context" in instruction
    assert ".cursor/rules/app_developer/isolation_rules/_lean/qa.mdc" in instruction
    assert ".cursor/rules/app_developer/workflow-qa.mdc" in instruction
    assert "## Hot path" in instruction
    assert ".cursor/templates/qa/test-catalog.yaml" in instruction
    assert "role-core-contract.mdc" in instruction
    assert "Runtime self-sufficiency" in instruction
    assert "Start with the listed context" in instruction
    assert "runtime-bootstrap" in instruction
    rendered = engine._render_body(cursor)
    assert ".cursor/rules/app_developer/isolation_rules/_lean/qa.mdc — phase Gates" in rendered
    assert ".cursor/templates/qa/test-catalog.yaml — scope-driven QA catalog" in rendered


def test_qa_prompt_uses_canonical_harness_when_project_link_is_unavailable(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    write(tmp_path / ".dev-hub", str(paths.hub))
    qa_gate = paths.hub / "harness/cursor/rules/app_developer/isolation_rules/_lean/qa.mdc"
    qa_workflow = paths.hub / "harness/cursor/rules/app_developer/workflow-qa.mdc"
    role_core = paths.hub / "harness/cursor/rules/shared/role-core-contract.mdc"
    catalog = paths.hub / "harness/cursor/templates/qa/test-catalog.yaml"
    for path in (qa_gate, qa_workflow, role_core, catalog):
        write(path, "# canonical\n")

    cursor = LoopEngine(paths).start("E1")
    cursor = replace(cursor, role="app", phase="QA", step_id="QA")

    instruction = _phase_instruction(cursor, tmp_path)

    assert str(qa_gate) in instruction
    assert str(qa_workflow) in instruction
    assert str(role_core) in instruction
    assert str(catalog) in instruction


def test_qa_recovery_roadmap_replaces_normal_phase_roadmap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.record_event(
        {
            "event": "qa_gate_repair_required",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "reason": "runtime_evidence_command_mismatch",
        }
    )

    instruction = _phase_instruction(cursor, tmp_path, engine)

    assert "GATE CLOSE CONTRACT (continue this step" in instruction
    assert "agent_type=gate-repair" in instruction
    assert ".cursor/rules/app_developer/isolation_rules/_lean/qa.mdc" in instruction
    assert ".cursor/rules/app_developer/workflow-qa.mdc" in instruction
    assert "MANDATORY PHASE CONTEXT (read-only" in instruction
    assert "Read only the ## Hot path section" in instruction
    assert "Run APP QA for" not in instruction
    assert "This phase requires exactly one verify-qa" not in instruction


def test_app_qa_prompt_requires_app_lean_bootstrap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    cursor = replace(cursor, role="app", phase="QA", step_id="QA")
    instruction = _phase_instruction(cursor, tmp_path, engine)
    assert "Recommended QA starting context" in instruction
    assert ".cursor/rules/app_developer/isolation_rules/_lean/qa.mdc" in instruction
    assert ".cursor/rules/app_developer/workflow-qa.mdc" in instruction
    assert "suite_scope: app_lanes" in instruction
    assert "runtime-bootstrap" in instruction
    assert "RE-QA AFTER BUGFIX" in instruction
    assert "FORBIDDEN invent qa_live_smoke_not_pass" in instruction
    assert "dedicated regression test module" in instruction
    assert "THIS session" in instruction


def test_qa_retry_drops_stale_product_failure_recovery_when_evidence_is_now_valid(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261211-current.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: current backend evidence
""",
    )
    engine.record_event(
        {
            "event": "retry",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "details": {
                "recovery_event": {
                    "event": "qa_product_failure_required",
                    "reason": "runtime_evidence_not_live",
                }
            },
        }
    )

    instruction = _phase_instruction(cursor, tmp_path, engine)

    assert "QA PRODUCT-FAILURE RECOVERY" not in instruction
    assert "Recommended QA starting context" in instruction


def test_qa_load_now_prefers_bugfix_queue_and_marks_prior_qa_not_sot(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    cursor = replace(cursor, role="app", phase="QA", step_id="QA")
    queue_path = tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml"
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.write_text(
        "schema: epic-bugfix-queue/v1\nepic_id: E1\nrole: app\nstatus: closed\nitems: []\n",
        encoding="utf-8",
    )
    rendered = engine._render_body(cursor)
    assert "memory-bank/app/bugfix/E1/bugfix-queue.yaml — bugfix queue status + VERIFY evidence" in rendered
    assert "WRITE TARGET only for a NEW qa-*.yaml" in rendered
    assert "## done — do NOT load" in rendered
    assert "Prior memory-bank/app/qa/E1/qa-*.yaml" in rendered
    assert "leaves QA open for context-sync" in rendered
    assert "Do not create memory-bank/*/context-sync/" in rendered


def test_bugfix_prompt_requires_lean_workflow_bootstrap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    engine.rewind("BUGFIX")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "BUGFIX"
    instruction = _phase_instruction(cursor, tmp_path, engine)
    assert "Recommended BUGFIX starting context" in instruction
    assert ".cursor/rules/app_developer/isolation_rules/_lean/bugfix.mdc" in instruction
    assert ".cursor/rules/app_developer/workflow-bugfix.mdc" in instruction
    assert "workflow-implement-scope-lock.mdc" in instruction
    assert "Start with the queue and source QA artifact" in instruction
    assert "bugfix-fix" in instruction
    assert "ROOT-CAUSE OUTCOME" in instruction
    assert "runtime-bootstrap" in instruction
    assert "scope_expand_required" in instruction
    assert "Evidence reclassify" in instruction
    assert "harness_probe_required" in instruction
    assert "Budget exhausted" in instruction
    assert "NEED_HUMAN" in instruction
    assert "Queue coherence" in instruction
    assert "VERIFY ladder" in instruction
    assert "Anti-thrash" in instruction
    assert "atomically advances BUGFIX to re-QA" in instruction
    rendered = engine._render_body(cursor)
    assert ".cursor/rules/app_developer/isolation_rules/_lean/bugfix.mdc — phase Gates" in rendered
    assert "workflow-implement-scope-lock.mdc — Write/Delete allowlist" in rendered


def test_decompose_and_creative_prompts_require_lean_bootstrap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    decompose_cursor = replace(cursor, phase="DECOMPOSE", step_id="DECOMPOSE")
    decompose = _phase_instruction(decompose_cursor, tmp_path, engine)
    assert "Recommended DECOMPOSE starting context" in decompose
    assert ".cursor/rules/app_developer/isolation_rules/_lean/decompose.mdc" in decompose
    assert ".cursor/rules/app_developer/workflow-decompose.mdc" in decompose
    assert "decompose-skills-load.mdc" in decompose
    assert "Expand exploration when coverage requires it" in decompose
    creative_cursor = replace(cursor, phase="CREATIVE", step_id="s01")
    creative = _phase_instruction(creative_cursor, tmp_path, engine)
    assert "Recommended CREATIVE starting context" in creative
    assert ".cursor/rules/app_developer/isolation_rules/_lean/creative.mdc" in creative
    assert ".cursor/rules/app_developer/workflow-creative.mdc" in creative
    assert "Expand exploration when needed" in creative


def test_context_sync_prompt_requires_one_fenced_json_result(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    _finish_via_gate(engine)

    cursor = engine.store.read()
    assert cursor is not None
    instruction = _phase_instruction(cursor, tmp_path, engine)

    assert "exactly one fenced JSON object" in instruction
    assert "schema loop-result/v1" in instruction
    assert "no bare JSON" in instruction
    assert "do not call finish" in instruction
    assert f"GATE_IDENTITY session_id={cursor.session_id} epic_id=E1 step_id=QA" in instruction
    assert "Copy these exact GATE_IDENTITY values into the result envelope" in instruction


def test_gate_prompt_separates_parent_orchestration_from_verifier_contract(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    prompt = _gate_protocol(cursor, tmp_path, "verify-implement")

    assert f"GATE_IDENTITY session_id={cursor.session_id} epic_id=E1 step_id=s01" in prompt
    assert "ALLOW READ:" in prompt
    assert "loop-result/v1" in prompt
    assert "Copy GATE_IDENTITY into session_id/epic_id/step_id for every loop-result/v1 envelope" in prompt
    assert '"kind":"gate"' in prompt
    assert '"outcome":"pass|fail"' in prompt
    assert "`status`, `verdict`, `checks`" in prompt
    assert "FORBIDDEN to put session_id/epic_id/step_id keys in the repair fence" not in prompt
    assert "Kernel owns transitions" in prompt
    assert "GATE CLOSE CONTRACT" in prompt
    assert "Recovery protocol:" not in prompt
    assert "Parent operating defaults" not in prompt
    assert "runtime-bootstrap" not in prompt
    assert "gate-repair BLOCKERS" not in prompt
    assert "Wait for loop-result/v1, then respawn the same verifier once" not in prompt
    assert "PARENT_EVIDENCE_ID=" not in prompt
    assert "gate-repair emits" not in prompt
    assert "pre-emit" not in prompt
    assert "emit_exactly" not in prompt
    assert "T-004-mode-a-live-ready-analyze-verify" not in prompt
    assert "After an accepted FAIL/BLOCKED" in _phase_instruction(replace(cursor, phase="QA", step_id="QA"), tmp_path, engine)
    engine.rewind("DECOMPOSE")
    decompose_cursor = engine.store.read()
    assert decompose_cursor is not None
    decompose_prompt = _gate_protocol(decompose_cursor, tmp_path, "verify-decompose")
    assert "Read yaml/decompose-index.yaml first" in decompose_prompt
    assert "structural and semantic" in decompose_prompt
    assert "accepted pass outcome is the complete DECOMPOSE gate" in decompose_prompt
    assert "FINDINGS:" not in decompose_prompt
    assert "separate analysis artifact" in decompose_prompt
    assert f"GATE_IDENTITY session_id={decompose_cursor.session_id} epic_id=E1 step_id=DECOMPOSE" in decompose_prompt


def test_verify_qa_prompt_injects_frozen_checklist_and_suite(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    engine.rewind("QA")
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: fail
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
lanes:
  - id: backend
    required: true
    status: fail
    command: bin/pytest -q --tb=line
    evidence: qa-evidence.json
checklist_sha256: abc123
test_plan:
  catalog: .cursor/templates/qa/test-catalog.yaml
  mode: full
  scope_signals: [backend, api]
  selected:
    - id: contract_acceptance
      name: Contract and acceptance criteria tests
      status: pass
      evidence: qa-evidence.json
  not_applicable: []
  not_run: []
suite:
  - 'bin/pytest -q --tb=line (10 passed)'
ac_plus:
  - 'pipeline works'
ac_minus:
  - 'no fallback'
section_011:
  - 'no orphan refs'
""",
    )
    cursor = engine.store.read()
    assert cursor is not None
    prompt = _gate_protocol(cursor, tmp_path, "verify-qa")

    assert "suite_scope: app_lanes" in prompt
    assert "Suite results:" in prompt
    assert "CHECKLIST_REF: obtain immediately before spawn" in prompt
    assert "checklist-ref --project" in prompt
    assert "## Frozen QA checklist" not in prompt
    assert "pipeline works" not in prompt
    assert "no fallback" not in prompt
    assert "contract_acceptance" not in prompt
    assert "qa-evidence.json" in prompt


def test_app_qa_prompt_defaults_to_app_lanes(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-app.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
verify_scope: full
""",
    )

    class AppCursor:
        role = "app"
        epic_id = "E1"

    lines, _paths = _qa_gate_context(tmp_path, AppCursor())

    assert lines[0] == "suite_scope: app_lanes"


def test_reqa_parent_prompt_never_offers_bugfix_baseline_to_verifier(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    engine.rewind("QA")
    old_qa = tmp_path / "memory-bank/app/qa/E1/qa-20260921-before-bugfix.yaml"
    write(
        old_qa,
        "schema: app-qa/v1\nrole: app\nepic_id: E1\nqa_result: pass\nsuite_scope: app_lanes\n",
    )
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        "schema: epic-bugfix-queue/v1\nepic_id: E1\nrole: app\nstatus: closed\nitems: []\n",
    )
    cursor = engine.store.read()
    assert cursor is not None

    prompt = _gate_protocol(cursor, tmp_path, "verify-qa", engine=engine)

    assert "RE-QA bootstrap only" in prompt
    assert "CHECKLIST_REF: PENDING" in prompt
    assert old_qa.name not in prompt
    assert "First run the fresh lanes and write ONE new qa-*.yaml" in prompt
    assert ".cursor/templates/qa/test-catalog.yaml" in prompt


def test_app_qa_prompt_serializes_lanes_and_typed_lane_evidence(tmp_path: Path) -> None:
    evidence_path = tmp_path / "memory-bank/app/qa/E1/evidence/wire.json"
    write(evidence_path, '{"schema":"wire/v1","status":"pass"}\n')
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-app.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
suite_scope: app_lanes
lanes:
  - id: backend
    required: true
    status: pass
    command: ./bin/pytest -q
    evidence: backend output
  - id: wire_journey
    required: true
    status: pass
    command: run wire journey
    evidence:
      evidence_file: memory-bank/app/qa/E1/evidence/wire.json
      status: pass
""",
    )

    class AppCursor:
        role = "app"
        epic_id = "E1"

    lines, paths = _qa_gate_context(tmp_path, AppCursor())

    assert any("lane=backend" in line and "status=pass" in line for line in lines)
    assert any("lane=wire_journey" in line and "wire.json" in line for line in lines)
    assert evidence_path in paths
    assert not any("exact suite command" in line for line in lines)


def test_qa_gate_context_ignores_bugfix_baseline_artifact(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml",
        """schema: app-qa/v1
role: app
qa_result: fail
suite_scope: app_lanes
browser:
  status: n/a
  last_run_at: 2026-09-21T00:00:00Z
  notes: stale baseline must not enter the prompt
""",
    )

    class AppCursor:
        role = "app"
        epic_id = "E1"
        phase = "QA"

    lines, paths = _qa_gate_context(tmp_path, AppCursor(), ignore_prior_artifact=True)

    assert paths == []
    assert any("BUGFIX baseline" in line for line in lines)
    assert not any("stale baseline must not enter the prompt" in line for line in lines)
    assert not any("2026-09-21" in line for line in lines)


def test_qa_prior_artifact_is_stale_baseline_after_bugfix(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)

    fail_yaml = tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml"
    write(fail_yaml, "schema: epic-qa/v1\nqa_result: fail\nblockers:\n  - old_blocker | a.py | first\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
items:
  - id: BF-001
    status: open
""",
    )
    assert engine.finish(step_id="QA").phase == "BUGFIX"

    write(tmp_path / "memory-bank/app/bugfix/E1/bugfix-20260921-fix.md", "# root cause and fix\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
verification:
  status: pass
  command: bin/pytest -q
  last_run_at: 2026-09-21T00:00:00Z
  evidence: 1 passed
items:
  - id: BF-001
    status: done
    done_at: 2026-09-21T00:00:00Z
    evidence: bin/pytest -q --tb=line — 1 passed
""",
    )
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None
    assert cursor.phase == "QA"
    assert engine.qa_prior_artifact_is_stale_baseline(cursor) is True

    prompt = _gate_protocol(cursor, tmp_path, "verify-qa", engine=engine)
    assert "BUGFIX baseline" in prompt
    assert "old_blocker" not in prompt

    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-reqa.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    cursor = engine.store.read()
    assert engine.qa_prior_artifact_is_stale_baseline(cursor) is False


def test_app_qa_prompt_marks_explicit_full_scope_invalid(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-app.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
suite_scope: full
""",
    )

    class AppCursor:
        role = "app"
        epic_id = "E1"

    lines, _paths = _qa_gate_context(tmp_path, AppCursor())

    assert lines[0] == "suite_scope: full"
    assert "APP QA contract: suite_scope must be app_lanes; explicit full is invalid." in lines


def test_context_sync_prompt_contains_required_parent_pack_sections(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
suite_scope: app_lanes
""",
    )

    class AppCursor:
        role = "app"
        epic_id = "E1"
        phase = "QA"
        session_id = "session-E1-sync"
        step_id = "QA"

    class PendingEngine:
        @staticmethod
        def qa_context_sync_pending(cursor) -> bool:
            return True

    instruction = _phase_instruction(AppCursor(), tmp_path, PendingEngine())

    assert "EPIC_ID: E1" in instruction
    assert "ROLE: app" in instruction
    assert "QA:" in instruction
    assert "DELTA:" in instruction
    assert "EVIDENCE:" in instruction
    assert "ALLOW WRITE:" in instruction
    assert "memory-bank/app/qa/E1/qa-20260921-pass.yaml" in instruction
    assert "GATE_IDENTITY session_id=session-E1-sync epic_id=E1 step_id=QA" in instruction
    assert "replace the DELTA/ALLOW WRITE placeholders" in instruction


def test_verify_bugfix_prompt_packs_contract_paths_under_limit(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    engine.rewind("BUGFIX")
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml",
        "schema: epic-qa/v1\nqa_result: fail\n",
    )
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-20260921-fix.md",
        "# BUGFIX\n\nAC+: fixed.\nAC−: regression covered.\n",
    )
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
source_qa: memory-bank/app/qa/E1/qa-20260921-fail.yaml
items:
  - id: BF-001
    status: open
    targets:
      - backend/core/settings.py
      - backend/tests/core/test_settings.py
""",
    )
    write(tmp_path / "backend/core/settings.py", "value = 1\n")
    write(tmp_path / "backend/tests/core/test_settings.py", "def test_settings(): pass\n")

    cursor = engine.store.read()
    assert cursor is not None
    packed, report_ready = _bugfix_gate_paths(tmp_path, "app", "E1")
    prompt = _gate_protocol(cursor, tmp_path, "verify-bugfix")

    assert report_ready
    assert len(packed) <= 10
    assert "memory-bank/app/bugfix/E1/bugfix-queue.yaml" in prompt
    assert "memory-bank/app/bugfix/E1/bugfix-20260921-fix.md" in prompt
    assert "memory-bank/app/qa/E1/qa-20260921-fail.yaml" in prompt
    assert "backend/core/settings.py" in prompt
    assert "memory-bank/app/plan/E1" not in prompt
    phase_prompt = _phase_instruction(cursor, tmp_path, engine)
    assert "atomically advances BUGFIX to re-QA" in phase_prompt
    assert "do not call finish again for BUGFIX" in phase_prompt
    assert "Child PASS is not finish" not in phase_prompt


def test_qa_fail_verdict_routes_to_bugfix_atomically(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    transition = engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-qa",
            verdict="FAIL",
            step_id="QA",
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-09-21T00:00:00+00:00",
            blockers=_fail_blockers(),
        ),
        expected_agent_id="verify-qa",
    )

    assert transition.event == "qa_failed"
    assert transition.phase == "BUGFIX"
    assert engine.store.read().phase == "BUGFIX"


def test_qa_failure_route_requires_one_queue_item_per_verify_qa_blocker(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml",
        "schema: epic-qa/v1\nqa_result: fail\n",
    )
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-qa",
            "verdict": "FAIL",
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "step_id": cursor.step_id,
            "verdict_phase_epoch": cursor.phase_epoch,
            "blockers": [
                "bf1 | memory-bank/app/plan/E1/ | one",
                "bf2 | memory-bank/app/plan/E1/ | two",
                "bf3 | memory-bank/app/plan/E1/ | three",
            ],
        }
    )
    ready, reason = engine._qa_failure_route_reason(cursor)
    assert not ready
    assert "bugfix_queue_blockers_incomplete" in reason
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
  - id: BF-002
    status: open
  - id: BF-003
    status: open
""",
    )
    ready, reason = engine._qa_failure_route_reason(cursor)
    assert ready
    assert reason == "qa_failure_route_ready"


def test_qa_finish_rejects_wire_blocked_when_appetite_defers_live_wire(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    write(
        tmp_path / "memory-bank/app/plan/E1/yaml/decompose-index.yaml",
        """schema: epic-decompose-index/v1
epic_id: E1
plan_id: E1
appetite:
  cut_list:
    - owner cut 2026-12-13 — live peer wire_journey deferred; fixture-only AC
requirements_coverage:
  - id: AC-001
    step: s01
effort_probe:
  independent_outcomes: [s01]
steps:
  - id: s01
    file: s01-one.yaml
    title: s01
    next_phase: APP IMPLEMENT
    status: pending
  - id: s02
    file: s02-two.yaml
    title: s02
    next_phase: APP IMPLEMENT
    status: pending
""",
    )
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml",
        """schema: app-qa/v1
qa_result: fail
charter:
  surfaces_required: [wire_journey]
lanes:
  - id: wire_journey
    required: true
    status: blocked
""",
    )
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None
    ready, reason = engine._qa_failure_route_reason(cursor)
    assert not ready
    assert "qa_wire_blocked_conflicts_appetite_cut" in reason


def test_qa_blocked_verdict_routes_to_bugfix_atomically(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-blocked.yaml", "schema: epic-qa/v1\nqa_result: blocked\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    transition = engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-qa",
            verdict="BLOCKED",
            step_id="QA",
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-09-21T00:00:00+00:00",
            blockers=_fail_blockers(),
        ),
        expected_agent_id="verify-qa",
    )

    assert transition.event == "qa_failed"
    assert transition.phase == "BUGFIX"
    assert engine.store.read().phase == "BUGFIX"


def test_legacy_closed_bugfix_item_routes_to_qa_after_pass(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: closed
""",
    )
    # closed is terminal for intake? intake allows closed; finish QA fail needs open queue
    # Use open then done-closed path: QA fail with open → BUGFIX
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    transition = engine.finish(step_id="QA")
    assert transition.phase == "BUGFIX"



def test_qa_fail_finish_routes_from_artifacts_without_verdict_recorded(tmp_path: Path) -> None:
    """Codex may never persist verify-qa verdict_recorded; artifact SoT must still finish→BUGFIX."""
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    assert engine._qa_failure_ready(cursor)

    transition = engine.finish(step_id="QA")
    assert transition.event == "qa_failed"
    assert transition.phase == "BUGFIX"
    assert engine.store.read().phase == "BUGFIX"


def test_session_auto_finish_qa_fail_continues_into_bugfix(tmp_path: Path) -> None:
    """Route-ready QA fail must STATE_CHANGED so outer run() starts BUGFIX in-process."""
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    assert engine._qa_failure_ready(cursor)

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=1, backoff=0).run_step(
        "qa product fail already written",
        model="test",
        project=tmp_path,
        session_id=cursor.session_id,
    )
    assert run.outcome == SessionOutcome.STATE_CHANGED
    assert run.outcome != SessionOutcome.COMMITTED
    assert run.transition is not None
    assert run.transition.event == "qa_failed"
    assert run.transition.phase == "BUGFIX"
    after = engine.store.read()
    assert after is not None
    assert after.phase == "BUGFIX"
    assert after.status == CursorStatus.ACTIVE


def test_resume_reconciles_recorded_qa_fail_without_second_gate(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    verdict = _gate_result(
        schema=SCHEMA_LOOP_RESULT,
        agent_id="verify-qa",
        verdict="FAIL",
        step_id="QA",
        session_id=cursor.session_id,
        epic_id=cursor.epic_id,
        recorded_at="2026-09-21T00:00:00+00:00",
        blockers=_fail_blockers(),
    )
    engine.accept_verdict(verdict, expected_agent_id="verify-qa")
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    engine.halt("user_interrupt")

    resumed = engine.start("E1")
    assert resumed.phase == "BUGFIX"
    assert resumed.status == CursorStatus.ACTIVE


def test_resume_does_not_reconcile_qa_pass_after_new_artifact(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    qa_path = tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml"
    write(qa_path, "schema: epic-qa/v1\nqa_result: pass\nrevision: old\n")
    _finish_via_gate(engine)
    write(qa_path, "schema: epic-qa/v1\nqa_result: pass\nrevision: new\n")
    engine.halt("user_interrupt")

    resumed = engine.start("E1")
    assert resumed.phase == "QA"
    assert not engine.qa_context_sync_pending(resumed)


def test_gate_repair_result_is_validated_and_recorded(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    payload = _repair_payload(
        cursor,
        outcome="done",
        fixed_blockers=["B1"],
        remaining_blockers=[],
        recorded_at="2026-09-18T19:00:00+00:00",
    )
    message = chr(96) * 3 + "json\n" + json.dumps(payload) + "\n" + chr(96) * 3

    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "last_assistant_message": message,
        }
    )

    assert action.ok
    assert action.transition["metadata"]["repair_status"] == "done"
    assert '"event": "repair_recorded"' in paths.events.read_text(encoding="utf-8")
    assert engine.store.read().session_id == cursor.session_id


def test_gate_repair_done_with_remaining_blockers_is_not_recorded(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    message = (
        "```json\n"
        + json.dumps(
            _repair_payload(
                cursor,
                outcome="done",
                fixed_blockers=["B1"],
                remaining_blockers=["B2"],
                recorded_at="2026-09-18T19:00:00+00:00",
            )
        )
        + "\n```"
    )

    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "last_assistant_message": message,
        }
    )

    assert not action.ok
    assert action.diagnostic_codes == ("repair_done_with_remaining_blockers",)
    assert engine.store.latest_event("repair_recorded") is None
    assert engine.store.latest_event("repair_result_rejected") is not None


def test_prompt_incomplete_repair_result_cannot_repeat_identical_handoff(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-qa",
            verdict="BLOCKED",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-11-28T00:00:00Z",
            blockers=[
                "gate_repair:allow_sot_missing | memory-bank/plan/E1/ | "
                "Restore the listed ALLOW READ files.",
            ],
        ),
        expected_agent_id="verify-qa",
    )
    engine.record_event(
        {
            "event": "repair_recorded",
            "agent_id": "gate-repair",
            "phase": "QA",
            "step_id": "QA",
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "status": "fail",
            "fixed_blockers": [],
            "remaining_blockers": ["prompt_incomplete:blocker_row"],
        }
    )

    current = engine.store.read()
    assert current is not None
    recovery = _gate_recovery_prompt(current, engine)
    assert "FORBIDDEN: respawn gate-repair with the identical" in recovery
    assert "MACHINE-CANONICAL PATHS" in recovery
    assert "re-run the same verifier" in recovery
    assert "prompt_incomplete:blocker_row" in recovery
    route = resolve_recovery_route(engine, current)
    assert route is not None
    assert route.agent_id == "verify-qa"
    assert "malformed parent handoff" in route.reason


def test_qa_gate_close_handoff_stays_on_same_step(
    tmp_path: Path,
) -> None:
    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    class ExitOneRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 1, log_path)

    for runtime in (OkRuntime(), ExitOneRuntime()):
        paths = seed_project(tmp_path / f"case-{runtime.__class__.__name__}")
        engine = LoopEngine(paths)
        engine.start("E1")
        _finish_via_gate(engine)
        _finish_via_gate(engine)
        live = engine.store.read()
        assert live is not None and live.phase == "QA"
        engine.record_event(
            {
                "event": "qa_gate_repair_required",
                "agent_id": "verify-qa",
                "phase": live.phase,
                "step_id": live.step_id,
                "session_id": live.session_id,
                "epic_id": live.epic_id,
                "phase_epoch": live.phase_epoch,
                "reason": "runtime_evidence_command_mismatch",
                "diagnostic_codes": ["qa_gate_repair_required"],
                "errors": ["qa_pass_gate_invalid:runtime_evidence_command_mismatch"],
            }
        )
        run = SessionSupervisor(
            engine, runtime, timeout=1, max_attempts=3, backoff=0
        ).run_step("work", model="test", project=paths.project)
        assert run.outcome == SessionOutcome.SESSION_ROTATED, run.reason
        assert run.reason.startswith(
            "gate_close_continue:qa_gate_repair_required"
        )
        assert "finish_not_committed" not in run.reason
        assert "runtime_exit" not in run.reason
        retry = engine.store.latest_event("retry")
        assert retry is not None
        assert retry["details"]["gate_close_continue"] is True
        assert retry["details"]["recovery_agent"] == "gate-repair"
        assert retry["details"]["code"] == "qa_gate_repair_required"
        rotated = engine.store.read()
        assert rotated is not None
        assert rotated.phase == "QA"
        assert rotated.session_id == live.session_id
        recovery = _gate_recovery_prompt(rotated, engine)
        assert "gate-repair" in recovery


def test_gate_close_incomplete_repair_routes_same_verifier(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.record_event(
        {
            "event": "repair_recorded",
            "agent_id": "gate-repair",
            "phase": "QA",
            "step_id": "QA",
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "phase_epoch": cursor.phase_epoch,
            "status": "fail",
            "fixed_blockers": [],
            "remaining_blockers": ["prompt_incomplete:blocker_row"],
        }
    )

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=3, backoff=0).run_step(
        "work", model="test", project=tmp_path
    )

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert run.reason == "gate_close_continue:repair_prompt_incomplete"
    assert "finish_not_committed" not in run.reason
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["gate_close_continue"] is True
    assert retry["details"]["recovery_agent"] == "verify-qa"
    assert retry["details"]["trigger"] == "incomplete_repair_recorded"
    rotated = engine.store.read()
    assert rotated is not None
    assert rotated.phase == "QA"
    assert rotated.step_id == "QA"
    assert rotated.session_id == cursor.session_id
    route = resolve_recovery_route(engine, rotated)
    assert route is not None
    assert route.agent_id == "verify-qa"


def test_qa_gate_repair_done_is_rejected_until_qa_boundary_is_valid(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261128-pass.yaml",
        "schema: epic-qa/v1\nqa_result: pass\nbrowser:\n  status: pass\n",
    )
    message = (
        "```json\n"
        + json.dumps(
            _repair_payload(
                cursor,
                outcome="done",
                fixed_blockers=["qa_artifact_missing"],
                remaining_blockers=[],
                recorded_at="2026-11-28T09:00:00+00:00",
            )
        )
        + "\n```"
    )

    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "last_assistant_message": message,
        }
    )

    assert not action.ok
    assert action.diagnostic_codes == ("qa_repair_not_verified",)
    assert engine.store.latest_event("repair_recorded") is None


def test_gate_repair_rejects_unknown_wire_fields(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    payload = _repair_payload(
        cursor,
        outcome="done",
        fixed_blockers=["dynamic-module-import"],
        remaining_blockers=[],
        recorded_at="2026-10-17T20:00:00+00:00",
    )
    payload["verification"] = {"command": "python3 -m pytest tests/back/test_plane_probe.py -q"}
    message = chr(96) * 3 + "json\n" + json.dumps(payload) + "\n" + chr(96) * 3

    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "last_assistant_message": message,
        }
    )

    assert not action.ok
    assert "schema_extra_forbidden" in action.diagnostic_codes
    assert engine.store.latest_event("repair_recorded") is None


def test_stale_repair_after_session_rotate_is_ignored_not_exit2(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    old_session = cursor.session_id
    engine.retry("force_rotate")
    after = engine.store.read()
    assert after is not None
    assert after.session_id != old_session
    lifecycle = SubagentLifecycle(paths)
    payload = _repair_payload(
        after,
        outcome="done",
        fixed_blockers=["B1"],
        remaining_blockers=[],
        recorded_at="2026-09-18T19:00:00+00:00",
        parent_evidence_id=old_session,
    )
    message = chr(96) * 3 + "json\n" + json.dumps(payload) + "\n" + chr(96) * 3
    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "last_assistant_message": message,
        }
    )
    assert action.ok
    assert action.continue_session
    assert action.exit_code == 0
    assert "stale_repair_ignored" in action.reason
    events = paths.events.read_text(encoding="utf-8")
    assert "stale_repair_ignored" in events
    assert "repair_recorded" not in events


def test_stale_verdict_after_session_rotate_is_ignored_not_exit2(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    old_session = cursor.session_id
    engine.retry("force_rotate")
    after = engine.store.read()
    assert after is not None
    lifecycle = SubagentLifecycle(paths)
    payload = {
        "schema": SCHEMA_LOOP_RESULT,
        "agent_id": "verify-implement",
        "verdict": "FAIL",
        "step_id": "s01",
        "session_id": old_session,
        "epic_id": "E1",
        "recorded_at": "2026-09-18T19:00:00+00:00",
    }
    message = chr(96) * 3 + "json\n" + json.dumps(payload) + "\n" + chr(96) * 3
    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": message,
        }
    )
    assert action.ok
    assert action.continue_session
    assert action.exit_code == 0
    assert "stale_verdict_ignored" in action.reason
    events = paths.events.read_text(encoding="utf-8")
    assert "stale_verdict_ignored" in events
    assert '"verdict": "FAIL"' not in events or "verdict_recorded" not in events


def test_gate_repair_rejects_invented_parent_evidence_prompt_incomplete(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    payload = _repair_payload(
        cursor,
        outcome="fail",
        fixed_blockers=[],
        remaining_blockers=["prompt_incomplete:parent_evidence_id"],
        recorded_at="2026-09-18T19:00:00+00:00",
    )
    message = chr(96) * 3 + "json\n" + json.dumps(payload) + "\n" + chr(96) * 3

    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "last_assistant_message": message,
        }
    )

    assert not action.ok
    assert "repair_invented_prompt_incomplete" in action.diagnostic_codes
    assert "parent_evidence_id" in action.reason
    assert '"event": "repair_result_rejected"' in paths.events.read_text(encoding="utf-8")
    assert "repair_recorded" not in paths.events.read_text(encoding="utf-8")


def test_gate_repair_start_context_binds_parent_evidence_id(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    context = lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "prompt": "agent_type=gate-repair\nBLOCKERS:\n- x",
        }
    )
    assert context is not None
    assert f"PARENT_EVIDENCE_ID={cursor.session_id}" in context
    assert "payload contains parent_evidence_id" in context
    assert "FORBIDDEN remaining_blockers: prompt_incomplete:parent_evidence_id" in context
    assert "never a missing parent prompt section" in context
    assert "--schema loop-result/v1" not in context
    assert "do not call a validator" in context
    assert "kind: \"repair\"" in context
    assert "Copy GATE_IDENTITY into the loop-result/v1 envelope session_id, epic_id, and step_id" in context
    assert "Do NOT put session_id, epic_id, or step_id into the repair JSON fence" not in context


def test_repair_result_rejected_recovery_prompt_respawns_gate_repair(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "repair_result_rejected",
            "agent_id": "gate-repair",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "diagnostic_codes": ["schema_extra_forbidden"],
            "errors": ["Extra inputs are not permitted: session_id"],
        }
    )
    recovery = _gate_recovery_prompt(cursor, engine)
    assert "repair_result_rejected" in recovery
    assert "Respawn gate-repair" in recovery
    assert "finish_not_committed" in recovery
    assert "loop-result/v1" in recovery
    assert "FORBIDDEN legacy repair keys" in recovery
    assert "outcome=done|partial|fail (partial IS valid)" in recovery
    assert '"fixed_blockers":[],"remaining_blockers"' in recovery
    assert "Prefer OMITTING optional payload.repair entirely" in recovery
    assert "Do not invent payload keys such as blockers_resolved, files_changed, or verify" in recovery
    assert "A rejected fence is NOT accepted state" in recovery
    assert "schema_extra_forbidden" in recovery


def test_sunset_inventory_is_validated_persisted_and_does_not_advance(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    before = engine.store.read()
    assert before is not None
    lifecycle = SubagentLifecycle(paths)
    payload = {
        "schema": SCHEMA_SUNSET_INVENTORY,
        "boundary_id": "E1-s01",
        "new_sot": "loop/kernel/inventory.py",
        "forbidden_for_parent": ["design_suggestions"],
        "diagnostic_codes": [],
        "ok": True,
        "items": [
            {
                "kind": "A",
                "symbol": "OldParser",
                "path": "loop/old.py",
                "start_line": 10,
                "end_line": 12,
                "excerpt": "class OldParser:\n    pass\n",
                "mark": "REPLACE",
                "role": "legacy parser",
            }
        ],
    }
    message = chr(96) * 3 + "json\n" + json.dumps(payload) + "\n" + chr(96) * 3

    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "sunset-inventory",
            "last_assistant_message": message,
        }
    )

    assert action.ok
    assert action.transition["event"] == "inventory_recorded"
    assert action.transition["metadata"]["item_count"] == 1
    assert action.transition["metadata"]["ok"] is True
    after = engine.store.read()
    assert after is not None
    assert after.phase == before.phase
    assert after.step_id == before.step_id
    assert after.session_id == cursor.session_id
    assert '"event": "inventory_recorded"' in paths.events.read_text(encoding="utf-8")

    report = read_sunset_sidecar(paths, session_id=cursor.session_id, step_id=cursor.step_id)
    assert report is not None
    assert report.schema_id == SCHEMA_SUNSET_INVENTORY
    assert report.boundary_id == "E1-s01"
    assert report.ok is True
    assert len(report.items) == 1
    assert report.items[0].kind == "A"


def test_sunset_inventory_rejects_gate_verdict_schema(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    LoopEngine(paths).start("E1")
    lifecycle = SubagentLifecycle(paths)
    payload = {
        "schema": SCHEMA_LOOP_RESULT,
        "agent_id": "verify-implement",
        "verdict": "PASS",
        "step_id": "s01",
        "session_id": "sess",
        "epic_id": "E1",
        "recorded_at": "2026-09-18T19:00:00+00:00",
    }
    message = chr(96) * 3 + "json\n" + json.dumps(payload) + "\n" + chr(96) * 3
    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "sunset-inventory",
            "last_assistant_message": message,
        }
    )
    assert not action.ok
    assert action.exit_code == 2
    assert "loop-sunset-inventory/v1" in action.reason


def test_sunset_inventory_start_context_binds_schema_contract(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    context = lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "sunset-inventory",
            "prompt": "agent_type=sunset-inventory\nALLOW READ:\n- loop/old.py",
        }
    )
    assert context is not None
    assert f"session_id={cursor.session_id}" in context
    assert "loop-sunset-inventory/v1" in context
    assert "READ-ONLY inventory extraction" in context
    assert "Never spawn another agent" in context


def test_native_validator_accepts_sunset_inventory_schema(tmp_path: Path) -> None:
    result = validate_boundary(
        SCHEMA_SUNSET_INVENTORY,
        {
            "schema": SCHEMA_SUNSET_INVENTORY,
            "boundary_id": "B1",
            "new_sot": "loop/kernel/inventory.py",
            "forbidden_for_parent": [],
            "diagnostic_codes": [],
            "ok": True,
            "items": [],
        },
    )
    assert result.valid
    assert result.schema_id == SCHEMA_SUNSET_INVENTORY


def test_finish_requires_verify_pass_and_fail_requires_repair(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")

    with pytest.raises(TransitionError, match="verify-implement PASS"):
        engine.finish(step_id="s01")

    failed = _gate_result(
        schema=SCHEMA_LOOP_RESULT,
        agent_id="verify-implement",
        verdict="FAIL",
        step_id=cursor.step_id,
        session_id=cursor.session_id,
        epic_id=cursor.epic_id,
        recorded_at="2026-09-18T19:00:00+00:00",
        blockers=_fail_blockers(),
    )
    engine.accept_verdict(failed, expected_agent_id="verify-implement")
    with pytest.raises(TransitionError, match="repair and re-verify"):
        engine.finish(step_id="s01")


def test_audit_and_bugfix_phase_contracts_fail_closed(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)

    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        "schema: epic-bugfix-queue/v1\nitems:\n  - id: BF-1\n    status: open\n",
    )
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/bugfix/E1/bugfix-20260921-fix.md", "# fix\n")
    with pytest.raises(TransitionError, match="bugfix_queue_open"):
        _finish_via_gate(engine)


def test_retry_is_bounded_by_one_counter(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    before = engine.store.read()
    assert before is not None
    old_session = before.session_id
    old_epoch = before.phase_epoch
    first = engine.retry("runtime_exit_1")
    mid = engine.store.read()
    assert mid is not None
    assert first.attempt == 1
    assert mid.session_id != old_session
    assert mid.phase_epoch == old_epoch + 1
    assert mid.status == CursorStatus.ACTIVE
    second = engine.retry("runtime_exit_2")
    after = engine.store.read()
    assert after is not None
    assert second.attempt == 2
    assert after.session_id != mid.session_id
    assert after.phase_epoch == old_epoch + 2
    payload = json.loads(paths.cursor.read_text(encoding="utf-8"))
    assert set(payload) == {
        "schema",
        "revision",
        "epic_id",
        "role",
        "phase",
        "step_id",
        "phase_epoch",
        "status",
        "attempt",
        "session_id",
        "failure",
        "updated_at",
        "kind",
    }


def test_session_supervisor_soft_retry_rotates_session_not_same_identity(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    before = engine.start("E1")
    old_session = before.session_id

    class OkNoFinishRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkNoFinishRuntime(), timeout=1, max_attempts=3, backoff=0).run_step(
        "work", model="test", project=tmp_path, session_id=old_session
    )
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_close_continue:phase_incomplete" in run.reason
    after = engine.store.read()
    assert after is not None
    # GATE CLOSE keeps the same session identity; attempt advances in-place.
    assert after.session_id == old_session
    assert after.attempt == 1
    assert after.status == CursorStatus.ACTIVE
    assert after.phase_epoch == before.phase_epoch
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"].get("gate_close_continue") is True


def test_session_supervisor_halts_repeated_no_progress_for_same_operation(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")

    class OkNoFinishRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    supervisor = SessionSupervisor(engine, OkNoFinishRuntime(), timeout=1, max_attempts=3, backoff=0)
    first = supervisor.run_step("unchanged work", model="test", project=tmp_path)
    assert first.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_close_continue:phase_incomplete" in first.reason

    # After phase_incomplete, the next unchanged exit is recovery_session
    # no_new_gate_verdict (still continue). One more unchanged exit hits
    # NEED_HUMAN:no_progress (MAX_NO_PROGRESS_REPEATS=2).
    second = supervisor.run_step("unchanged work", model="test", project=tmp_path)
    assert second.outcome == SessionOutcome.SESSION_ROTATED
    assert second.reason == "gate_close_continue:no_new_gate_verdict"

    third = supervisor.run_step("unchanged work", model="test", project=tmp_path)
    assert third.outcome == SessionOutcome.RUNTIME_FAILURE
    assert third.reason.startswith("NEED_HUMAN:no_progress:")
    halted = engine.store.read()
    assert halted is not None
    assert halted.status == CursorStatus.HALTED
    assert halted.failure is not None
    assert halted.failure.code == "no_progress"
    assert halted.failure.retryable is False
    events = paths.events.read_text(encoding="utf-8")
    assert events.count('"event": "retry"') == 2
    assert '"event": "halt"' in events



def test_bugfix_partial_exit_is_finish_not_committed(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: done
    done_at: 2026-09-21T00:00:00Z
    evidence: targeted test passed
  - id: BF-002
    status: open
""",
    )
    engine.finish(step_id="QA")
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "BUGFIX"

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=1, backoff=0).run_step(
        "work", model="test", project=tmp_path, session_id=cursor.session_id
    )
    # Partial queue close must NOT re-arm as PROGRESS_CONTINUE; with max_attempts=1
    # finish_not_committed exhausts into STEP_RESTARTED (same BUGFIX phase restart).
    assert run.outcome != SessionOutcome.PROGRESS_CONTINUE
    assert run.outcome == SessionOutcome.STEP_RESTARTED
    assert "finish_not_committed" in run.reason
    after = engine.store.read()
    assert after is not None
    assert after.phase == "BUGFIX"


def test_bugfix_terminal_needs_human_halts_without_rotating_session(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: blocked
    needs_human: true
    blocked_reason: runtime_bootstrap_failed:registry_unavailable
    evidence: image pull failed after the bounded retry budget
verification:
  status: blocked
  evidence: image pull failed after the bounded retry budget
""",
    )
    engine.finish(step_id="QA")
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "BUGFIX"

    class RuntimeMustNotRun:
        def run(self, prompt, *, model, project, log_path, timeout):
            raise AssertionError("terminal BUGFIX queue must halt before starting a runtime")

    run = SessionSupervisor(engine, RuntimeMustNotRun(), timeout=1, max_attempts=3, backoff=0).run_step(
        "work", model="test", project=tmp_path, session_id=cursor.session_id
    )

    assert run.outcome == SessionOutcome.RUNTIME_FAILURE
    assert run.reason == "NEED_HUMAN:bugfix_queue_blocked_needs_human"
    assert run.result is None
    halted = engine.store.read()
    assert halted is not None
    assert halted.status == CursorStatus.HALTED
    assert halted.failure is not None
    assert halted.failure.code == "bugfix_needs_human"
    events = paths.events.read_text(encoding="utf-8")
    assert '"event": "retry"' not in events
    assert '"event": "halt"' in events


def test_phase_finish_requires_evidence_and_halt_is_terminal(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)

    with pytest.raises(TransitionError, match="qa_artifact|context-sync|qa "):
        engine.finish(step_id="QA")

    halted = engine.halt("manual stop")
    assert halted.status == CursorStatus.HALTED
    with pytest.raises(TransitionError, match="halted") as error:
        engine.finish(step_id="QA")
    assert "resume it first" in str(error.value)


def test_start_resumes_halted_cursor_at_saved_phase(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    before_halt = engine.store.read()
    assert before_halt is not None and before_halt.phase == "QA"
    halted = engine.halt("user_interrupt")

    resumed = engine.start("E1")

    assert halted.phase == "QA"
    assert resumed.phase == "QA"
    assert resumed.step_id == "QA"
    assert resumed.status == CursorStatus.ACTIVE
    assert resumed.session_id != before_halt.session_id
    assert resumed.phase_epoch == before_halt.phase_epoch + 1


def test_explicit_start_switches_from_halted_cursor_to_another_epic(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# E2\n")
    write(tmp_path / "memory-bank/app/plan/E2/yaml/decompose-index.yaml", """
schema: epic-decompose-index/v1
plan_id: E2
steps:
  - id: s01
    file: s01-one.yaml
    status: pending
""")
    write(tmp_path / "memory-bank/app/plan/E2/yaml/s01-one.yaml", "step_id: s01\n")
    engine = LoopEngine(paths)
    started = engine.start("E1")
    assert started.phase == "IMPLEMENT"
    assert started.step_id == "s01"
    halted = engine.halt("user_interrupt")
    assert halted.phase == "IMPLEMENT"
    assert halted.step_id == "s01"
    switched = engine.start("E2")
    assert switched.epic_id == "E2"
    assert switched.phase == "DECOMPOSE"
    assert switched.step_id == "DECOMPOSE"
    assert switched.status == CursorStatus.ACTIVE
    event = engine.store.latest_event("start")
    assert event is not None
    assert event["source"] == "halted-cursor-switch"
    assert event["previous_epic_id"] == "E1"


def _seed_historical_decompose_pass(engine: LoopEngine, tmp_path: Path, *, epic_id: str = "E1") -> None:
    write(
        tmp_path / f"memory-bank/app/plan/{epic_id}/yaml/decompose-index.yaml",
        f"""
schema: epic-decompose-index/v1
plan_id: {epic_id}
steps:
  - id: s01
    file: s01-one.yaml
    title: one
    next_phase: IMPLEMENT
    status: pending
  - id: s02
    file: s02-two.yaml
    title: two
    next_phase: IMPLEMENT
    status: pending
""",
    )
    cursor = engine.store.read()
    assert cursor is not None
    engine.record_event(
        {
            "event": "verdict_accepted",
            "agent_id": "verify-decompose",
            "verdict": "PASS",
            "epic_id": epic_id,
            "source_phase": "DECOMPOSE",
            "session_id": cursor.session_id,
            "step_id": "s01",
            "phase": "IMPLEMENT",
        }
    )


def test_start_skips_decompose_after_historical_verify_pass(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    write(tmp_path / "memory-bank/app/plan/E2/md/plan.md", "# E2\n")
    engine = LoopEngine(paths)
    started = engine.start("E1")
    assert started.phase == "IMPLEMENT"
    _seed_historical_decompose_pass(engine, tmp_path)
    shutil.rmtree(tmp_path / "memory-bank/app/implement/E1")
    engine.halt("user_interrupt")
    cursor = engine.store.read()
    assert cursor is not None
    done = replace(
        cursor,
        epic_id="E2",
        phase="DONE",
        step_id="DONE",
        status=CursorStatus.COMPLETE,
        failure=None,
        attempt=0,
        session_id=f"session-{cursor.session_id}-done",
        phase_epoch=cursor.phase_epoch + 1,
    )

    def force_done(_current, _transaction):
        return TransactionPlan(done, {"event": "test_force_complete", "epic_id": "E2"})

    engine.store.transact(force_done)
    control_root = tmp_path / "other"
    write(control_root / "memory-bank/app/plan/E1/md/plan.md", "# E1\n")
    without_history_paths = LoopPaths(project=control_root, hub=control_root / "hub")
    control = LoopEngine(without_history_paths)
    fresh = control.start("E1")
    assert fresh.phase == "DECOMPOSE"
    restarted = engine.start("E1")
    assert restarted.epic_id == "E1"
    assert restarted.phase == "IMPLEMENT"
    assert restarted.step_id == "s01"
    assert restarted.status == CursorStatus.ACTIVE
    assert "historical verify-decompose PASS" in engine.store.latest_event("start")["reason"]


def test_start_reconciles_active_decompose_after_historical_pass(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _seed_historical_decompose_pass(engine, tmp_path)
    shutil.rmtree(tmp_path / "memory-bank/app/implement/E1")
    cursor = engine.store.read()
    assert cursor is not None
    stuck = replace(
        cursor,
        phase="DECOMPOSE",
        step_id="DECOMPOSE",
        status=CursorStatus.ACTIVE,
        failure=None,
        attempt=0,
        session_id=f"session-{cursor.session_id}-stuck",
        phase_epoch=cursor.phase_epoch + 1,
    )

    def force_stuck(_current, _transaction):
        return TransactionPlan(stuck, {"event": "test_force_decompose_stuck", "epic_id": "E1"})

    engine.store.transact(force_stuck)
    reconciled = engine.start("E1")
    assert reconciled.phase == "IMPLEMENT"
    assert reconciled.step_id == "s01"
    assert reconciled.status == CursorStatus.ACTIVE
    event = engine.store.latest_event("resume")
    assert event is not None
    assert event.get("source") == "resume-reconcile"
    assert "historical verify-decompose PASS" in str(event.get("reason") or "")

def test_cursor_transaction_recovers_after_projection_write_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    original = CursorStore._write_cursor_unlocked
    failed = False

    def fail_once(store: CursorStore, cursor) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("simulated cursor projection failure")
        original(store, cursor)

    monkeypatch.setattr(CursorStore, "_write_cursor_unlocked", fail_once)
    commits_before = sum(
        '"record_type": "commit"' in line
        for line in paths.events.read_text(encoding="utf-8").splitlines()
    )
    with pytest.raises(OSError, match="simulated cursor"):
        engine.halt("simulated operator halt")

    monkeypatch.setattr(CursorStore, "_write_cursor_unlocked", original)
    recovered = engine.store.read()
    assert recovered is not None
    assert recovered.epic_id == "E1"
    assert recovered.step_id == "s01"
    assert recovered.status == CursorStatus.HALTED
    records = paths.events.read_text(encoding="utf-8").splitlines()
    assert sum('"record_type": "commit"' in line for line in records) == commits_before + 1
    assert engine.store.read().revision == recovered.revision


def test_journal_recovers_an_incomplete_trailing_record(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    with paths.events.open("ab") as handle:
        handle.write(b'{"schema":"loop-journal/v1"')

    recovered = engine.store.read()
    assert recovered is not None
    engine.record_event({"event": "after_partial_journal"})
    records = [json.loads(line) for line in paths.events.read_text(encoding="utf-8").splitlines()]
    assert records[-1]["event"] == "after_partial_journal"


def test_legacy_cursor_schema_is_not_used_as_runtime_state(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    paths.runtime.mkdir(parents=True, exist_ok=True)
    paths.cursor.write_text(json.dumps({"schema": "loop-cursor/v1", "epic_id": "E1"}), encoding="utf-8")

    with pytest.raises(ValueError, match="unsupported cursor schema"):
        LoopEngine(paths).status()


def test_legacy_cursor_failure_field_is_not_used_as_runtime_state(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    paths.runtime.mkdir(parents=True, exist_ok=True)
    paths.cursor.write_text(json.dumps({"schema": "loop-state/v2", "last_error": "old failure"}), encoding="utf-8")

    with pytest.raises(ValueError, match="legacy cursor field last_error"):
        LoopEngine(paths).status()


def test_finish_recovers_index_and_context_from_prepared_transaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    original = CursorStore._write_cursor_unlocked

    def fail_projection(_store: CursorStore, _cursor) -> None:
        raise OSError("simulated finish projection failure")

    monkeypatch.setattr(CursorStore, "_write_cursor_unlocked", fail_projection)
    with pytest.raises(OSError, match="simulated finish"):
        _finish_via_gate(engine)

    monkeypatch.setattr(CursorStore, "_write_cursor_unlocked", original)
    recovered = engine.store.read()
    assert recovered is not None
    assert recovered.step_id == "s02"
    index = (tmp_path / "memory-bank/app/plan/E1/yaml/decompose-index.yaml").read_text(encoding="utf-8")
    assert "status: completed" in index
    assert "step_id: s02" in paths.active_context.read_text(encoding="utf-8")


def _gate_result(
    *,
    agent_id: str,
    verdict: str,
    step_id: str,
    session_id: str,
    epic_id: str,
    recorded_at: str,
    blockers: list[str] | None = None,
    evidence_sha256: str | None = None,
    **_ignored: object,
) -> GateVerdict:
    return GateVerdict(
        schema=SCHEMA_LOOP_RESULT,
        kind="gate",
        outcome=verdict.lower(),
        agent_id=agent_id,
        step_id=step_id,
        session_id=session_id,
        epic_id=epic_id,
        recorded_at=recorded_at,
        payload={
            "blockers": blockers or [],
            **({"evidence_sha256": evidence_sha256} if evidence_sha256 else {}),
        },
    )


def _verdict_payload(cursor, *, agent_id: str = "verify-implement", verdict: str = "PASS") -> dict:
    payload = {
        "schema": SCHEMA_LOOP_RESULT,
        "kind": "gate",
        "outcome": verdict.lower(),
        "agent_id": agent_id,
        "step_id": cursor.step_id,
        "session_id": cursor.session_id,
        "epic_id": cursor.epic_id,
        "recorded_at": "2026-09-18T19:00:00+00:00",
        "payload": {},
    }
    if verdict in {"FAIL", "BLOCKED"}:
        payload["payload"] = {"blockers": _fail_blockers()}
    else:
        payload["payload"] = {"blockers": []}
    return payload


def _verdict_message(
    cursor,
    *,
    agent_id: str = "verify-implement",
    verdict: str = "PASS",
) -> str:
    payload = _verdict_payload(cursor, agent_id=agent_id, verdict=verdict)
    return "```json\n" + json.dumps(payload) + "\n```"


def test_gate_boundary_stamps_blank_agent_id_and_recorded_at() -> None:
    identity = BoundaryIdentity(
        session_id="session-stamp",
        epic_id="E1",
        step_id="QA",
        agent_id="verify-qa",
    )
    result = validate_boundary(
        SCHEMA_LOOP_RESULT,
        {
            "schema": SCHEMA_LOOP_RESULT,
            "kind": "gate",
            "outcome": "pass",
            "payload": {"blockers": []},
        },
        identity=identity,
    )
    assert result.valid and result.record is not None
    assert result.record.agent_id == "verify-qa"
    assert result.record.verdict == "PASS"
    assert result.record.recorded_at
    wrong_agent = validate_boundary(
        SCHEMA_LOOP_RESULT,
        {
            "schema": SCHEMA_LOOP_RESULT,
            "kind": "gate",
            "outcome": "pass",
            "agent_id": "verify-implement",
            "step_id": "QA",
            "session_id": "session-stamp",
            "epic_id": "E1",
            "recorded_at": "2026-09-18T19:00:00+00:00",
            "payload": {"blockers": []},
        },
        identity=identity,
    )
    assert not wrong_agent.valid
    assert "result_wrong_agent_id" in wrong_agent.diagnostic_codes


def test_lifecycle_accepts_gate_json_missing_protocol_fields(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    incomplete = (
        "```json\n"
        + json.dumps(
            {
                "schema": SCHEMA_LOOP_RESULT,
                "kind": "gate",
                "outcome": "pass",
                "payload": {"blockers": []},
            }
        )
        + "\n```"
    )
    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": incomplete,
        }
    )
    assert action.ok, action.reason
    assert "schema_required_fields_missing" not in action.diagnostic_codes
    assert engine.store.latest_event("verdict_rejected") is None
    assert engine.store.latest_event("step_restarted") is None


def test_fail_verdict_requires_structured_blockers_and_pass_forbids_them() -> None:
    base = {
        "schema": SCHEMA_LOOP_RESULT,
        "kind": "gate",
        "agent_id": "verify-implement",
        "step_id": "s01",
        "session_id": "session-test",
        "epic_id": "E1",
        "recorded_at": "2026-09-18T19:00:00+00:00",
    }
    bare_fail = validate_boundary(SCHEMA_LOOP_RESULT, {**base, "outcome": "fail", "payload": {}})
    assert not bare_fail.valid
    assert any("blockers" in error.lower() for error in bare_fail.errors)

    bad_shape = validate_boundary(
        SCHEMA_LOOP_RESULT,
        {**base, "outcome": "fail", "payload": {"blockers": ["only-id-no-path"]}},
    )
    assert not bad_shape.valid

    ok_fail = validate_boundary(
        SCHEMA_LOOP_RESULT,
        {
            **base,
            "outcome": "fail",
            "payload": {"blockers": ["missing_symbol | path/a.py | add symbol X required by verify evidence"]},
        },
    )
    assert ok_fail.valid and ok_fail.record is not None
    assert ok_fail.record.blockers[0].startswith("missing_symbol |")

    pass_with_blockers = validate_boundary(
        SCHEMA_LOOP_RESULT,
        {
            **base,
            "outcome": "pass",
            "payload": {"blockers": ["missing_symbol | path/a.py | add symbol X required by verify evidence"]},
        },
    )
    assert not pass_with_blockers.valid


def test_content_fail_recovery_copies_verifier_blockers(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-implement",
            verdict="FAIL",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-09-21T00:30:00+00:00",
            blockers=_fail_blockers(
                "nfr001_file_acl | elms/elms/admission/profile.py | deny foreign learner private file access"
            ),
        ),
        expected_agent_id="verify-implement",
    )
    recovery = _gate_recovery_prompt(engine.store.read(), engine)
    assert "VERIFIER BLOCKERS" in recovery
    assert "nfr001_file_acl | elms/elms/admission/profile.py |" in recovery
    assert "FORBIDDEN: invent different product blockers" in recovery


def test_protocol_fail_recovery_does_not_ask_product_gate_repair(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-implement",
            verdict="FAIL",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-09-21T00:31:00+00:00",
            blockers=_fail_blockers(
                "checkpoints_pending | memory-bank/app/implement/E1/s01.yaml | run loop.py implement-flush then respawn verify"
            ),
        ),
        expected_agent_id="verify-implement",
    )
    recovery = _gate_recovery_prompt(engine.store.read(), engine)
    assert "Protocol/handoff result" in recovery
    assert "implement-flush" in recovery
    assert "FORBIDDEN: invent NFR/ACL/UI product blockers" in recovery


def test_gate_verdict_is_strict_and_identity_bound(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    identity = BoundaryIdentity(cursor.session_id, cursor.epic_id, cursor.step_id, "verify-implement")

    valid = validate_gate_message(_verdict_message(cursor), identity=identity)
    assert valid.valid and valid.record is not None
    assert valid.record.agent_id == "verify-implement"

    wrong_step = _verdict_message(cursor).replace('"step_id": "s01"', '"step_id": "s02"')
    rejected = validate_gate_message(wrong_step, identity=identity)
    assert not rejected.valid
    assert "result_wrong_step_id" in rejected.diagnostic_codes

    extra = json.loads(_verdict_message(cursor).split("\n", 2)[1])
    extra["reason"] = "human text is not part of the wire contract"
    rejected_extra = validate_boundary(SCHEMA_LOOP_RESULT, extra, identity=identity)
    assert not rejected_extra.valid
    assert "schema_extra_forbidden" in rejected_extra.diagnostic_codes


def test_subagent_pass_finishes_once_and_duplicate_is_idempotent(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)
    payload = {
        "cwd": str(tmp_path),
        "agent_type": "verify-implement",
                "last_assistant_message": _verdict_message(cursor),
    }

    accepted = lifecycle.stop(payload)
    assert accepted.ok
    assert accepted.continue_session is False
    assert accepted.transition["reason"] == "subagent-stop:verify-implement:PASS"
    assert engine.store.read().step_id == "s02"

    duplicate = lifecycle.stop(payload)
    assert duplicate.ok
    assert duplicate.continue_session is False
    assert duplicate.transition["event"] == "verdict_duplicate"
    assert engine.store.read().step_id == "s02"


def test_delayed_previous_step_verdict_is_idempotent_not_schema_retry(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    first_cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)

    accepted = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": _verdict_message(first_cursor),
        }
    )
    assert accepted.ok
    assert engine.store.read().step_id == "s02"

    delayed = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": _verdict_message(first_cursor),
        }
    )
    assert delayed.ok
    assert delayed.transition is not None
    assert delayed.transition["event"] == "verdict_duplicate"
    assert engine.store.latest_event("verdict_rejected") is None


def test_accepted_qa_pass_purges_stale_qa_artifacts(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    assert engine.store.read().phase == "QA"

    qa_root = tmp_path / "memory-bank/app/qa/E1"
    evidence_root = qa_root / "evidence"
    stale_fail = qa_root / "qa-20260920-fail.yaml"
    stale_pass = qa_root / "qa-20260920-old-pass.yaml"
    keep = qa_root / "qa-20260921-pass.yaml"
    stale_evidence = evidence_root / "stale.json"
    keep_evidence = evidence_root / "keep.json"
    write(stale_fail, "schema: epic-qa/v1\nqa_result: fail\n")
    write(stale_pass, "schema: epic-qa/v1\nqa_result: pass\n")
    write(stale_evidence, '{"ok": false}\n')
    write(keep_evidence, '{"ok": true}\n')
    write(
        keep,
        "schema: app-qa/v1\n"
            "role: app\n"
            "epic_id: E1\n"
            "qa_result: pass\n"
            "checklist_sha256: sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332\n"
            "suite_scope: app_lanes\n"
            "charter:\n"
            "  surfaces_required: [backend]\n"
            "ac_plus: []\n"
            "ac_minus: []\n"
            "section_011: []\n"
            "prior_blockers: []\n"
            "test_plan: {catalog: .cursor/templates/qa/test-catalog.yaml, selected: [], not_applicable: [], not_run: []}\n"
            "coverage_map: []\n"
            "review: {status: skip, findings: []}\n"
            "test_audit: {status: skip, findings: []}\n"
            "browser: {status: n/a, journeys: [], artifacts: []}\n"
            "retro: {status: done, defect_missed: none, redundant_gate: none, flaky_test: none, next_cycle_change: none}\n"
            "lanes:\n"
        "  - id: backend\n"
        "    required: true\n"
        "    status: pass\n"
        "    command: bin/pytest -q\n"
        "    evidence_file: memory-bank/app/qa/E1/evidence/keep.json\n",
    )
    older = time.time() - 120
    newer = time.time() - 30
    os.utime(stale_fail, (older, older))
    os.utime(stale_pass, (older + 10, older + 10))
    os.utime(keep, (newer, newer))

    qa_pass = _finish_via_gate(engine)
    assert qa_pass.metadata["context_sync_required"] is True
    assert keep.is_file()
    assert keep_evidence.is_file()
    assert not stale_fail.exists()
    assert not stale_pass.exists()
    assert not stale_evidence.exists()
    purged = engine.store.latest_event("qa_artifacts_purged")
    assert purged is not None
    assert purged["kept"] == "memory-bank/app/qa/E1/qa-20260921-pass.yaml"
    assert "memory-bank/app/qa/E1/qa-20260920-fail.yaml" in purged["removed"]
    assert "memory-bank/app/qa/E1/qa-20260920-old-pass.yaml" in purged["removed"]
    assert "memory-bank/app/qa/E1/evidence/stale.json" in purged["removed"]


def test_qa_pass_keeps_parent_alive_until_context_sync_done(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    qa_path = "memory-bank/app/qa/E1/qa-20260921-pass.yaml"
    write(
        tmp_path / qa_path,
        "schema: app-qa/v1\n"
            "role: app\n"
            "epic_id: E1\n"
            "qa_result: pass\n"
            "checklist_sha256: sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332\n"
            "suite_scope: app_lanes\n"
            "charter:\n"
            "  surfaces_required: [backend]\n"
            "ac_plus: []\n"
            "ac_minus: []\n"
            "section_011: []\n"
            "prior_blockers: []\n"
            "test_plan: {catalog: .cursor/templates/qa/test-catalog.yaml, selected: [], not_applicable: [], not_run: []}\n"
            "coverage_map: []\n"
            "review: {status: skip, findings: []}\n"
            "test_audit: {status: skip, findings: []}\n"
            "browser: {status: n/a, journeys: [], artifacts: []}\n"
            "retro: {status: done, defect_missed: none, redundant_gate: none, flaky_test: none, next_cycle_change: none}\n"
            "lanes:\n"
        "  - id: backend\n"
        "    required: true\n"
        "    status: pass\n"
        "    command: bin/pytest -q\n"
        "    evidence: seeded backend pass\n",
    )
    lifecycle = SubagentLifecycle(paths)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"

    qa_action = lifecycle.stop(
        {
                "cwd": str(tmp_path),
                "agent_type": "verify-qa",
                "last_assistant_message": _verdict_message(
                    cursor, agent_id="verify-qa"
                ),
            }
        )
    assert qa_action.ok
    assert qa_action.continue_session is False
    assert qa_action.transition["phase"] == "QA"
    assert qa_action.transition["metadata"]["context_sync_required"] is True
    assert engine.store.read().phase == "QA"

    sync_path = "memory-bank/app/context-sync/E1/sync-20260921-current.md"
    write(tmp_path / sync_path, "# Context sync\n")
    sync_action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "context-sync",
            "last_assistant_message": _context_sync_message(cursor, sync_path),
        }
    )
    assert sync_action.ok
    assert sync_action.continue_session is False
    assert sync_action.transition["event"] == "context_sync_completed"
    assert engine.store.read().status == CursorStatus.COMPLETE


def test_qa_pass_handoff_mismatch_routes_to_gate_repair_without_qa_retry(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "docs/reports/qa.json",
        json.dumps(
            {
                "schema": "runtime-http-evidence/v1",
                "status": "pass",
                "live_evidence": True,
                "evidence_type": "runtime_http",
                "timestamp": "2026-10-29T12:00:00Z",
                "command": "bash scripts/actual-qa.sh",
                "exit_code": 0,
                "raw_http": {"body": "ok"},
            }
        ),
    )
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-pass.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
checklist_sha256: sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
ac_plus: []
ac_minus: []
section_011: []
prior_blockers: []
test_plan: {catalog: .cursor/templates/qa/test-catalog.yaml, selected: [], not_applicable: [], not_run: []}
coverage_map: []
review: {status: skip, findings: []}
test_audit: {status: skip, findings: []}
browser: {status: n/a, journeys: [], artifacts: []}
retro: {status: done, defect_missed: none, redundant_gate: none, flaky_test: none, next_cycle_change: none}
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: seeded backend pass
live_smoke:
  status: pass
  command: bash scripts/expected-qa.sh
  evidence_file: docs/reports/qa.json
  last_run_at: '2026-10-29T12:00:00Z'
""",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    runtime._expected_subagent_type = "verify-qa"
    output = runtime._child_verdict(
        "verify-thread",
        "verify-qa",
        _verdict_message(cursor, agent_id="verify-qa"),
    )
    assert output is not None
    assert "QA gate-repair required" in output
    assert "Do NOT finish" in output
    assert runtime._end_session_requested is False

    assert engine.store.read().phase == "QA"
    assert engine.store.latest_event("qa_gate_repair_required")["reason"] == (
        "runtime_evidence_command_mismatch"
    )
    assert engine.store.latest_event("verdict_transition_rejected") is None
    recovery = _gate_recovery_prompt(engine.store.read(), engine)
    assert "spawn agent_type=gate-repair" in recovery
    assert "re-run verify-qa with" in recovery
    assert "GATE CLOSE CONTRACT" in recovery


def test_pre_kernel_qa_validation_returns_correction_without_calling_kernel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "docs/reports/qa.json",
        json.dumps(
            {
                "schema": "runtime-http-evidence/v1",
                "status": "pass",
                "live_evidence": True,
                "evidence_type": "runtime_http",
                "timestamp": "2026-10-29T12:00:00Z",
                "command": "python3 evidence/actual.py",
                "exit_code": 0,
                "raw_http": {"body": "ok"},
            }
        ),
    )
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-pass.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: seeded backend pass
live_smoke:
  status: pass
  command: python3 evidence/expected.py
  evidence_file: docs/reports/qa.json
  last_run_at: '2026-10-29T12:00:00Z'
""",
    )
    cursor = engine.store.read()
    assert cursor is not None
    called = False

    def forbidden_kernel_call(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("invalid gate must not reach accept_verdict")

    monkeypatch.setattr(engine, "accept_verdict", forbidden_kernel_call)
    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-qa",
            "last_assistant_message": _verdict_message(cursor, agent_id="verify-qa"),
        }
    )

    assert called is False
    assert not action.ok
    assert action.continue_session
    assert action.correction is not None
    assert action.correction["schema"] == "loop-pre-kernel-validation/v1"
    assert action.correction["kernel_called"] is False
    assert action.correction["reason"] == "runtime_evidence_command_mismatch"
    event = engine.store.latest_event("qa_gate_repair_required")
    assert event is not None
    assert event["source"] == "pre-kernel"
    assert event["kernel_called"] is False


def test_qa_pass_accepts_relative_and_absolute_equivalent_evidence_commands(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    evidence_path = tmp_path / "docs/reports/qa.json"
    write(
        evidence_path,
        json.dumps(
            {
                "schema": "runtime-http-evidence/v1",
                "status": "pass",
                "live_evidence": True,
                "evidence_type": "runtime_http",
                "timestamp": "2026-10-29T12:00:00Z",
                "command": f"python3 {tmp_path / 'evidence/activate_runtime.py'}",
                "exit_code": 0,
                "raw_http": {"body": "ok"},
            }
        ),
    )
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-pass.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: seeded backend pass
live_smoke:
  status: pass
  command: python3 evidence/activate_runtime.py
  evidence_file: docs/reports/qa.json
  last_run_at: '2026-10-29T12:00:00Z'
checklist_sha256: sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332
ac_plus: []
ac_minus: []
section_011: []
prior_blockers: []
test_plan: {catalog: .cursor/templates/qa/test-catalog.yaml, selected: [], not_applicable: [], not_run: []}
coverage_map: []
review: {status: skip, findings: []}
test_audit: {status: skip, findings: []}
browser: {status: n/a, journeys: [], artifacts: []}
retro: {status: done, defect_missed: none, redundant_gate: none, flaky_test: none, next_cycle_change: none}
""",
    )
    cursor = engine.store.read()
    assert cursor is not None
    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-qa",
            "last_assistant_message": _verdict_message(cursor, agent_id="verify-qa"),
        }
    )

    assert action.ok
    assert action.transition is not None
    assert action.transition["metadata"]["context_sync_required"] is True
    assert engine.store.latest_event("qa_gate_repair_required") is None


def test_qa_pass_product_evidence_failure_routes_to_bugfix_instructions(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-pass.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
suite_scope: app_lanes
charter:
  surfaces_required: [backend]
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: seeded backend pass
live_smoke:
  status: pass
  command: bash scripts/qa.sh
  evidence_file: docs/reports/missing.json
  last_run_at: '2026-10-29T12:00:00Z'
""",
    )
    cursor = engine.store.read()
    assert cursor is not None

    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-qa",
            "last_assistant_message": _verdict_message(
                cursor, agent_id="verify-qa"
            ),
        }
    )

    assert not action.ok
    assert action.continue_session
    assert action.diagnostic_codes == ("qa_product_failure_required",)
    recovery = _gate_recovery_prompt(engine.store.read(), engine)
    assert "Do not gate-repair" in recovery
    assert "finish --step QA" in recovery

    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    runtime._expected_subagent_type = "verify-qa"
    output = runtime._child_verdict(
        "verify-thread",
        "verify-qa",
        _verdict_message(cursor, agent_id="verify-qa"),
    )

    assert output is not None
    assert "QA product failure" in output
    assert runtime._end_session_requested is False

    denied = runtime._collaboration_progress(
        {
            "tool": "spawn_agent",
            "prompt": "agent_type=context-sync\ntry to close QA",
            "receiver_thread_ids": ["sync-thread"],
        }
    )

    assert "Do not spawn or retry a child" in denied
    assert "finish --step QA once" in denied
    rejected = engine.store.latest_event("managed_child_spawn_rejected")
    assert rejected is not None
    assert rejected["expected_agent_id"] == "qa-parent-route"


def test_old_context_sync_artifact_does_not_complete_current_qa(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    write(tmp_path / "memory-bank/app/context-sync/E1/sync-20260920-old.md", "# Old sync\n")

    qa_pass = _finish_via_gate(engine)
    assert qa_pass.phase == "QA"
    assert engine.qa_context_sync_pending(engine.store.read())
    with pytest.raises(TransitionError, match="context-sync"):
        engine.finish(step_id="QA")
    assert engine.store.read().status == CursorStatus.ACTIVE


def test_context_sync_fail_keeps_qa_open(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None
    sync_path = "memory-bank/app/context-sync/E1/sync-20260921-current.md"
    write(tmp_path / sync_path, "# Context sync\n")

    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "context-sync",
            "last_assistant_message": _context_sync_message(cursor, sync_path, status="fail"),
        }
    )
    assert action.ok
    assert action.continue_session is False
    assert action.transition["event"] == "context_sync_failed"
    assert engine.store.read().phase == "QA"
    assert engine.store.read().status == CursorStatus.ACTIVE
    assert engine.qa_context_sync_pending(engine.store.read())


def test_context_sync_result_requires_current_qa_pass(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    sync_path = "memory-bank/app/context-sync/E1/sync-20260921-current.md"
    write(tmp_path / sync_path, "# Context sync\n")
    lifecycle = SubagentLifecycle(paths)
    action = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "context-sync",
            "last_assistant_message": _context_sync_message(cursor, sync_path),
        }
    )
    assert not action.ok
    assert action.exit_code == 2
    assert engine.store.read().phase == "QA"


def test_context_sync_wire_contract_is_identity_bound(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    sync_path = "memory-bank/app/context-sync/E1/sync-20260921-current.md"
    valid = validate_sync_message(
        _context_sync_message(cursor, sync_path),
        identity=BoundaryIdentity(cursor.session_id, cursor.epic_id, cursor.step_id, "context-sync"),
    )
    assert valid.valid and valid.record is not None
    wrong = _context_sync_message(cursor, sync_path).replace(cursor.epic_id, "E2")
    rejected = validate_sync_message(
        wrong,
        identity=BoundaryIdentity(cursor.session_id, cursor.epic_id, cursor.step_id, "context-sync"),
    )
    assert not rejected.valid
    assert "result_wrong_epic_id" in rejected.diagnostic_codes


def test_subagent_fail_or_blocked_is_recorded_without_finishing(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    lifecycle = SubagentLifecycle(paths)

    for verdict in ("FAIL",):
        action = lifecycle.stop(
            {
                "cwd": str(tmp_path),
                "agent_type": "verify-implement",
                "last_assistant_message": _verdict_message(cursor, verdict=verdict),
            }
        )
        assert action.ok
        assert action.continue_session is False
        assert action.transition["event"] == "verdict_recorded"
        assert action.transition["reason"] == verdict
        assert engine.store.read().step_id == "s01"

    blocked = lifecycle.stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": _verdict_message(cursor, verdict="BLOCKED"),
        }
    )
    assert not blocked.ok
    assert "schema_value_error" in blocked.diagnostic_codes

    events = paths.events.read_text(encoding="utf-8")
    assert events.count('"event": "verdict_recorded"') == 1


def test_content_fail_gate_close_prompt_requires_parent_fix(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-implement",
            verdict="FAIL",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-09-21T00:00:00+00:00",
            blockers=_fail_blockers(),
        ),
        expected_agent_id="verify-implement",
    )

    current = engine.store.read()
    assert current is not None
    recovery = _gate_recovery_prompt(current, engine)
    assert "classify each VERIFIER BLOCKER" in recovery or "BLOCKER ROUTE" in recovery
    assert "BLOCKERS" in recovery
    assert "VERIFIER BLOCKERS" in recovery
    assert "test_blocker |" in recovery
    assert "copy EXACTLY" in recovery
    assert "Product/content blockers" in recovery
    assert "evidence_sha256" in recovery
    assert "Do not finish" in recovery
    assert engine.store.latest_event("verdict_recorded")["phase"] == "IMPLEMENT"
    assert engine.store.latest_event("verdict_recorded")["blockers"]


def test_qa_blocked_recovery_prompt_requires_runtime_bootstrap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261117-blocked.yaml",
        "schema: epic-qa/v1\nqa_result: blocked\n",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-qa",
            verdict="BLOCKED",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-11-17T00:00:00+00:00",
            blockers=[
                "wire_evidence_missing | memory-bank/app/qa/E1/wire.json | Provision Learner login seed"
            ],
        ),
        expected_agent_id="verify-qa",
    )
    current = engine.store.read()
    assert current is not None and current.phase == "QA"
    recovery = _gate_recovery_prompt(current, engine)
    assert "runtime-bootstrap" in recovery
    assert "NEED/GOAL/ALLOW OPS/VERIFY" in recovery
    assert "finish_not_committed" in recovery
    assert "payment-provider credentials" in recovery
    assert "parent-visible activation" in recovery
    assert "spawn agent_type=gate-repair" not in recovery
    assert "budget exhausted" not in recovery


def test_qa_blocked_allow_sot_directory_is_prompt_repair_not_runtime_bootstrap(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-qa",
            verdict="BLOCKED",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-11-28T00:00:00Z",
            blockers=[
                "gate_repair:allow_sot_missing | memory-bank/plan/E1/ | "
                "Restore the listed ALLOW READ plan files.",
                "gate_repair:coverage_map_incomplete | memory-bank/app/qa/E1/qa-repair.yaml | "
                "Add the missing coverage row.",
            ],
        ),
        expected_agent_id="verify-qa",
    )

    current = engine.store.read()
    assert current is not None
    recovery = _gate_recovery_prompt(current, engine)
    assert "MACHINE HANDOFF DIAGNOSTIC" in recovery
    assert "MACHINE-CANONICAL PATHS" in recovery
    assert "memory-bank/app/plan/E1/yaml/decompose-index.yaml" in recovery
    assert "gate_repair:coverage_map_incomplete" in recovery
    assert "agent_type=runtime-bootstrap" not in recovery
    assert "prompt_incomplete:blocker_row" not in recovery


def test_qa_blocked_after_two_runtime_bootstrap_cycles_forces_bugfix_handoff(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261117-blocked.yaml",
        "schema: epic-qa/v1\nqa_result: blocked\n",
    )
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    for index in range(2):
        engine.record_event(
            {
                "event": "repair_recorded",
                "agent_id": "runtime-bootstrap",
                "phase": "QA",
                "step_id": cursor.step_id,
                "parent_evidence_id": cursor.session_id,
                "status": "done",
                "fixed_blockers": ["browser_credentials_missing"],
                "remaining_blockers": [],
                "recorded_at": f"2026-11-17T15:5{index}:00Z",
            }
        )
    engine.accept_verdict(
        _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-qa",
            verdict="BLOCKED",
            step_id=cursor.step_id,
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            recorded_at="2026-11-17T16:09:50+00:00",
            blockers=[
                "lane:wire_journey|runtime_activation|parent-visible ELMS_BROWSER_TEST_* Company Admin credentials"
            ],
        ),
        expected_agent_id="verify-qa",
    )
    current = engine.store.read()
    assert current is not None and current.phase == "QA"
    recovery = _gate_recovery_prompt(current, engine)
    assert "budget exhausted" in recovery
    assert "runtime_bootstrap_failed" in recovery
    assert "FORBIDDEN spawn agent_type=runtime-bootstrap again" in recovery
    assert "FORBIDDEN respawn verify-qa" in recovery
    assert "finish" in recovery and "BUGFIX" in recovery


def test_runtime_bootstrap_done_recovery_requires_parent_lane_rerun(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.record_event(
        {
            "event": "repair_recorded",
            "agent_id": "runtime-bootstrap",
            "phase": "QA",
            "step_id": cursor.step_id,
            "parent_evidence_id": cursor.session_id,
            "status": "done",
            "fixed_blockers": ["browser_credentials_missing"],
            "remaining_blockers": [],
            "recorded_at": "2026-11-17T15:53:53Z",
        }
    )
    current = engine.store.read()
    assert current is not None
    recovery = _gate_recovery_prompt(current, engine)
    assert "runtime-bootstrap reported done" in recovery
    assert "parent process" in recovery
    assert "gate-repair reported" not in recovery
    assert "budget exhausted" not in recovery


def test_bugfix_runtime_bootstrap_exhausted_requires_evidence_reclassify(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20261117-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
    class: runtime_bootstrap_failed
""",
    )
    engine.finish(step_id="QA")
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "BUGFIX"
    for _ in range(2):
        engine.record_event(
            {
                "event": "repair_recorded",
                "agent_id": "runtime-bootstrap",
                "phase": "BUGFIX",
                "step_id": cursor.step_id,
                "parent_evidence_id": cursor.session_id,
                "status": "done",
                "fixed_blockers": ["parent_activation_missing"],
                "remaining_blockers": [],
                "recorded_at": "2026-11-17T18:00:00Z",
            }
        )
    current = engine.store.read()
    assert current is not None
    recovery = _gate_recovery_prompt(current, engine)
    assert "runtime-bootstrap reported" in recovery
    assert "reclassify" in recovery
    assert "bugfix-fix" in recovery
    assert "FORBIDDEN another runtime-bootstrap" in recovery
    assert "finish_not_committed" in recovery
    assert "NEED_HUMAN" in recovery
    assert "gate-repair reported" not in recovery


def test_legacy_verdict_event_still_gets_gate_repair_recovery(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-implement",
            "verdict": "FAIL",
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "step_id": cursor.step_id,
        }
    )

    recovery = _gate_recovery_prompt(cursor, engine)
    assert "gate-repair" in recovery


def test_subagent_invalid_verdict_is_pre_kernel_and_has_no_restart_budget(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    before = engine.store.read()
    assert before is not None
    old_session = before.session_id
    lifecycle = SubagentLifecycle(paths)
    payload = {"cwd": str(tmp_path), "agent_type": "verify-implement", "last_assistant_message": "no json"}

    first = lifecycle.stop(payload)
    second = lifecycle.stop(payload)
    third = lifecycle.stop(payload)
    assert first.exit_code == second.exit_code == third.exit_code == 2
    assert "before kernel" in first.reason
    assert "before kernel" in second.reason
    assert "before kernel" in third.reason
    assert all(item.continue_session for item in (first, second, third))
    after = engine.store.read()
    assert after is not None
    assert after.status == CursorStatus.ACTIVE
    assert after.attempt == 0
    assert after.session_id == old_session
    assert after.step_id == before.step_id
    events = paths.events.read_text(encoding="utf-8")
    assert '"event": "verdict_transition_rejected"' in events
    assert '"event": "step_restarted"' not in events
    assert '"event": "halt"' not in events


def test_gate_verdict_label_is_corrected_before_kernel_without_restart(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": (
                "```json\n"
                + json.dumps(
                    {
                        "schema": SCHEMA_LOOP_RESULT,
                        "agent_id": "verify-implement",
                        "GATE_VERDICT": "PASS",
                        "step_id": cursor.step_id,
                        "session_id": cursor.session_id,
                        "epic_id": cursor.epic_id,
                    }
                )
                + "\n```"
            ),
        }
    )

    assert not action.ok
    assert action.continue_session is True
    assert action.correction is not None
    assert action.correction["kernel_called"] is False
    assert action.correction["wire_schema"] == SCHEMA_LOOP_RESULT
    assert "recorded_at" in action.correction["required_keys"]
    assert "GATE_VERDICT" in action.correction["forbidden_keys"]
    assert engine.store.latest_event("step_restarted") is None


def test_three_verify_fail_and_repair_cycles_continue_same_step_life(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    old_session = cursor.session_id

    def fail_verdict(recorded_at: str) -> GateVerdict:
        return _gate_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="verify-implement",
            verdict="FAIL",
            step_id=cursor.step_id,
            session_id=engine.store.read().session_id,
            epic_id=cursor.epic_id,
            recorded_at=recorded_at,
            blockers=_fail_blockers(),
        )

    for index in range(3):
        engine.record_event(
            {
                "event": "repair_recorded",
                "agent_id": "gate-repair",
                "phase": "IMPLEMENT",
                "step_id": cursor.step_id,
                "status": "done",
                "fixed_blockers": [],
                "remaining_blockers": [],
                "recorded_at": f"2026-09-21T00:0{index}:00+00:00",
            }
        )
        if index < 2:
            engine.accept_verdict(fail_verdict(f"2026-09-21T01:0{index}:00+00:00"), expected_agent_id="verify-implement")
        else:
            transition = engine.accept_verdict(
                fail_verdict(f"2026-09-21T01:0{index}:00+00:00"),
                expected_agent_id="verify-implement",
            )
            assert transition.event == "verdict_recorded"

    after = engine.store.read()
    assert after is not None
    assert after.status == CursorStatus.ACTIVE
    assert after.session_id == old_session
    assert after.attempt == 0
    assert after.step_id == cursor.step_id


def test_implement_phase_incomplete_continues_gate_close_not_step_restart(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    before = engine.start("E1")
    assert before.phase == "IMPLEMENT"
    old_session = before.session_id

    class OkNoFinishRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    # max_attempts=1 used to exhaust finish_not_committed into STEP_RESTART.
    # GATE CLOSE CONTRACT: keep same step life with gate_close_continue.
    run = SessionSupervisor(
        engine, OkNoFinishRuntime(), timeout=1, max_attempts=1, backoff=0
    ).run_step("work", model="test", project=tmp_path, session_id=before.session_id)
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_close_continue:phase_incomplete:verify-implement" in run.reason
    assert not run.reason.startswith("finish_not_committed")
    after = engine.store.read()
    assert after is not None
    assert after.status == CursorStatus.ACTIVE
    assert after.phase == "IMPLEMENT"
    assert after.step_id == before.step_id
    assert after.session_id == old_session
    assert after.attempt == before.attempt + 1
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"].get("gate_close_continue") is True
    assert retry["details"].get("trigger") == "phase_incomplete_without_gate"
    assert "step_restarted" not in (paths.events.read_text(encoding="utf-8"))


def test_bugfix_finish_not_committed_can_exhaust_to_step_restart(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-fail.yaml", "schema: epic-qa/v1\nqa_result: fail\n")
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    engine.finish(step_id="QA")
    before = engine.store.read()
    assert before is not None and before.phase == "BUGFIX"
    old_session = before.session_id

    class OkNoFinishRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(
        engine, OkNoFinishRuntime(), timeout=1, max_attempts=1, backoff=0
    ).run_step("work", model="test", project=tmp_path, session_id=before.session_id)
    assert run.outcome == SessionOutcome.STEP_RESTARTED
    assert "finish_not_committed" in run.reason
    after = engine.store.read()
    assert after is not None
    assert after.status == CursorStatus.ACTIVE
    assert after.phase == "BUGFIX"
    assert after.session_id != old_session
    assert "step_restarted" in (paths.events.read_text(encoding="utf-8"))


def test_session_supervisor_commits_failure_and_halt_atomically(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    before = engine.start("E1")
    assert before.phase == "IMPLEMENT"

    class FailingRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 17, log_path, message="runtime failed")

    # IMPLEMENT runtime_exit keeps GATE CLOSE same-step continue (no STEP_RESTART).
    run = SessionSupervisor(
        engine, FailingRuntime(), timeout=1, max_attempts=1, backoff=0
    ).run_step("work", model="test", project=tmp_path, session_id=before.session_id)
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_close_continue" in run.reason
    cursor = engine.store.read()
    assert cursor is not None
    assert cursor.status == CursorStatus.ACTIVE
    assert cursor.phase == "IMPLEMENT"
    assert cursor.failure is None
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"].get("gate_close_continue") is True


def test_session_supervisor_rate_limit_halts_without_retry(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    before = engine.start("E1")

    class RateLimitedRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult(
                "codex",
                1,
                log_path,
                message=(
                    "exceeded retry limit, last status: 429 Too Many Requests, "
                    "request id: 8ca19edb-1073-4e89-9fb2-01b06948a5a7"
                ),
            )

    run = SessionSupervisor(engine, RateLimitedRuntime(), timeout=1, max_attempts=3, backoff=0).run_step(
        "work", model="test", project=tmp_path, session_id=before.session_id
    )
    assert run.outcome == SessionOutcome.RUNTIME_FAILURE
    assert "provider_rate_limited" in run.reason
    cursor = engine.store.read()
    assert cursor is not None
    assert cursor.status == CursorStatus.HALTED
    assert cursor.session_id == before.session_id
    assert cursor.attempt == before.attempt
    assert cursor.failure is not None
    assert cursor.failure.code == "provider_rate_limited"
    assert cursor.failure.retryable is False
    events = paths.events.read_text(encoding="utf-8")
    assert '"event": "retry"' not in events
    assert '"event": "step_restarted"' not in events
    assert '"event": "halt"' in events


def test_session_supervisor_soft_retry_sleeps_backoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    slept: list[float] = []

    def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("loop.kernel.session.time.sleep", fake_sleep)

    class OkNoFinishRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkNoFinishRuntime(), timeout=1, max_attempts=3, backoff=2.0).run_step(
        "work", model="test", project=tmp_path
    )
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert slept == [2.0]


def test_gate_close_accepted_fail_continues_without_restart(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    cursor = engine.store.read()
    assert cursor is not None
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-decompose",
            "verdict": "FAIL",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "verdict_phase_epoch": str(cursor.phase_epoch),
            "blockers": ["browser_scope_mismatch | s03.yaml | bind verify to the current epic"],
        }
    )

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    supervisor = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=3, backoff=0)
    first = supervisor.run_step("work", model="test", project=tmp_path)
    assert first.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_close_continue" in first.reason
    recovery_cursor = engine.store.read()
    assert recovery_cursor is not None
    assert recovery_cursor.status == CursorStatus.ACTIVE
    assert recovery_cursor.session_id == cursor.session_id

    second = supervisor.run_step("recovery", model="test", project=tmp_path)
    assert second.outcome == SessionOutcome.SESSION_ROTATED
    assert second.reason == "gate_close_continue:no_new_gate_verdict"
    continued = engine.store.read()
    assert continued is not None
    assert continued.status == CursorStatus.ACTIVE
    assert continued.session_id == recovery_cursor.session_id
    events = paths.events.read_text(encoding="utf-8")
    assert '"event": "retry"' in events
    assert '"event": "step_restarted"' not in events


def test_gate_close_exit_keeps_accepted_product_failure(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    blocker = "product_contract | s01.yaml | repair the missing production behavior"
    failure = {
        "event": "verdict_recorded",
        "agent_id": "verify-implement",
        "verdict": "FAIL",
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "phase_epoch": cursor.phase_epoch,
        "verdict_phase_epoch": str(cursor.phase_epoch),
        "blockers": [blocker],
    }
    engine.record_event(failure)

    class ManagedStopRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult(
                "codex", 0, log_path
            )

    run = SessionSupervisor(
        engine, ManagedStopRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step("recovery route", model="test", project=tmp_path)

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["gate_close_continue"] is True
    assert retry["details"]["recovery_agent"] == "verify-implement"
    assert retry["details"]["recovery_event"]["blockers"] == [blocker]
    recovery_cursor = engine.store.read()
    assert recovery_cursor is not None and recovery_cursor.session_id == cursor.session_id
    prompt = _phase_instruction(recovery_cursor, tmp_path, engine)
    assert "GATE CLOSE CONTRACT (continue this step" in prompt
    assert "exactly one agent_type=verify-implement" in prompt
    assert "IMPLEMENT PROGRESS RULE" not in prompt
    assert engine.store.latest_event("step_restarted") is None


def test_timeout_carries_accepted_gate_failure_into_recovery_prompt(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    blocker = "product_contract | s01.yaml | repair the missing production behavior"
    failure = {
        "event": "verdict_recorded",
        "agent_id": "verify-implement",
        "verdict": "FAIL",
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "phase_epoch": cursor.phase_epoch,
        "verdict_phase_epoch": str(cursor.phase_epoch),
        "blockers": [blocker],
    }
    engine.record_event(failure)

    class TimedOutRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult(
                "codex", 124, log_path, message="session timeout", timed_out=True
            )

    run = SessionSupervisor(
        engine, TimedOutRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step("work before timeout", model="test", project=tmp_path)

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["gate_close_continue"] is True
    assert retry["details"]["recovery_agent"] == "verify-implement"
    assert retry["details"]["recovery_event"]["blockers"] == [blocker]
    recovery_cursor = engine.store.read()
    assert recovery_cursor is not None
    prompt = _phase_instruction(recovery_cursor, tmp_path, engine)
    assert "GATE CLOSE CONTRACT (continue this step" in prompt
    assert "exactly one agent_type=verify-implement" in prompt
    assert engine.store.latest_event("step_restarted") is None


def test_gate_close_rejected_repair_fence_retries_same_worker(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    failure = {
        "event": "verdict_recorded",
        "agent_id": "verify-implement",
        "verdict": "FAIL",
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "phase_epoch": cursor.phase_epoch,
        "verdict_phase_epoch": str(cursor.phase_epoch),
        "blockers": ["product_contract | s01.yaml | repair the missing production behavior"],
    }
    engine.record_event(failure)
    engine.retry(
        "gate_close_continue:product:verify-implement:FAIL",
        details={
            "gate_close_continue": True,
            "recovery_class": "product",
            "recovery_agent": "gate-repair",
            "recovery_event": failure,
            "gate_failure": failure,
        },
    )
    recovery_cursor = engine.store.read()
    assert recovery_cursor is not None
    rejection = {
        "event": "repair_result_rejected",
        "agent_id": "gate-repair",
        "phase": recovery_cursor.phase,
        "step_id": recovery_cursor.step_id,
        "epic_id": recovery_cursor.epic_id,
        "session_id": recovery_cursor.session_id,
        "diagnostic_codes": ["schema_extra_forbidden"],
        "errors": ["payload.summary is forbidden"],
    }
    engine.record_event(rejection)

    class ManagedStopRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult(
                "codex", 0, log_path
            )

    run = SessionSupervisor(
        engine, ManagedStopRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step("rejected repair", model="test", project=tmp_path)

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["reason"] == "gate_close_continue:repair_result_rejected"
    assert retry["details"]["recovery_agent"] == "gate-repair"
    assert retry["details"]["recovery_event"]["diagnostic_codes"] == [
        "schema_extra_forbidden"
    ]
    current = engine.store.read()
    assert current is not None
    assert current.phase == cursor.phase
    assert current.step_id == cursor.step_id
    assert engine.store.latest_event("step_restarted") is None


def test_product_gate_failure_requires_parent_fix_then_reverify(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-implement",
            "verdict": "FAIL",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "verdict_phase_epoch": str(cursor.phase_epoch),
            "blockers": ["ownership_gap | s03.yaml | assign the dashboard contract to s03"],
        }
    )

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=3, backoff=0).run_step(
        "work", model="test", project=tmp_path
    )

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    recovery = engine.store.read()
    assert recovery is not None
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["recovery_agent"] == "verify-implement"
    assert retry["details"]["recovery_event"]["blockers"] == [
        "ownership_gap | s03.yaml | assign the dashboard contract to s03"
    ]
    assert resolve_recovery_route(engine, recovery).agent_id == "verify-implement"
    recovery_prompt = _gate_recovery_prompt(recovery, engine)
    assert "classify each VERIFIER BLOCKER" in recovery_prompt or "BLOCKER ROUTE" in recovery_prompt
    assert "GATE CLOSE CONTRACT" in recovery_prompt
    assert "ownership_gap | s03.yaml | assign the dashboard contract to s03" in recovery_prompt

    lifecycle = SubagentLifecycle(paths)
    with pytest.raises(TransitionError, match="expected agent_type=verify-implement"):
        lifecycle._guard_child_spawn("gate-repair", recovery)
    lifecycle._guard_child_spawn("verify-implement", recovery)


def test_gate_close_completed_repair_routes_verifier_without_restart(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    failure = {
        "event": "verdict_recorded",
        "agent_id": "verify-implement",
        "verdict": "FAIL",
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "phase_epoch": cursor.phase_epoch,
        "blockers": ["ownership_gap | s03.yaml | repair the missing owner"],
    }
    engine.record_event(failure)
    engine.retry(
        "gate_close_continue:product:verify-implement:FAIL",
        details={
            "gate_close_continue": True,
            "recovery_class": "product",
            "recovery_agent": "gate-repair",
            "recovery_event": failure,
            "gate_failure": failure,
        },
    )

    class RepairedRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            repair_cursor = engine.store.read()
            assert repair_cursor is not None
            engine.record_event(
                {
                    "event": "repair_recorded",
                    "agent_id": "gate-repair",
                    "status": "done",
                    "phase": repair_cursor.phase,
                    "step_id": repair_cursor.step_id,
                    "epic_id": repair_cursor.epic_id,
                    "session_id": repair_cursor.session_id,
                    "remaining_blockers": [],
                }
            )
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(
        engine, RepairedRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step("gate repair", model="test", project=tmp_path)

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert run.reason == "gate_close_continue:repair_completed_reverify"
    verifier_cursor = engine.store.read()
    assert verifier_cursor is not None and verifier_cursor.step_id == cursor.step_id
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["recovery_agent"] == "verify-implement"
    assert retry["details"]["gate_failure"]["blockers"] == failure["blockers"]
    assert retry["details"]["recovery_event"]["event"] == "repair_recorded"
    route = resolve_recovery_route(engine, verifier_cursor)
    assert route is not None and route.agent_id == "verify-implement"
    assert '"event": "step_restarted"' not in paths.events.read_text(encoding="utf-8")


def test_managed_spawn_rejection_restarts_with_kernel_selected_worker(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    blocker = "ownership_gap | s03.yaml | repair the missing owner"
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-implement",
            "verdict": "FAIL",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "blockers": [blocker],
        }
    )
    engine.record_event(
        {
            "event": "managed_child_spawn_rejected",
            "agent_id": "verify-implement",
            "expected_agent_id": "gate-repair",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "diagnostic_codes": ["managed_child_spawn_rejected"],
            "errors": ["expected gate-repair"],
        }
    )

    class StoppedRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult(
                "codex", 0, log_path
            )

    run = SessionSupervisor(
        engine, StoppedRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step("recovery", model="test", project=tmp_path)

    # FAIL owns the one GATE CLOSE life; spawn noise is ignored.
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert run.reason == "gate_close_continue:product:verify-implement:FAIL"
    recovered = engine.store.read()
    assert recovered is not None and recovered.session_id == cursor.session_id
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["recovery_agent"] == "verify-implement"
    assert retry["details"]["gate_failure"]["blockers"] == [blocker]
    assert retry["details"]["recovery_event"]["event"] == "verdict_recorded"
    route = resolve_recovery_route(engine, recovered)
    assert route is not None and route.agent_id == "verify-implement"



def test_stale_spawn_rejection_yields_to_newer_product_fail(tmp_path: Path) -> None:
    """Earlier same-session spawn deny must not steal a later product FAIL recovery."""

    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    blocker = (
        "cp3 | src/domain/indicator.rs | Add an admitted or blocked registry record "
        "for eligible EhlersLeading"
    )
    # Stale deny first (parallel coding worker), then accepted product FAIL.
    engine.record_event(
        {
            "event": "managed_child_spawn_rejected",
            "agent_id": "unknown",
            "expected_agent_id": "verify-implement",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "diagnostic_codes": ["managed_child_spawn_rejected", "non_gate_collab_spawn"],
            "errors": [
                "managed child spawn denied: non_gate_collab_spawn; expected agent_type=verify-implement"
            ],
        }
    )
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-implement",
            "verdict": "FAIL",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "blockers": [blocker],
        }
    )

    class StoppedRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult(
                "codex", 0, log_path
            )

    run = SessionSupervisor(
        engine, StoppedRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step("product fail after stale spawn deny", model="test", project=tmp_path)

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert run.reason == "gate_close_continue:product:verify-implement:FAIL"
    recovered = engine.store.read()
    assert recovered is not None and recovered.session_id == cursor.session_id
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["recovery_agent"] == "verify-implement"
    assert retry["details"]["trigger"] == "accepted_gate_failure"
    assert retry["details"]["gate_failure"]["blockers"] == [blocker]
    assert retry["details"]["recovery_event"]["event"] == "verdict_recorded"
    route = resolve_recovery_route(engine, recovered)
    assert route is not None and route.agent_id == "verify-implement"


def test_live_product_gate_failure_routes_gate_repair_without_session_rotation(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-decompose",
            "verdict": "FAIL",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "blockers": [
                "yaml_parse_error | memory-bank/back/plan/E1/yaml/steps/s01.yaml:14 | fix the invalid YAML scalar"
            ],
        }
    )

    assert resolve_recovery_route(engine, cursor).agent_id == "verify-implement"

    lifecycle = SubagentLifecycle(paths)
    with pytest.raises(TransitionError, match="expected agent_type=verify-implement"):
        lifecycle.start_context(
            {
                "cwd": str(tmp_path),
                "agent_type": "verify-decompose",
                "prompt": "agent_type=verify-decompose",
            }
        )
    assert lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "prompt": (
                "agent_type=gate-repair\nBLOCKERS:\n"
                "- yaml_parse_error | memory-bank/back/plan/E1/yaml/steps/s01.yaml | "
                "fix the invalid YAML scalar\nALLOW WRITE:\n"
                "- memory-bank/back/plan/E1/yaml/steps/s01.yaml\nVERIFY:\n- true"
            ),
        }
    ) is not None


def test_live_repair_reopens_verifier_until_a_new_failure(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    failure = {
        "event": "verdict_recorded", "agent_id": "verify-implement", "verdict": "FAIL",
        "phase": cursor.phase, "step_id": cursor.step_id, "epic_id": cursor.epic_id,
        "session_id": cursor.session_id, "phase_epoch": cursor.phase_epoch,
        "blockers": ["test_blocker | s01.yaml | repair the issue"],
    }
    engine.record_event(failure)
    assert resolve_recovery_route(engine, cursor).agent_id == "verify-implement"
    engine.record_event({
        "event": "repair_recorded", "agent_id": "gate-repair", "status": "done",
        "phase": cursor.phase, "step_id": cursor.step_id, "epic_id": cursor.epic_id,
        "session_id": cursor.session_id, "remaining_blockers": [],
    })
    assert resolve_recovery_route(engine, cursor).agent_id == "verify-implement"
    runtime = CodexRuntime(progress=False)
    runtime._progress_project = tmp_path
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    result = runtime._child_verdict("verify-after-repair", "verify-implement", _verdict_message(cursor))
    assert result is not None and "managed child result discarded" not in result
    assert engine.store.read().step_id != cursor.step_id


def test_new_failure_after_live_repair_requires_repair_again(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    failure = {
        "event": "verdict_recorded", "agent_id": "verify-implement", "verdict": "FAIL",
        "phase": cursor.phase, "step_id": cursor.step_id, "epic_id": cursor.epic_id,
        "session_id": cursor.session_id, "phase_epoch": cursor.phase_epoch,
        "blockers": ["test_blocker | s01.yaml | repair the issue"],
    }
    engine.record_event(failure)
    engine.record_event({
        "event": "repair_recorded", "agent_id": "gate-repair", "status": "done",
        "phase": cursor.phase, "step_id": cursor.step_id, "epic_id": cursor.epic_id,
        "session_id": cursor.session_id, "remaining_blockers": [],
    })
    engine.record_event({**failure, "blockers": ["new_blocker | s01.yaml | repair the new issue"]})
    assert resolve_recovery_route(engine, cursor).agent_id == "verify-implement"


def test_stop_gate_blocks_live_gate_and_allows_rotated_session(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    env = {**os.environ, "HUB_ROOT": str(paths.hub), "LOOP_ACTIVE": "1", "EPIC_LOOP": "1", "LOOP_WORKFLOW_HOOKS": "loop", "LOOP_SESSION_ID": cursor.session_id}
    hook = Path(__file__).parents[2] / "harness/hooks/stop-gate.py"
    result = subprocess.run([sys.executable, str(hook)], input=json.dumps({"cwd": str(tmp_path)}), text=True, capture_output=True, env=env, check=True)
    assert json.loads(result.stdout)["decision"] == "block"
    engine.record_event({
        "event": "repair_recorded", "agent_id": "gate-repair", "status": "done",
        "phase": cursor.phase, "step_id": cursor.step_id, "epic_id": cursor.epic_id,
        "session_id": cursor.session_id, "remaining_blockers": [],
    })
    result = subprocess.run([sys.executable, str(hook)], input=json.dumps({"cwd": str(tmp_path)}), text=True, capture_output=True, env=env, check=True)
    assert "verify-implement" in json.loads(result.stdout)["reason"]
    env["LOOP_SESSION_ID"] = "previous-session"
    result = subprocess.run([sys.executable, str(hook)], input=json.dumps({"cwd": str(tmp_path)}), text=True, capture_output=True, env=env, check=True)
    assert json.loads(result.stdout)["continue"] is True


def test_gate_close_completed_repair_routes_verifier_same_life(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    first = engine.start("E1")
    failure = {
        "event": "verdict_recorded",
        "agent_id": "verify-decompose",
        "verdict": "FAIL",
        "phase": first.phase,
        "step_id": first.step_id,
        "epic_id": first.epic_id,
        "session_id": first.session_id,
        "phase_epoch": first.phase_epoch,
        "blockers": ["yaml_parse_error | s01.yaml | fix the invalid YAML scalar"],
    }
    engine.record_event(failure)
    engine.retry(
        "gate_close_continue:product:verify-decompose:FAIL",
        details={
            "gate_close_continue": True,
            "recovery_agent": "gate-repair",
            "recovery_event": failure,
        },
    )
    repair_cursor = engine.store.read()
    assert repair_cursor is not None
    engine.record_event(
        {
            "event": "repair_recorded",
            "agent_id": "gate-repair",
            "status": "done",
            "phase": repair_cursor.phase,
            "step_id": repair_cursor.step_id,
            "epic_id": repair_cursor.epic_id,
            "session_id": repair_cursor.session_id,
        }
    )
    engine.retry(
        "finish_not_committed",
        details={
            "gate_close_continue": True,
            "recovery_agent": "gate-repair",
            "recovery_event": failure,
        },
    )
    verify_cursor = engine.store.read()
    assert verify_cursor is not None

    assert resolve_recovery_route(engine, verify_cursor).agent_id == engine._required_gate_agent(
        verify_cursor.phase
    )


def test_protocol_gate_failure_retries_recovery_instead_of_exhausting_immediately(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-decompose",
            "verdict": "FAIL",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "verdict_phase_epoch": str(cursor.phase_epoch),
            "blockers": ["prompt_incomplete:ALLOW READ | prompt | restore the required section"],
        }
    )

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    supervisor = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=3, backoff=0)
    first = supervisor.run_step("work", model="test", project=tmp_path)
    assert first.outcome == SessionOutcome.SESSION_ROTATED

    recovery = engine.store.read()
    assert recovery is not None
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-decompose",
            "verdict": "FAIL",
            "phase": recovery.phase,
            "step_id": recovery.step_id,
            "epic_id": recovery.epic_id,
            "session_id": recovery.session_id,
            "phase_epoch": recovery.phase_epoch,
            "verdict_phase_epoch": str(recovery.phase_epoch),
            "blockers": ["prompt_incomplete:ALLOW READ | prompt | restore the required section"],
        }
    )
    second = supervisor.run_step("recovery", model="test", project=tmp_path)

    assert second.outcome == SessionOutcome.SESSION_ROTATED
    assert engine.store.read().status == CursorStatus.ACTIVE


def test_latest_gate_failure_is_cleared_by_newer_pass(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    failure_fields = {
        "agent_id": "verify-decompose",
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "phase_epoch": cursor.phase_epoch,
        "verdict_phase_epoch": str(cursor.phase_epoch),
        "verdict": "FAIL",
        "blockers": ["x | y | z"],
    }
    engine.record_event({"event": "verdict_recorded", **failure_fields})
    engine.record_event(
        {
            "event": "verdict_accepted",
            **{**failure_fields, "verdict": "PASS", "blockers": []},
        }
    )

    assert engine.latest_gate_failure(cursor) is None


def test_gate_close_protocol_failure_remains_live_in_same_step_life(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    failure = {
        "event": "verdict_recorded",
        "agent_id": "verify-decompose",
        "verdict": "BLOCKED",
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "phase_epoch": cursor.phase_epoch,
        "verdict_phase_epoch": str(cursor.phase_epoch),
        "blockers": ["prompt_incomplete:ALLOW READ | prompt | restore the required section"],
    }
    engine.record_event(failure)
    engine.retry(
        "gate_close_continue:protocol:verify-decompose:BLOCKED",
        details={
            "gate_close_continue": True,
            "gate_failure": failure,
        },
    )
    recovery = engine.store.read()
    assert recovery is not None
    assert engine.latest_gate_failure(recovery)["blockers"] == failure["blockers"]
    assert recovery.session_id == cursor.session_id


def test_protocol_recovery_without_new_verdict_rotates_again_instead_of_false_halt(
    tmp_path: Path,
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": "verify-decompose",
            "verdict": "BLOCKED",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "verdict_phase_epoch": str(cursor.phase_epoch),
            "blockers": [
                "prompt_incomplete:ALLOW READ | prompt | restore the required section"
            ],
        }
    )

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    supervisor = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=3, backoff=0)
    first = supervisor.run_step("work", model="test", project=tmp_path)
    assert first.outcome == SessionOutcome.SESSION_ROTATED

    second = supervisor.run_step("recovery", model="test", project=tmp_path)
    assert second.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_recovery_incomplete" not in second.reason
    assert engine.store.read().status == CursorStatus.ACTIVE


def test_qa_repair_survives_session_rotation_and_routes_only_to_verifier(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    qa = engine.store.read()
    assert qa is not None and qa.phase == "QA"
    engine.record_event({"event": "qa_gate_repair_required", "reason": "runtime_evidence_schema_missing",
                         "phase": qa.phase, "step_id": qa.step_id, "epic_id": qa.epic_id,
                         "session_id": qa.session_id, "phase_epoch": qa.phase_epoch})
    engine.retry("handoff", details={"gate_close_continue": True, "recovery_agent": "gate-repair"})
    recovery = engine.store.read()
    assert recovery is not None
    engine.record_event({"event": "repair_recorded", "agent_id": "gate-repair", "status": "done",
                         "phase": recovery.phase, "step_id": recovery.step_id, "epic_id": recovery.epic_id,
                         "session_id": recovery.session_id, "phase_epoch": recovery.phase_epoch})

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=3, backoff=0).run_step(
        "recovery", model="test", project=tmp_path
    )
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    rotated = engine.store.read()
    assert rotated is not None
    from loop.kernel.recovery import resolve_recovery_route
    route = resolve_recovery_route(engine, rotated)
    assert route is not None and route.agent_id == "verify-qa"
    assert route.event_name == "repair_recorded"


def test_gate_close_spawn_rejection_keeps_required_gate_repair(
    tmp_path: Path,
) -> None:
    """A denied native child is a routing correction, not an empty recovery."""
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    qa_cursor = engine.store.read()
    assert qa_cursor is not None and qa_cursor.phase == "QA"

    qa_failure = {
        "event": "qa_gate_repair_required",
        "reason": "runtime_evidence_command_mismatch",
        "phase": qa_cursor.phase,
        "step_id": qa_cursor.step_id,
        "epic_id": qa_cursor.epic_id,
        "session_id": qa_cursor.session_id,
        "phase_epoch": qa_cursor.phase_epoch,
    }
    engine.record_event(qa_failure)
    retry = engine.retry(
        "gate_close_continue:qa:verify-qa:PASS",
        expected_revision=qa_cursor.revision,
        details={
            "gate_close_continue": True,
            "qa_protocol_spiral": True,
            "gate_failure": qa_failure,
        },
    )
    assert retry.changed
    recovery_cursor = engine.store.read()
    assert recovery_cursor is not None

    # This is the exact native-spawn failure from the user's session: the model
    # asks for verify-qa while the live boundary requires gate-repair.
    engine.record_event(
        {
            "event": "managed_child_spawn_rejected",
            "agent_id": "verify-qa",
            "expected_agent_id": "gate-repair",
            "phase": recovery_cursor.phase,
            "step_id": recovery_cursor.step_id,
            "session_id": recovery_cursor.session_id,
            "epic_id": recovery_cursor.epic_id,
            "diagnostic_codes": ["managed_child_spawn_rejected"],
            "errors": ["expected agent_type=gate-repair"],
        }
    )

    class OkRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkRuntime(), timeout=1, max_attempts=3, backoff=0).run_step(
        "recovery", model="test", project=tmp_path
    )

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_recovery_incomplete" not in run.reason
    after = engine.store.read()
    assert after is not None
    assert after.status == CursorStatus.ACTIVE
    assert after.session_id == recovery_cursor.session_id
    prompt = _gate_recovery_prompt(after, engine)
    assert "GATE CLOSE CONTRACT" in prompt
    assert "agent_type=gate-repair" in prompt

    lifecycle = SubagentLifecycle(paths)
    with pytest.raises(TransitionError, match="expected agent_type=gate-repair"):
        lifecycle.start_context(
            {
                "cwd": str(tmp_path),
                "agent_type": "verify-qa",
                "prompt": "agent_type=verify-qa",
            }
        )
    assert lifecycle.start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "prompt": "agent_type=gate-repair\nBLOCKERS:\n- runtime_evidence_command_mismatch",
        }
    ) is not None


def test_session_supervisor_step_restart_uses_longer_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    slept: list[float] = []
    monkeypatch.setattr("loop.kernel.session.time.sleep", lambda seconds: slept.append(seconds))

    class FailingRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 17, log_path, message="runtime failed")

    run = SessionSupervisor(engine, FailingRuntime(), timeout=1, max_attempts=1, backoff=2.0).run_step(
        "work", model="test", project=tmp_path
    )
    assert run.outcome == SessionOutcome.STEP_RESTARTED
    # attempt=1 exhausted, step_restart → backoff * max(attempt, max_attempts) * 2 = 2 * 1 * 2
    assert slept == [4.0]


def test_subagent_stop_hook_accepts_pydantic_verdict(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    environment = os.environ.copy()
    environment.update(
        {
            "LOOP_ACTIVE": "1",
            "EPIC_LOOP": "1",
            "LOOP_WORKFLOW_HOOKS": "loop",
            "PROJECT_ROOT": str(tmp_path),
            "DEV_HUB": str(paths.hub),
        }
    )
    payload = {
        "cwd": str(tmp_path),
        "agent_type": "verify-implement",
        "last_assistant_message": _verdict_message(cursor),
    }
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parents[2] / "harness/hooks/subagent-stop.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=environment,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    hook_payload = json.loads(result.stdout)
    assert hook_payload["ok"] is True
    assert hook_payload["continue"] is False
    assert hook_payload["transition"]["reason"] == "subagent-stop:verify-implement:PASS"
    assert engine.store.read().step_id == "s02"


def test_subagent_start_hook_injects_cursor_identity(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    environment = os.environ.copy()
    environment.update(
        {
            "LOOP_ACTIVE": "1",
            "EPIC_LOOP": "1",
            "LOOP_WORKFLOW_HOOKS": "loop",
            "PROJECT_ROOT": str(tmp_path),
            "DEV_HUB": str(paths.hub),
        }
    )
    payload = {
        "cwd": str(tmp_path),
        "agent_type": "verify-implement",
        "prompt": "check the implementation and return the gate verdict",
    }
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parents[2] / "harness/hooks/subagent-start.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=environment,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    hook_payload = json.loads(result.stdout)
    context = hook_payload["hookSpecificOutput"]["additionalContext"]
    assert f"GATE_IDENTITY session_id={cursor.session_id} epic_id=E1 step_id=s01" in context
    assert "boundary validates" in context
    assert "Unknown top-level and payload keys are rejected" in context


def test_boundary_accepts_gate_without_child_validator(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": _verdict_message(cursor),
        }
    )
    assert action.ok
    assert engine.store.read().step_id == "s02"


def test_boundary_fills_omitted_gate_metadata_from_live_cursor(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    action = SubagentLifecycle(paths).stop(
        {
            "cwd": str(tmp_path),
            "agent_type": "verify-implement",
            "last_assistant_message": (
                '```json\n{"schema":"loop-result/v1","kind":"gate","outcome":"pass","payload":{"blockers":[]}}\n```'
            ),
        }
    )
    assert action.ok
    assert engine.store.read().step_id == "s02"


def test_native_validator_accepts_repair_result_schema(tmp_path: Path) -> None:
    seed_project(tmp_path)
    cursor = LoopEngine(LoopPaths(project=tmp_path, hub=tmp_path / "hub")).store.read()
    assert cursor is not None
    payload = _repair_payload(
        cursor,
        outcome="partial",
        fixed_blockers=["scope"],
        remaining_blockers=["tests"],
        recorded_at="2026-09-18T19:00:00+00:00",
        parent_evidence_id="evidence-1",
    )
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).parents[2] / "bin/loop.py"),
            "validate",
            "--project",
            str(tmp_path),
            "--schema",
            SCHEMA_LOOP_RESULT,
            "--payload",
            json.dumps(payload),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["valid"] is True
def test_codex_uses_omniroute_wrapper_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wrapper = tmp_path / "codex" / "bin" / "codex-omniroute.sh"
    write(wrapper, "#!/usr/bin/env bash\n")
    wrapper.chmod(0o755)
    monkeypatch.delenv("CODEX_BIN", raising=False)
    monkeypatch.setenv("CODEX_USE_OMNIROUTE", "1")
    monkeypatch.setenv("DEV_HUB", str(tmp_path))

    assert CodexRuntime().executable() == str(wrapper)


def test_codex_can_explicitly_disable_omniroute(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEX_BIN", raising=False)
    monkeypatch.setenv("CODEX_USE_OMNIROUTE", "0")
    assert CodexRuntime().executable() == shutil.which("codex")


def test_codex_command_uses_native_headless_contract(tmp_path: Path) -> None:
    command = CodexRuntime().command("do work", model="model", project=tmp_path)

    assert command[1:7] == [
        "exec",
        "--json",
        "--dangerously-bypass-approvals-and-sandbox",
        "--dangerously-bypass-hook-trust",
        "--cd",
        str(tmp_path),
    ]
    assert "--ephemeral" not in command
    assert "--enable" not in command
    assert "-c" not in command
    assert command[-1] == "do work"


def test_codex_runtime_uses_canonical_generated_agent_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = tmp_path / "hub"
    (hub / ".codex" / "agents").mkdir(parents=True)
    monkeypatch.setenv("DEV_HUB", str(hub))

    environment = CodexRuntime().environment(tmp_path / "project")

    assert environment["CODEX_HOME"] == str(hub / ".codex")


def test_codex_records_native_file_change_in_boundary_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seed_project(tmp_path)
    cursor = LoopEngine(paths).start("E1")
    monkeypatch.setenv("DEV_HUB", str(paths.hub))
    changed = tmp_path / "src" / "changed.rs"
    write(changed, "pub fn changed() {}\n")
    runtime = CodexRuntime(progress=False)
    runtime._progress_started(tmp_path, "")

    runtime._record_codex_file_changes(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "file_change",
                    "changes": [{"path": str(changed)}],
                },
            }
        )
    )

    assert runtime._collab_lifecycle is not None
    assert runtime._collab_lifecycle.engine.boundary.touched_paths(cursor) == ["src/changed.rs"]


def test_codex_command_passes_effort_override_before_exec(tmp_path: Path) -> None:
    command = CodexRuntime(effort="medium").command("do work", model="agy/gemini-3.8-flash-tiered", project=tmp_path)

    assert command[1:3] == ["-c", 'model_reasoning_effort="medium"']
    assert command[3] == "exec"
    assert "--model" in command
    assert command[command.index("--model") + 1] == "agy/gemini-3.8-flash-tiered"
    assert command.index("-c") < command.index("exec")
    assert command[-1] == "do work"


def test_codex_renders_compact_progress_events() -> None:
    runtime = CodexRuntime()
    started = runtime._progress_line(
        json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": "rg -n foo src"}})
    )
    completed = runtime._progress_line(
        json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "apply_patch < patch", "status": "completed", "exit_code": 0},
            }
        )
    )

    assert started == "  • read  rg -n foo src"
    assert completed == "  ✓ write finished (exit=0)"


def test_codex_progress_seen_ignores_reasoning_but_accepts_observable_work() -> None:
    cmd_chunk = json.dumps(
        {"type": "item.started", "item": {"type": "command_execution", "command": "rg foo"}}
    )
    reasoning_chunk = json.dumps(
        {"type": "item.completed", "item": {"type": "reasoning", "text": "Designing payment webhook"}}
    )
    file_chunk = json.dumps(
        {"type": "item.completed", "item": {"type": "file_change", "changes": []}}
    )
    silence = '{"type":"thread.started","thread_id":"t1"}\n'

    progressed, _ = _progress_seen("", cmd_chunk + "\n", mode="codex_json")
    assert progressed is True
    progressed, _ = _progress_seen("", reasoning_chunk + "\n", mode="codex_json")
    assert progressed is False
    progressed, _ = _progress_seen("", file_chunk + "\n", mode="codex_json")
    assert progressed is True
    progressed, _ = _progress_seen("", silence, mode="codex_json")
    assert progressed is False
    # Split reasoning JSON remains non-progress once the item arrives.
    head, tail = '{"type": "ite', 'm.completed", "item": {"type": "reasoning", "text": "x"}}\n'
    progressed, carry = _progress_seen("", head, mode="codex_json")
    assert progressed is False
    progressed, _ = _progress_seen(carry, tail, mode="codex_json")
    assert progressed is False


def test_codex_recovers_missing_native_agent_type_from_live_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seed_project(tmp_path)
    monkeypatch.setenv("DEV_HUB", str(paths.hub))
    engine = LoopEngine(paths)
    engine.start("E1")
    runtime = CodexRuntime()
    runtime._progress_started(tmp_path, "")

    rendered = runtime._progress_line(
        json.dumps(
            {
                "type": "item.started",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "spawn_agent",
                    "prompt": "GATE_IDENTITY session_id=session-1 epic_id=E1 step_id=s01",
                    "receiver_thread_ids": ["thread-1"],
                },
            }
        )
    )

    assert rendered is not None
    assert "managed child spawn denied" in rendered
    assert "checklist_ref_mismatch" in rendered


def test_cursor_lock_reentrant_allows_latest_event_during_transact(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    engine.record_event(
        {
            "event": "managed_child_spawn_rejected",
            "agent_id": "verify-implement",
            "expected_agent_id": "verify-implement",
            "errors": ["managed child spawn denied: prompt_empty"],
            "diagnostic_codes": ["managed_child_spawn_rejected", "prompt_empty"],
        }
    )

    def planner(current, transaction):
        # Nested store.latest_event used to deadlock under a second flock.
        rejected = engine.store.latest_event("managed_child_spawn_rejected")
        assert rejected is not None
        body = engine._render_body(current)
        assert "GATE CLOSE CONTRACT" in body
        return TransactionPlan(
            current,
            {"event": "machine_status_flushed"},
            (transaction.mutation(paths.active_context, body),),
        )

    result = engine.store.transact(planner)
    assert result.changed is True
    assert "GATE CLOSE CONTRACT" in paths.active_context.read_text(encoding="utf-8")


@pytest.mark.parametrize("agent_type", [None, "worker", "default"])
def test_native_coding_worker_can_work_without_becoming_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent_type: str | None
) -> None:
    paths = seed_project(tmp_path)
    monkeypatch.setenv("DEV_HUB", str(paths.hub))
    engine = LoopEngine(paths)
    engine.start("E1")
    runtime = CodexRuntime()
    runtime._progress_started(tmp_path, "")

    rendered = runtime._progress_line(
        json.dumps(
            {
                "type": "item.started",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "spawn_agent",
                    "agent_type": agent_type,
                    "prompt": (
                        "You are a worker on epic E1, step s01. TASK: wire batch 1 into "
                        "src/domain/indicator.rs. Edit ONLY that file. Never revert peers."
                    ),
                    "receiver_thread_ids": ["thread-worker-1"],
                },
            }
        )
    )

    assert rendered is not None
    assert "subagent spawn type=worker" in rendered
    assert "thread-worker-1" not in runtime._denied_spawn_threads
    cursor = engine.store.read()
    spoofed = _gate_result(
        schema=SCHEMA_LOOP_RESULT,
        agent_id="verify-implement",
        verdict="PASS",
        step_id=cursor.step_id,
        session_id=cursor.session_id,
        epic_id=cursor.epic_id,
        recorded_at="2026-09-18T18:59:00+00:00",
    )
    message = "```json\n" + spoofed.model_dump_json() + "\n```"
    assert runtime._child_verdict("thread-worker-1", "worker", message) is None
    result = SubagentLifecycle(paths).stop({"agent_type": "worker", "last_assistant_message": message})
    assert result.reason == "non_gate_subagent"
    runtime._collab_agents.pop("thread-worker-1")
    assert runtime._resolve_collab_child_label({}, "thread-worker-1", {}, message) == "worker"
    assert runtime._child_verdict("thread-worker-1", "worker", message) is None
    assert engine.store.read() == cursor


def test_implement_worker_does_not_bypass_gate_or_repair_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seed_project(tmp_path)
    lifecycle = SubagentLifecycle(paths)
    with pytest.raises(TransitionError, match="non_gate_collab_spawn"):
        lifecycle.guard_native_spawn("verify-implement", "You are a worker; edit the code")
    with pytest.raises(TransitionError, match="non_gate_collab_spawn"):
        lifecycle.guard_native_spawn("unknown", "Verify implementation")
    monkeypatch.setattr(lifecycle, "_required_recovery_agent", lambda cursor: ("verify-implement", "product FAIL"))
    lifecycle.guard_native_spawn("worker", "Edit the reported blocker")
    assert lifecycle.is_implement_worker("worker", "GATE_IDENTITY session_id=example; edit the blocker")
    monkeypatch.setattr(lifecycle, "_required_recovery_agent", lambda cursor: ("gate-repair", "protocol"))
    assert not lifecycle.is_implement_worker("worker", "Edit the code")
    with pytest.raises(TransitionError, match="expected agent_type=gate-repair"):
        lifecycle.guard_native_spawn("worker", "Edit the code")


def test_native_null_prompt_spawn_denied_as_prompt_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = seed_project(tmp_path)
    monkeypatch.setenv("DEV_HUB", str(paths.hub))
    engine = LoopEngine(paths)
    engine.start("E1")
    runtime = CodexRuntime()
    runtime._progress_started(tmp_path, "")

    rendered = runtime._progress_line(
        json.dumps(
            {
                "type": "item.started",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "spawn_agent",
                    "prompt": None,
                    "receiver_thread_ids": ["thread-null"],
                },
            }
        )
    )

    assert rendered is not None
    assert "prompt_empty" in rendered
    assert "managed child spawn denied" in rendered


def test_checklist_fields_ignore_gate_identity_ids() -> None:
    from loop.kernel.lifecycle import _checklist_fields_from_prompt

    prompt = "\n".join(
        [
            "GATE_IDENTITY:",
            "session_id=session-abc",
            "epic_id=T-AS-015-robots-vvts-indicators-remaining",
            "step_id=s02",
            "id=should-not-win",
            "",
            "CHECKLIST_REF (verbatim):",
            "CHECKLIST_REF id=feature:app:E1:s02 source=memory-bank/app/plan/E1/yaml/steps/s02.yaml "
            "digest=sha256:abc evidence_class=implement_evidence",
            "",
            "ALLOW READ:",
            "- memory-bank/app/plan/E1/yaml/steps/s02.yaml",
        ]
    )
    values = _checklist_fields_from_prompt(prompt)
    assert values["id"] == "feature:app:E1:s02"
    assert values["source"] == "memory-bank/app/plan/E1/yaml/steps/s02.yaml"
    assert values["digest"] == "sha256:abc"
    assert values["evidence_class"] == "implement_evidence"


def test_codex_progress_reports_errors_without_raw_json() -> None:
    runtime = CodexRuntime()
    rendered = runtime._progress_line(json.dumps({"type": "error", "message": "metadata fallback"}))

    assert rendered == "  ! metadata fallback"
    assert "{\"type\"" not in rendered


def test_codex_renders_subagent_state_and_json_verdict() -> None:
    runtime = CodexRuntime()
    verdict = (
        "```json\n"
        '{"schema":"loop-result/v1","agent_id":"verify-implement",'
        '"verdict":"PASS"}\n'
        "```"
    )
    rendered = runtime._progress_line(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "wait",
                    "agents_states": {
                        "thread-1": {"status": "completed", "message": verdict}
                    },
                },
            }
        )
    )

    assert "subagent verify-implement id=thread-1 status=completed" in rendered
    assert "loop-result/v1" in rendered
    assert '"verdict":"PASS"' in rendered


def test_codex_does_not_submit_intermediate_child_message_as_verdict(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    runtime = CodexRuntime()
    runtime._progress_started(tmp_path, "")
    rendered = runtime._progress_line(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "wait",
                    "agents_states": {
                        "thread-1": {"status": "completed", "message": "Проверяю файлы и формирую verdict."}
                    },
                },
            }
        )
    )

    assert rendered is not None
    assert "verdict hook error" not in rendered
    assert "verdict_json_fence_missing" not in rendered
    assert '"event": "verdict_rejected"' not in paths.events.read_text(encoding="utf-8")


def test_codex_subagent_pass_is_applied_to_new_kernel(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    runtime = CodexRuntime()
    runtime._progress_started(tmp_path, "")
    runtime._collab_lifecycle = SubagentLifecycle(paths)
    message = _verdict_message(cursor)

    rendered = runtime._progress_line(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "wait",
                    "agents_states": {
                        "thread-1": {"status": "completed", "message": message}
                    },
                },
            }
        )
    )

    assert "verdict verify-implement=PASS -> IMPLEMENT/s02" in rendered
    assert engine.store.read().step_id == "s02"


def test_runtime_captures_child_output_without_polluting_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    class TestRuntime(Runtime):
        name = "test"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            script = (
                "from pathlib import Path\n"
                "import time\n"
                "print('runtime-start', flush=True)\n"
                "while not Path('release').exists(): time.sleep(0.01)\n"
                "print('runtime-end', flush=True)\n"
            )
            return [sys.executable, "-u", "-c", script]

    result: list[object] = []
    thread = threading.Thread(
        target=lambda: result.append(
            TestRuntime().run(
                "prompt",
                model="model",
                project=tmp_path,
                log_path=tmp_path / "session.log",
                timeout=5,
            )
        ),
        daemon=True,
    )
    thread.start()
    (tmp_path / "release").write_text("release\n", encoding="utf-8")
    thread.join(timeout=3)

    assert not thread.is_alive()
    assert result and result[0].exit_code == 0
    assert capsys.readouterr().out == ""
    log = (tmp_path / "session.log").read_text(encoding="utf-8")
    assert "runtime-start" in log
    assert "runtime-end" in log


def test_runtime_can_write_progress_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    class ProgressRuntime(Runtime):
        def _progress_line(self, line: str) -> str | None:
            return f"event: {line}"

    runtime = ProgressRuntime(progress_stream=sys.stderr)
    runtime._emit_progress("working\n")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "event: working\n"


def test_runtime_heartbeat_elapsed_and_idle_timeout_are_recorded(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    class SilentRuntime(Runtime):
        name = "silent"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            return [sys.executable, "-u", "-c", "import time; time.sleep(3)"]

    result = SilentRuntime(
        LoopSettings(
            status_heartbeat=1,
            stream_idle_timeout=1,
            session_kill_grace=1,
        )
    ).run(
        "prompt",
        model="model",
        project=tmp_path,
        log_path=tmp_path / "session-silent.log",
        timeout=3,
    )

    assert result.exit_code == 124
    assert result.idle_timed_out is True
    assert result.timed_out is False
    assert result.hung is True
    assert result.elapsed_sec >= 1
    assert result.heartbeat_count >= 1
    captured = capsys.readouterr().out
    assert "heartbeat:" in captured
    assert "idle timeout:" in captured
    log = (tmp_path / "session-silent.log").read_text(encoding="utf-8")
    assert "SESSION_HEARTBEAT" in log
    assert "SESSION_IDLE_TIMEOUT" in log
    assert "SESSION_END" in log


def test_runtime_abandons_wait_after_managed_gate_end(tmp_path: Path) -> None:
    """SESSION_END_REQUESTED must leave the select loop (no exited+collab hang)."""

    class StickyRuntime(Runtime):
        name = "sticky-end"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            # Emit one line then sleep; parent kills on end-session request.
            return [
                sys.executable,
                "-u",
                "-c",
                "import time; print('gate-done', flush=True); time.sleep(120)",
            ]

        def _emit_progress(self, text: str, *, final: bool = False) -> None:
            super()._emit_progress(text, final=final)
            if "gate-done" in text:
                self._end_session_requested = True

    started = time.monotonic()
    result = StickyRuntime(
        LoopSettings(status_heartbeat=1, session_kill_grace=1)
    ).run(
        "prompt",
        model="model",
        project=tmp_path,
        log_path=tmp_path / "session-end-abandon.log",
        timeout=60,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 20, f"hung after end-session: elapsed={elapsed:.1f}s"
    assert result.elapsed_sec < 20
    log = (tmp_path / "session-end-abandon.log").read_text(encoding="utf-8")
    assert "SESSION_END_REQUESTED" in log
    assert "SESSION_WAIT_ABANDON" in log
    assert "SESSION_END" in log
    # Must not keep heartbeating as exited+collab for minutes.
    exited_heartbeats = [
        line for line in log.splitlines() if "state=exited" in line and "SESSION_HEARTBEAT" in line
    ]
    assert len(exited_heartbeats) <= 2


def test_runtime_reaps_leftover_process_group_after_success(tmp_path: Path) -> None:
    """Parent exit must not leave nested children holding sockets open."""
    child_pid_path = tmp_path / "orphan.pid"
    script = tmp_path / "leave_child.py"
    script.write_text(
        "\n".join(
            [
                "import os, signal, sys, time",
                "signal.signal(signal.SIGHUP, signal.SIG_IGN)",
                "pid = os.fork()",
                "if pid == 0:",
                "    signal.signal(signal.SIGHUP, signal.SIG_IGN)",
                "    open(sys.argv[1], 'w', encoding='utf-8').write(str(os.getpid()))",
                "    time.sleep(60)",
                "    os._exit(0)",
                "sys.exit(0)",
                "",
            ]
        ),
        encoding="utf-8",
    )

    class LeaveChildRuntime(Runtime):
        name = "leave-child"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            return [sys.executable, str(script), str(child_pid_path)]

    result = LeaveChildRuntime(LoopSettings(session_kill_grace=1)).run(
        "prompt",
        model="model",
        project=tmp_path,
        log_path=tmp_path / "session-reap.log",
        timeout=10,
    )

    assert result.exit_code == 0
    assert child_pid_path.exists()
    orphan_pid = int(child_pid_path.read_text(encoding="utf-8").strip())
    # Give the reaper a moment, then the leftover child must be gone.
    deadline = time.time() + 2
    alive = True
    while time.time() < deadline:
        try:
            os.kill(orphan_pid, 0)
        except OSError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False
    log = (tmp_path / "session-reap.log").read_text(encoding="utf-8")
    assert "SESSION_END" in log
    assert "SESSION_REAP" in log


def test_runtime_idle_timeout_applies_after_subagent_wait_completes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """After wait completes, collaboration must not block idle forever (pre-collab semantics)."""

    class CollabThenSilentRuntime(Runtime):
        name = "collab-then-silent"
        progress_mode = "codex_json"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            # Emit spawn+wait completed, then go silent (Codex keep-alive mimic).
            payload_spawn = json.dumps(
                {
                    "type": "item.started",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "spawn_agent",
                        "receiver_thread_ids": ["thr-idle"],
                        "status": "in_progress",
                    },
                }
            )
            payload_wait = json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "wait",
                        "receiver_thread_ids": ["thr-idle"],
                        "agents_states": {"thr-idle": {"status": "completed"}},
                        "status": "completed",
                    },
                }
            )
            script = (
                "import time\n"
                f"print({payload_spawn!r}, flush=True)\n"
                "time.sleep(0.3)\n"
                f"print({payload_wait!r}, flush=True)\n"
                "time.sleep(30)\n"
            )
            return [sys.executable, "-u", "-c", script]

    started = time.monotonic()
    result = CollabThenSilentRuntime(
        LoopSettings(
            status_heartbeat=1,
            stream_idle_timeout=2,
            session_kill_grace=1,
        )
    ).run(
        "prompt",
        model="model",
        project=tmp_path,
        log_path=tmp_path / "session-collab-idle.log",
        timeout=30,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 15, f"collab blocked idle: elapsed={elapsed:.1f}s"
    assert result.idle_timed_out is True
    assert result.exit_code == 124
    log = (tmp_path / "session-collab-idle.log").read_text(encoding="utf-8")
    assert "SESSION_COLLAB_COMPLETE" in log
    assert "SESSION_IDLE_TIMEOUT" in log


def test_inflight_tool_state_tracks_command_execution() -> None:
    started = {
        "type": "item.started",
        "item": {
            "id": "item_cmd",
            "type": "command_execution",
            "command": "make local.up",
        },
    }
    pending, done = _inflight_tool_state(json.dumps(started), set())
    assert pending == {"item_cmd"}
    assert done is False

    completed = {
        "type": "item.completed",
        "item": {
            "id": "item_cmd",
            "type": "command_execution",
            "command": "make local.up",
            "status": "completed",
            "exit_code": 0,
        },
    }
    pending, done = _inflight_tool_state(json.dumps(completed), pending)
    assert pending == set()
    assert done is True


def test_runtime_suppresses_idle_while_command_execution_runs(tmp_path: Path) -> None:
    """Long silent shell (make local.*) must not burn stream_idle_timeout."""

    class LongCommandRuntime(Runtime):
        name = "long-cmd"
        progress_mode = "codex_json"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            started = json.dumps(
                {
                    "type": "item.started",
                    "item": {
                        "id": "item_make",
                        "type": "command_execution",
                        "command": "make local.up",
                    },
                }
            )
            completed = json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_make",
                        "type": "command_execution",
                        "command": "make local.up",
                        "status": "completed",
                        "exit_code": 0,
                    },
                }
            )
            script = (
                "import time\n"
                f"print({started!r}, flush=True)\n"
                "time.sleep(3.5)\n"
                f"print({completed!r}, flush=True)\n"
                "print('done', flush=True)\n"
            )
            return [sys.executable, "-u", "-c", script]

    result = LongCommandRuntime(
        LoopSettings(
            status_heartbeat=1,
            stream_idle_timeout=1,
            session_kill_grace=1,
        )
    ).run(
        "prompt",
        model="model",
        project=tmp_path,
        log_path=tmp_path / "session-long-cmd.log",
        timeout=20,
    )

    assert result.idle_timed_out is False
    assert result.exit_code == 0
    log = (tmp_path / "session-long-cmd.log").read_text(encoding="utf-8")
    assert "command_execution wait (idle suppressed)" in log
    assert "SESSION_TOOL_COMPLETE" in log
    assert "SESSION_IDLE_TIMEOUT" not in log


def test_collaboration_state_clears_pending_when_wait_completes() -> None:
    """Wait completion clears pending so the idle watchdog can resume."""
    spawn = {
        "type": "item.started",
        "item": {
            "type": "collab_tool_call",
            "tool": "spawn_agent",
            "receiver_thread_ids": ["thr-1"],
        },
    }
    pending, done = _collaboration_state(json.dumps(spawn), set())
    assert pending == {"thr-1"}
    assert done is False

    wait_done = {
        "type": "item.completed",
        "item": {
            "type": "collab_tool_call",
            "tool": "wait",
            "receiver_thread_ids": ["thr-1"],
            "agents_states": {"thr-1": {"status": "completed"}},
        },
    }
    pending, done = _collaboration_state(json.dumps(wait_done), pending)
    assert pending == set()
    assert done is True


def test_collaboration_state_preserves_pending_on_empty_wait() -> None:
    pending = {"thr-2"}
    wait_done = {
        "type": "item.completed",
        "item": {
            "type": "collab_tool_call",
            "tool": "wait",
            "receiver_thread_ids": ["thr-2"],
        },
    }
    pending, done = _collaboration_state(json.dumps(wait_done), pending)
    assert pending == {"thr-2"}
    assert done is False


def test_collaboration_state_empty_wait_churn_keeps_child_pending() -> None:
    pending = {"thr-stall"}
    empty_wait = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "collab_tool_call",
                "tool": "wait",
                "receiver_thread_ids": [],
                "agents_states": {},
                "status": "completed",
            },
        }
    )
    for _ in range(3):
        pending, done = _collaboration_state(empty_wait, pending)
        assert pending == {"thr-stall"}
        assert done is False


def test_collaboration_state_spawn_completed_keeps_pending_while_child_runs() -> None:
    pending, done = _collaboration_state(
        json.dumps(
            {
                "type": "item.started",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "spawn_agent",
                    "receiver_thread_ids": ["thr-3"],
                },
            }
        ),
        set(),
    )
    assert done is False
    pending, done = _collaboration_state(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "collab_tool_call",
                    "tool": "spawn_agent",
                    "receiver_thread_ids": ["thr-3"],
                },
            }
        ),
        pending,
    )
    assert pending == {"thr-3"}
    assert done is False


def test_collaboration_state_spawn_and_wait_same_chunk_marks_wave_done() -> None:
    chunk = "\n".join(
        [
            json.dumps(
                {
                    "type": "item.started",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "spawn_agent",
                        "receiver_thread_ids": ["thr-4"],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "wait",
                        "receiver_thread_ids": ["thr-4"],
                        "agents_states": {"thr-4": {"status": "completed"}},
                    },
                }
            ),
        ]
    )
    pending, done = _collaboration_state(chunk, set())
    assert pending == set()
    assert done is True


def test_runtime_waits_until_parent_timeout_without_collab_watchdog(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Empty wait churn must not create a separate collaboration retry."""

    class HungChildRuntime(Runtime):
        name = "hung-child"
        progress_mode = "codex_json"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            spawn = json.dumps(
                {
                    "type": "item.started",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "spawn_agent",
                        "receiver_thread_ids": ["thr-stall"],
                        "status": "in_progress",
                    },
                }
            )
            empty_wait = json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "wait",
                        "receiver_thread_ids": [],
                        "agents_states": {},
                        "status": "completed",
                    },
                }
            )
            script = (
                "import time\n"
                f"print({spawn!r}, flush=True)\n"
                "for _ in range(40):\n"
                f"    print({empty_wait!r}, flush=True)\n"
                "    time.sleep(0.25)\n"
                "time.sleep(60)\n"
            )
            return [sys.executable, "-u", "-c", script]

    started = time.monotonic()
    result = HungChildRuntime(
        LoopSettings(
            status_heartbeat=1,
            stream_idle_timeout=30,
            session_kill_grace=1,
        )
    ).run(
        "prompt",
        model="model",
        project=tmp_path,
        log_path=tmp_path / "session-collab-wait.log",
        timeout=2,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 15, f"parent timeout too slow: elapsed={elapsed:.1f}s"
    assert result.exit_code == 124
    assert result.timed_out is True
    assert result.hung is False
    assert result.message == "session timeout"
    log = (tmp_path / "session-collab-wait.log").read_text(encoding="utf-8")
    assert "SESSION_COLLAB_CHILD_STALL" not in log
    assert "SESSION_COLLAB_WAIT_TIMEOUT" not in log
    captured = capsys.readouterr().out
    assert "child stall" not in captured


def test_exhausted_provider_429_stops_collaboration_wait_and_halts(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    gate_prompt = _gate_protocol(cursor, tmp_path, "verify-implement", engine=engine).replace(
        "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
        checklist_prompt_block(
            tmp_path,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            agent_id="verify-implement",
            kind=cursor.kind,
        ),
    )

    class RateLimitedChildRuntime(Runtime):
        name = "rate-limited-child"
        progress_mode = "codex_json"

        def executable(self) -> str:
            return sys.executable

        def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
            spawn = json.dumps(
                {
                    "type": "item.started",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "spawn_agent",
                        "agent_type": "verify-implement",
                        "prompt": gate_prompt,
                        "receiver_thread_ids": ["thr-rate-limit"],
                        "status": "in_progress",
                    },
                }
            )
            warning = (
                'WARN responses_retry error_kind="retry_limit" '
                "http_status_code=429"
            )
            script = (
                "import time\n"
                f"print({spawn!r}, flush=True)\n"
                "time.sleep(0.1)\n"
                f"print({warning!r}, flush=True)\n"
                "time.sleep(20)\n"
            )
            return [sys.executable, "-u", "-c", script]

    runtime = RateLimitedChildRuntime(
        LoopSettings(
            status_heartbeat=1,
            stream_idle_timeout=1,
            session_kill_grace=1,
        ),
        progress=False,
    )
    run = SessionSupervisor(
        engine, runtime, timeout=4, max_attempts=3, backoff=0
    ).run_step("work", model="test-model", project=tmp_path, session_id=cursor.session_id)

    assert run.outcome == SessionOutcome.RUNTIME_FAILURE
    assert run.result is not None
    assert run.result.elapsed_sec < 3
    assert run.result.timed_out is False
    assert run.result.message == "provider rate limit detected (HTTP 429)"
    halted = engine.store.read()
    assert halted is not None
    assert halted.status == CursorStatus.HALTED
    assert halted.failure is not None
    assert halted.failure.code == "provider_rate_limited"
    assert '"event": "retry"' not in paths.events.read_text(encoding="utf-8")

def test_context_sync_rejected_recovery_respawns_sync_only(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    _seed_context_sync(tmp_path)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    assert engine.qa_context_sync_pending(cursor)
    engine.record_event(
        {
            "event": "context_sync_rejected",
            "agent_id": "context-sync",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "diagnostic_codes": ["verdict_json_fence_missing"],
            "errors": ["verdict_json_fence_missing"],
        }
    )
    recovery = _gate_recovery_prompt(cursor, engine)
    assert "context-sync handoff was REJECTED" in recovery
    assert "Respawn ONLY agent_type=context-sync" in recovery
    assert "NOT gate-repair" in recovery
    assert "verify-qa" in recovery


def test_context_sync_rejection_survives_session_rotation(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    write(tmp_path / "memory-bank/app/qa/E1/qa-20260921-pass.yaml", "schema: epic-qa/v1\nqa_result: pass\n")
    _seed_context_sync(tmp_path)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and engine.qa_context_sync_pending(cursor)
    engine.record_event(
        {
            "event": "context_sync_rejected",
            "agent_id": "context-sync",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
        }
    )

    class OkNoFinishRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("test", 0, log_path)

    run = SessionSupervisor(engine, OkNoFinishRuntime(), timeout=1, max_attempts=3, backoff=0).run_step(
        "sync only", model="test", project=tmp_path, session_id=cursor.session_id
    )
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["gate_close_continue"] is True
    assert retry["details"]["recovery_agent"] == "context-sync"
    rotated = engine.store.read()
    assert rotated is not None
    recovery = _gate_recovery_prompt(rotated, engine)
    assert "Respawn ONLY agent_type=context-sync" in recovery
    assert "FORBIDDEN spawn verify-qa" in recovery
    sync = engine.complete_context_sync(
        _sync_result(
            schema=SCHEMA_LOOP_RESULT,
            agent_id="context-sync",
            epic_id=rotated.epic_id,
            status="done",
            sync_path="memory-bank/app/context-sync/E1/sync-20260920-current.md",
            session_id=rotated.session_id,
            recorded_at="2026-09-21T00:01:00+00:00",
        )
    )
    assert sync.event == "context_sync_completed"
    assert engine.store.read().status == CursorStatus.COMPLETE


def test_qa_new_artifact_recovery_beats_stale_context_sync_reject(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = engine.store.read()
    assert cursor is not None and cursor.phase == "QA"
    engine.record_event(
        {
            "event": "qa_gate_repair_required",
            "agent_id": "verify-qa",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "reason": "qa_new_artifact_required",
            "diagnostic_codes": ["qa_gate_repair_required"],
            "errors": ["cannot accept QA PASS: qa_new_artifact_required"],
        }
    )
    engine.record_event(
        {
            "event": "context_sync_rejected",
            "agent_id": "context-sync",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "diagnostic_codes": ["context_sync_transition_rejected"],
            "errors": ["context-sync requires accepted GATE_VERDICT=PASS from verify-qa"],
        }
    )
    assert not engine.qa_context_sync_pending(cursor)
    recovery = _gate_recovery_prompt(cursor, engine)
    assert "qa_new_artifact_required" in recovery
    assert "NEW dated" in recovery or "NEW qa-*.yaml" in recovery
    assert "FORBIDDEN spawn context-sync" in recovery
    assert "Respawn ONLY agent_type=context-sync" not in recovery
    lifecycle = SubagentLifecycle(paths)
    with pytest.raises(TransitionError, match="qa_new_artifact_required|expected agent_type=verify-qa"):
        lifecycle.start_context(
            {
                "cwd": str(tmp_path),
                "agent_type": "context-sync",
                "prompt": "agent_type=context-sync",
            }
        )


def test_gate_rejects_narrative_extras() -> None:
    identity = BoundaryIdentity("session-x", "E1", "DECOMPOSE", "verify-decompose")
    result = validate_boundary(
        SCHEMA_LOOP_RESULT,
        {
            "schema": SCHEMA_LOOP_RESULT,
            "kind": "gate",
            "outcome": "pass",
            "agent_id": "verify-decompose",
            "step_id": "DECOMPOSE",
            "session_id": "session-x",
            "epic_id": "E1",
            "recorded_at": "2026-01-01T00:00:00Z",
            "payload": {"blockers": []},
            "reason": "narrative must not restart DECOMPOSE",
            "evidence": ["noise"],
            "gate": "DECOMPOSE",
        },
        identity=identity,
    )
    assert not result.valid
    assert "schema_extra_forbidden" in result.diagnostic_codes
