from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from loop.kernel.engine import LoopEngine
from loop.kernel.index import Step, implement_path
from loop.kernel.model import CursorStatus
from loop.kernel.store import LoopPaths
from loop.kernel.verdict import (
    ContextSyncResult,
    GateVerdict,
    SCHEMA_CONTEXT_SYNC_RESULT,
    SCHEMA_GATE_VERDICT,
)


ROOT = Path(__file__).resolve().parents[2]


ROLE_CASES = (
    ("back", "BACK", "back_developer"),
    ("front", "FRONT", "front_developer"),
    ("app", "APP", "app_developer"),
)


def _write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def _decompose_shard(role: str, prefix: str, epic_id: str) -> str:
    if role == "app":
        return f"""schema: epic-decompose/v1
role: app
step_id: s01
plan_id: {epic_id}
title: parity step
next_phase: APP IMPLEMENT
goal: role lifecycle parity
plan_contract:
  fr_ids: []
  ac_ids: [AC-001]
  nouns: [role lifecycle]
  layout_paths: [implementation/app.txt]
  ac_quotes: ["AC-001: role lifecycle parity"]
  plan_jumps: []
context:
  consumes: []
  produces:
    - path: implementation/app.txt
      reason: lifecycle parity evidence
files:
  - implementation/app.txt
as_built: []
delta:
  - exercise app lifecycle
deletes: []
out_of_scope: []
skills:
  impl:
    - test
checkpoints:
  - id: cp1
    criterion: parity command is executable
    verify: python3 -c "print('parity')"
verify:
  - python3 -c "print('parity')"
tdd:
  - red
  - green
"""
    return f"""schema: epic-decompose/v1
role: {role}
step_id: s01
plan_id: {epic_id}
title: parity step
next_phase: {prefix} IMPLEMENT
goal: role lifecycle parity
plan_contract: {{}}
context: {{}}
files: []
as_built: []
delta: []
deletes: []
out_of_scope: []
skills: {{}}
checkpoints: []
verify: []
tdd: []
"""


def _implement_artifact(root: Path, role: str, epic_id: str) -> Path:
    path = implement_path(
        root,
        role,
        epic_id,
        Step(step_id="s01", status="pending", title="parity step", shard="s01.yaml"),
    )
    payload: dict[str, object] = {
        "schema": "epic-implement/v1",
        "role": role,
        "step_id": "s01",
        "plan_id": epic_id,
        "task_id": epic_id,
        "title": "role parity",
        "date": "2026-11-28",
        "status": "in_progress",
        "done": ["role lifecycle evidence"],
        "files": [f"implementation/{role}.txt"],
        "deletes": [],
        "tests": ["python3 -c \"print('parity')\""],
        "integration_check": ["loop transition"],
        "checkpoints": [
            {"id": "cp1", "criterion": "parity command is executable", "status": "pending"}
        ],
    }
    if role == "app":
        payload["wire_complete"] = {
            "deny_old_proven": True,
            "call_sites": ["implementation/app.txt"],
            "enforce_path": ["implementation/app.txt"],
            "dual_path_rg": ["parity"],
            "instruction_rg": ["parity"],
        }
    _write(path, yaml.safe_dump(payload, sort_keys=False))
    return path


def _gate(engine: LoopEngine, agent_id: str):
    cursor = engine.store.read()
    assert cursor is not None
    payload = {
        "schema": SCHEMA_GATE_VERDICT,
        "agent_id": agent_id,
        "verdict": "PASS",
        "step_id": cursor.step_id,
        "session_id": cursor.session_id,
        "epic_id": cursor.epic_id,
        "recorded_at": "2026-11-28T12:00:00+00:00",
        "blockers": [],
    }
    return engine.accept_verdict(
        GateVerdict.model_validate(payload),
        expected_agent_id=agent_id,
    )


def _qa_artifact(root: Path, role: str, epic_id: str) -> Path:
    path = root / "memory-bank" / role / "qa" / epic_id / "qa-20261128-parity.yaml"
    payload: dict[str, object] = {
        "schema": "app-qa/v1" if role == "app" else "epic-qa/v1",
        "role": role,
        "epic_id": epic_id,
        "verdict": "pass",
    }
    if role == "app":
        payload.update(
            {
                "suite_scope": "app_lanes",
                "charter": {"surfaces_required": ["backend"]},
                "lanes": [
                    {
                        "id": "backend",
                        "required": True,
                        "status": "pass",
                        "command": "python3 -c \"print('parity')\"",
                        "evidence": "backend parity",
                    }
                ],
            }
        )
    _write(path, yaml.safe_dump(payload, sort_keys=False))
    return path


@pytest.mark.parametrize("role,prefix,role_dir", ROLE_CASES)
def test_role_command_workflow_gate_artifact_loop_parity(
    tmp_path: Path,
    role: str,
    prefix: str,
    role_dir: str,
) -> None:
    skill = (ROOT / "harness/claude/skills/role-command/SKILL.md").read_text(encoding="utf-8")
    for mode in ("decompose", "implement", "qa"):
        command = ROOT / "harness/claude/commands" / f"{role}-{mode}.md"
        workflow = ROOT / "harness/cursor/rules" / role_dir / f"workflow-{mode}.mdc"
        gate = ROOT / "harness/cursor/rules" / role_dir / "isolation_rules" / "_lean" / f"{mode}.mdc"
        command_text = command.read_text(encoding="utf-8")
        workflow_text = workflow.read_text(encoding="utf-8")
        gate_text = gate.read_text(encoding="utf-8")

        assert f"{role} {mode.upper()}" in command_text
        assert "role-command/SKILL.md" in command_text
        assert f"workflow-{mode}.mdc" in skill
        assert f"{prefix} {mode.upper()}" in workflow_text
        assert f"isolation_rules/_lean/{mode}.mdc" in workflow_text
        assert gate.is_file()

        artifact_contract = {
            "decompose": ("decompose-index.yaml", "epic-step.yaml"),
            "implement": ("epic-step.yaml", f"memory-bank/{role}/implement"),
            "qa": ("qa-*.yaml", "epic-qa/v1"),
        }[mode]
        combined = f"{workflow_text}\n{gate_text}".lower()
        assert any(token.lower() in combined for token in artifact_contract)

    epic_id = f"PARITY-{prefix}"
    plan = tmp_path / "memory-bank" / role / "plan" / epic_id / "md" / "plan.md"
    plan_text = "# Role parity\n\n- **AC-001:** role lifecycle parity.\n" if role == "app" else "# Role parity\n"
    _write(plan, plan_text)
    index = tmp_path / "memory-bank" / role / "plan" / epic_id / "yaml" / "decompose-index.yaml"
    index_payload: dict[str, object] = {
        "schema": "epic-decompose-index/v1",
        "plan_id": epic_id,
        "epic_id": epic_id,
        "steps": [
            {
                "id": "s01",
                "file": "s01.yaml",
                "title": "parity step",
                "next_phase": f"{prefix} IMPLEMENT",
                "status": "pending",
            }
        ],
    }
    if role == "app":
        index_payload["requirements_coverage"] = [{"id": "AC-001", "step": "s01"}]
    _write(index, yaml.safe_dump(index_payload, sort_keys=False))
    _write(index.parent / "steps" / "s01.yaml", _decompose_shard(role, prefix, epic_id))

    engine = LoopEngine(LoopPaths(project=tmp_path, hub=tmp_path / "hub"))
    cursor = engine.start(epic_id, role=role)
    assert (cursor.role, cursor.phase, cursor.step_id) == (role, "DECOMPOSE", "DECOMPOSE")

    transition = _gate(engine, "verify-decompose")
    assert (transition.phase, transition.step_id) == ("IMPLEMENT", "s01")

    artifact = _implement_artifact(tmp_path, role, epic_id)
    transition = _gate(engine, "verify-implement")
    assert (transition.phase, transition.step_id) == ("QA", "QA")
    assert yaml.safe_load(artifact.read_text(encoding="utf-8"))["status"] == "completed"

    qa_artifact = _qa_artifact(tmp_path, role, epic_id)
    transition = _gate(engine, "verify-qa")
    assert (transition.phase, transition.step_id, transition.status) == (
        "QA",
        "QA",
        CursorStatus.ACTIVE,
    )
    assert qa_artifact.is_file()

    cursor = engine.store.read()
    assert cursor is not None
    sync_path = tmp_path / "memory-bank" / role / "context-sync" / epic_id / "sync-20261128-parity.md"
    _write(sync_path, f"# {role} parity context sync\n")
    transition = engine.complete_context_sync(
        ContextSyncResult(
            schema=SCHEMA_CONTEXT_SYNC_RESULT,
            agent_id="context-sync",
            epic_id=epic_id,
            status="done",
            sync_path=str(sync_path),
            session_id=cursor.session_id,
            recorded_at="2026-11-28T12:00:01+00:00",
        )
    )
    assert (transition.phase, transition.step_id, transition.status) == (
        "DONE",
        "DONE",
        CursorStatus.COMPLETE,
    )
