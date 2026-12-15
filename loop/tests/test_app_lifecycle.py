from __future__ import annotations

import json
from pathlib import Path

import pytest

from loop.kernel.engine import LoopEngine
from loop.kernel.index import Step, implement_path, validate_app_preflight
from loop.kernel.model import CursorStatus
from loop.kernel.store import LoopPaths
from loop.kernel.verdict import (
    ContextSyncResult,
    GateVerdict,
    SCHEMA_LOOP_RESULT,
    SCHEMA_LOOP_RESULT,
)


EPIC_ID = "APP-LIFECYCLE"


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def seed_decompose(root: Path) -> None:
    write(
        root / f"memory-bank/app/plan/{EPIC_ID}/md/plan.md",
        "# APP lifecycle plan\n\n## Acceptance criteria\n\n"
        "- **AC-001:** Contract and UI are both live.\n"
        "- **AC-002:** The wire journey reaches the real contract.\n",
    )
    write(
        root / f"memory-bank/app/plan/{EPIC_ID}/yaml/decompose-index.yaml",
        f"""schema: epic-decompose-index/v1
plan_id: {EPIC_ID}
effort_probe:
  independent_outcomes: 2
  split_seams: 1
split_rationale: The contract and UI/wire journey are independently verifiable.
steps:
  - id: s01
    file: s01-contract.yaml
    title: contract and backend
    next_phase: APP IMPLEMENT
    status: pending
  - id: s02
    file: s02-ui-wire.yaml
    title: UI and wire
    next_phase: APP IMPLEMENT
    status: pending
requirements_coverage:
  - id: AC-001
    step: s01
  - id: AC-002
    step: s02
""",
    )
    shard_template = """schema: epic-decompose/v1
role: app
step_id: {step_id}
plan_id: {epic}
title: {title}
next_phase: APP IMPLEMENT
needs_creative: {needs_creative}
goal: one mixed vertical slice
plan_contract:
  fr_ids: [FR-001]
  ac_ids: [{ac_id}]
  nouns: [method/path, UI journey, wire contract]
  layout_paths: [memory-bank/app/plan/{epic}/, memory-bank/app/implement/{epic}/]
  ac_quotes: ["{ac_id}: {ac_quote}"]
  plan_jumps: []
context:
  consumes: []
  produces:
    - path: backend/contract.py
      reason: contract implementation
  plan_refs: []
  files:
    - loop/kernel/index.py
    - loop/tests/test_app_lifecycle.py
files:
  - backend/contract.py
  - frontend/feature.ts
  - loop/kernel/index.py
  - loop/tests/test_app_lifecycle.py
as_built: []
delta:
  - enable APP lifecycle
deletes: []
out_of_scope: []
skills:
  code_surface: test
  impl:
    - test
checkpoints:
  - id: cp1
    criterion: mixed contract is covered
    verify: bin/pytest loop/tests/test_app_lifecycle.py -q
verify:
  - bin/pytest loop/tests/test_app_lifecycle.py -q
tdd:
  - red
  - green
"""
    write(
        root / f"memory-bank/app/plan/{EPIC_ID}/yaml/steps/s01-contract.yaml",
        shard_template.format(
            step_id="s01",
            epic=EPIC_ID,
            title="contract and backend",
            needs_creative="no",
            ac_id="AC-001",
            ac_quote="Contract and UI are both live",
        ),
    )
    write(
        root / f"memory-bank/app/plan/{EPIC_ID}/yaml/steps/s02-ui-wire.yaml",
        shard_template.format(
            step_id="s02",
            epic=EPIC_ID,
            title="UI and wire",
            needs_creative='"yes (CR-APP-1)"',
            ac_id="AC-002",
            ac_quote="The wire journey reaches the real contract",
        ),
    )


def write_implement_artifact(root: Path, step_id: str) -> None:
    filename = {
        "s01": "s01-contract.yaml",
        "s02": "s02-ui-wire.yaml",
    }[step_id]
    step = Step(step_id=step_id, status="pending", title=step_id, shard=filename)
    path = implement_path(root, "app", EPIC_ID, step)
    write(
        path,
        f"""schema: epic-implement/v1
role: app
step_id: {step_id}
plan_id: {EPIC_ID}
task_id: {EPIC_ID}
title: {step_id} — APP slice
date: 2026-09-21
status: in_progress
done:
  - APP contract evidence
files:
  - backend/contract.py
  - frontend/feature.ts
  - tests/test_wire.py
deletes: []
tests:
  - bin/pytest loop/tests/test_app_lifecycle.py -q
integration_check:
  - wire journey reaches the real contract
wire_complete:
  call_sites: [frontend/feature.ts -> backend/contract.py]
  enforce_path: backend/contract.py
  dual_path_rg: "rg -n 'legacy|mock' frontend/feature.ts backend/contract.py"
  instruction_rg: "rg -n 'APP|wire' memory-bank/app/"
  deny_old_proven: true
checkpoints:
  - id: cp1
    criterion: mixed contract is covered
    status: pending
""",
    )


def gate(engine: LoopEngine, agent_id: str, verdict: str, timestamp: str) -> None:
    cursor = engine.store.read()
    assert cursor is not None
    payload = {
        "schema": SCHEMA_LOOP_RESULT,
        "kind": "gate",
        "outcome": verdict.lower(),
        "agent_id": agent_id,
        "step_id": cursor.step_id,
        "session_id": cursor.session_id,
        "epic_id": cursor.epic_id,
        "recorded_at": timestamp,
        "payload": {"blockers": []},
    }
    if verdict in {"FAIL", "BLOCKED"}:
        payload["payload"] = {"blockers": [
            "test_blocker | memory-bank/app/plan/E1/yaml/decompose-index.yaml | apply the fixture repair described by the test"
        ]}
    engine.accept_verdict(
        GateVerdict.model_validate(payload),
        expected_agent_id=agent_id,
    )


def test_app_role_runs_decompose_implement_creative_qa_bugfix_and_done(tmp_path: Path) -> None:
    seed_decompose(tmp_path)
    tree_paths = [
        tmp_path / f"memory-bank/app/plan/{EPIC_ID}/yaml/decompose-index.yaml",
        tmp_path / f"memory-bank/app/plan/{EPIC_ID}/yaml/steps/s01-contract.yaml",
        tmp_path / f"memory-bank/app/plan/{EPIC_ID}/yaml/steps/s02-ui-wire.yaml",
    ]
    tree_contents = {path: path.read_text(encoding="utf-8") for path in tree_paths}
    for path in tree_paths:
        path.unlink()
    engine = LoopEngine(LoopPaths(project=tmp_path, hub=tmp_path / "hub"))

    cursor = engine.start(EPIC_ID, role="app")
    assert (cursor.role, cursor.phase, cursor.step_id) == ("app", "DECOMPOSE", "DECOMPOSE")
    for path, content in tree_contents.items():
        write(path, content)

    gate(engine, "verify-decompose", "PASS", "2026-10-29T12:00:01+00:00")
    cursor = engine.store.read()
    assert cursor is not None
    assert (cursor.phase, cursor.step_id) == ("IMPLEMENT", "s01")

    write_implement_artifact(tmp_path, "s01")
    gate(engine, "verify-implement", "PASS", "2026-10-29T12:00:03+00:00")
    cursor = engine.store.read()
    assert cursor is not None
    assert (cursor.phase, cursor.step_id) == ("CREATIVE", "s02")

    write(
        tmp_path / f"memory-bank/app/creative/{EPIC_ID}/creative-s02.md",
        "# APP UI decision\n\nThe contract journey is visible and wired.\n",
    )
    shard_path = tmp_path / f"memory-bank/app/plan/{EPIC_ID}/yaml/steps/s02-ui-wire.yaml"
    shard_path.write_text(
        shard_path.read_text(encoding="utf-8").replace(
            'needs_creative: "yes (CR-APP-1)"',
            'needs_creative: "yes (CR-APP-1) — **closed**"',
        ),
        encoding="utf-8",
    )
    transition = engine.finish(step_id="s02")
    assert (transition.phase, transition.step_id) == ("IMPLEMENT", "s02")

    write_implement_artifact(tmp_path, "s02")
    gate(engine, "verify-implement", "PASS", "2026-10-29T12:00:04+00:00")
    cursor = engine.store.read()
    assert cursor is not None
    assert (cursor.phase, cursor.step_id) == ("QA", "QA")

    write(
        tmp_path / f"memory-bank/app/qa/{EPIC_ID}/qa-20261029-fail.yaml",
            "schema: app-qa/v1\nqa_result: fail\nmode: diff_aware\n",
    )
    write(
        tmp_path / f"memory-bank/app/bugfix/{EPIC_ID}/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: APP-BUG-1
    status: open
verification:
  status: pending
""",
    )
    gate(engine, "verify-qa", "FAIL", "2026-10-29T12:00:05+00:00")
    cursor = engine.store.read()
    assert cursor is not None
    assert (cursor.phase, cursor.step_id) == ("BUGFIX", "BUGFIX")

    write(
        tmp_path / f"memory-bank/app/bugfix/{EPIC_ID}/bugfix-20261029-fix.md",
        "# APP bugfix\n\nRoot cause fixed across contract and UI wire.\n",
    )
    write(
        tmp_path / f"memory-bank/app/bugfix/{EPIC_ID}/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: APP-BUG-1
    status: closed
    evidence: targeted mixed regression
verification:
  status: pass
  command: bin/pytest loop/tests/test_app_lifecycle.py -q
  last_run_at: '2026-10-29T12:00:06+00:00'
  evidence: targeted mixed regression
""",
    )
    gate(engine, "verify-bugfix", "PASS", "2026-10-29T12:00:07+00:00")
    cursor = engine.store.read()
    assert cursor is not None
    assert (cursor.phase, cursor.step_id) == ("QA", "QA")

    write(
        tmp_path / "docs/reports/wire.json",
        json.dumps(
            {
                "schema": "runtime-browser-evidence/v1",
                "status": "pass",
                "live_evidence": True,
                "evidence_type": "runtime_browser",
                "timestamp": "2026-10-29T12:00:08+00:00",
                "command": "python3 scripts/run_browser_qa.py",
                "exit_code": 0,
                "journeys": [{"name": "authenticated feature journey", "status": "pass"}],
            }
        ),
    )
    write(
        tmp_path / f"memory-bank/app/qa/{EPIC_ID}/qa-20261029-pass.yaml",
        """schema: app-qa/v1
role: app
epic_id: APP-LIFECYCLE
qa_result: pass
checklist_sha256: sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332
suite_scope: app_lanes
mode: regression
charter:
  surfaces_required: [backend, frontend_build, wire_journey]
  surfaces_skipped:
    - browser — absorbed_into_wire_journey
    - live_smoke — absorbed_into_wire_preflight
test_plan:
  catalog: .cursor/templates/qa/test-catalog.yaml
  mode: regression
  selected:
    - id: wire_journey
      status: pass
  not_applicable:
    - id: browser_functional
      reason: absorbed_into_wire_journey
    - id: live_http_smoke
      reason: absorbed_into_wire_preflight
  not_run: []
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest loop/tests/test_app_lifecycle.py -q
    evidence: backend regression passed
  - id: frontend_build
    required: true
    status: pass
    command: npm --prefix frontend run build
    evidence: frontend build passed
  - id: wire_journey
    required: true
    status: pass
    command: python3 scripts/run_browser_qa.py
    evidence_file: docs/reports/wire.json
    last_run_at: '2026-10-29T12:00:08+00:00'
coverage_map:
  - id: AC-001
    kind: AC
    scenario: authenticated feature journey
    evidence: docs/reports/wire.json
    status: pass
ac_plus: []
ac_minus: []
section_011: []
prior_blockers: []
review:
  status: pass
  findings: []
test_audit:
  status: pass
  findings: []
browser:
  status: n/a
  journeys: []
  artifacts: []
retro:
  status: done
  defect_missed: none
  redundant_gate: none
  flaky_test: none
  next_cycle_change: none
""",
    )
    gate(engine, "verify-qa", "PASS", "2026-10-29T12:00:08+00:00")
    cursor = engine.store.read()
    assert cursor is not None
    assert (cursor.phase, cursor.step_id, cursor.status) == ("QA", "QA", CursorStatus.ACTIVE)

    sync_path = tmp_path / f"memory-bank/app/context-sync/{EPIC_ID}/sync-20261029-app.md"
    write(sync_path, "# APP context sync\n")
    transition = engine.complete_context_sync(
            ContextSyncResult(
                schema=SCHEMA_LOOP_RESULT,
                kind="sync",
                agent_id="context-sync",
                epic_id=EPIC_ID,
                outcome="done",
                session_id=cursor.session_id,
                step_id=cursor.step_id,
                recorded_at="2026-10-29T12:00:09+00:00",
                payload={"sync_path": str(sync_path)},
        )
    )
    assert (transition.phase, transition.step_id, transition.status) == ("DONE", "DONE", CursorStatus.COMPLETE)


def test_app_existing_implement_artifact_cannot_bypass_decompose_gate(tmp_path: Path) -> None:
    seed_decompose(tmp_path)
    write_implement_artifact(tmp_path, "s01")
    write_implement_artifact(tmp_path, "s02")

    cursor = LoopEngine(LoopPaths(project=tmp_path, hub=tmp_path / "hub")).start(EPIC_ID, role="app")

    assert (cursor.phase, cursor.step_id) == ("DECOMPOSE", "DECOMPOSE")


def test_app_preflight_rejects_ac_quote_drift(tmp_path: Path) -> None:
    seed_decompose(tmp_path)
    shard = tmp_path / f"memory-bank/app/plan/{EPIC_ID}/yaml/steps/s01-contract.yaml"
    text = shard.read_text(encoding="utf-8").replace(
        'ac_quotes: ["AC-001: Contract and UI are both live"]',
        'ac_quotes: ["AC-999: drifted quote"]',
    )
    shard.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match="not present in plan|exactly one quote"):
        validate_app_preflight(tmp_path, "app", EPIC_ID)


def test_app_risk_contract_requires_counterexample_and_real_verify(tmp_path: Path) -> None:
    seed_decompose(tmp_path)
    plan = tmp_path / f"memory-bank/app/plan/{EPIC_ID}/md/plan.md"
    plan.write_text(plan.read_text() + "\n<!-- risk-ac: AC-001 -->\n")
    shard = tmp_path / f"memory-bank/app/plan/{EPIC_ID}/yaml/steps/s01-contract.yaml"
    original = shard.read_text()
    with pytest.raises(ValueError, match="risk_checks"):
        validate_app_preflight(tmp_path, "app", EPIC_ID)
    shard.write_text(original + '\nrisk_checks:\n  - ac_id: AC-001\n    counterexample: "wrong output passes"\n    observation: "compare response"\n    boundaries: [contract, caller]\n    verify: "missing command"\n')
    with pytest.raises(ValueError, match="risk_checks.*verify"):
        validate_app_preflight(tmp_path, "app", EPIC_ID)
    shard.write_text(shard.read_text().replace("missing command", "bin/pytest loop/tests/test_app_lifecycle.py -q"))
    validate_app_preflight(tmp_path, "app", EPIC_ID)


def test_app_risk_marker_cannot_invent_acceptance_criterion(tmp_path: Path) -> None:
    seed_decompose(tmp_path)
    plan = tmp_path / f"memory-bank/app/plan/{EPIC_ID}/md/plan.md"
    plan.write_text(plan.read_text() + "\n<!-- risk-ac: AC-999 -->\n")
    with pytest.raises(ValueError, match="risk-ac references unknown AC"):
        validate_app_preflight(tmp_path, "app", EPIC_ID)


@pytest.mark.parametrize("marker", ["<!-- risk-ac: AC-001, AC-002 -->", "<!-- risk-ac: AC-1 -->", "<!-- risk-ac: -->"])
def test_app_malformed_risk_marker_does_not_skip_checks(tmp_path: Path, marker: str) -> None:
    seed_decompose(tmp_path)
    plan = tmp_path / f"memory-bank/app/plan/{EPIC_ID}/md/plan.md"
    plan.write_text(plan.read_text() + "\n" + marker + "\n")
    with pytest.raises(ValueError, match="invalid risk-ac marker"):
        validate_app_preflight(tmp_path, "app", EPIC_ID)
