from __future__ import annotations

from pathlib import Path

from loop.kernel.cli import _gate_protocol, _gate_recovery_prompt
from loop.kernel.engine import LoopEngine
from loop.kernel.lifecycle import SubagentLifecycle
from loop.kernel.repair_policy import (
    CONTRADICTION_CLASS_CONTRACT_RUNTIME,
    CONTRADICTION_CLASS_EVIDENCE_SPLIT,
    CONTRADICTION_CLASS_VERIFY_FROZEN,
    CONTRADICTION_CLASS_SCOPE_STARVATION,
    STRATEGY_ALIGN_CONTRACT,
    STRATEGY_ALTERNATE_PROBE,
    STRATEGY_REDERIVE_VERIFY,
    STRATEGY_WIDEN_WRITE,
    classify_blocker_row,
    gate_repair_self_heal_protocol,
    normalize_blocker_handoff,
    parent_repair_spawn_protocol,
    strategies_for_classes,
    verify_contradicts_blocker,
)
from loop.tests.test_kernel import seed_project


def test_classify_browser_arg_rejected_as_contract_runtime_mismatch() -> None:
    row = (
        "verify_browser_arg_rejected | memory-bank/app/plan/E1/yaml/steps/s03.yaml | "
        "align CP-002 with supported run_browser_qa.py CLI; unrecognized arguments: --journey"
    )
    assert classify_blocker_row(row) == CONTRADICTION_CLASS_CONTRACT_RUNTIME


def test_verify_contradicts_blocker_when_rejected_flag_frozen() -> None:
    row = (
        "verify_browser_arg_rejected | steps/s03.yaml | "
        "unrecognized arguments: --journey prometey-inventory; align to supported CLI"
    )
    assert verify_contradicts_blocker(
        verify_command=(
            "NEFTEGAZ_BROWSER=chromium timeout -k 10s 300s "
            ".venv/bin/python scripts/run_browser_qa.py --journey prometey-inventory"
        ),
        blocker_row=row,
    )
    assert not verify_contradicts_blocker(
        verify_command=(
            "NEFTEGAZ_BROWSER=chromium timeout -k 10s 300s "
            ".venv/bin/python scripts/run_browser_qa.py"
        ),
        blocker_row=row,
    )


def test_classifier_covers_repair_classes_without_overclassifying_scope() -> None:
    assert classify_blocker_row(
        "verify_frozen_against_fix | steps/s03.yaml | stale verify keeps rejected argv"
    ) == CONTRADICTION_CLASS_VERIFY_FROZEN
    assert classify_blocker_row(
        "evidence_source_split | steps/s03.yaml | shard and implement claim drift"
    ) == CONTRADICTION_CLASS_EVIDENCE_SPLIT
    assert classify_blocker_row(
        "scope_starvation | steps/s03.yaml | ALLOW WRITE misses required duplicate"
    ) == CONTRADICTION_CLASS_SCOPE_STARVATION


def test_browser_scope_mismatch_is_a_contract_error_not_a_product_failure() -> None:
    row = (
        "browser_scope_mismatch | memory-bank/app/plan/T-A19/yaml/steps/s03.yaml | "
        "verify command targets T-A14, current epic is T-A19; bind runner to current epic"
    )
    assert classify_blocker_row(row) == CONTRADICTION_CLASS_CONTRACT_RUNTIME
    assert verify_contradicts_blocker(
        verify_command=(
            "python3 scripts/run_browser_qa.py --epic T-A14-elms-admin-org-view-all "
            "--journey admin-org-view"
        ),
        blocker_row=row,
    )
    assert not verify_contradicts_blocker(
        verify_command=(
            "python3 scripts/run_browser_qa.py --epic T-A19 "
            "--journey admin-org-view"
        ),
        blocker_row=row,
    )


def test_strategy_menu_prefers_align_widen_rederive_for_contract_mismatch() -> None:
    strategies = strategies_for_classes({CONTRADICTION_CLASS_CONTRACT_RUNTIME})
    assert [item.id for item in strategies[:3]] == [
        STRATEGY_ALIGN_CONTRACT,
        STRATEGY_WIDEN_WRITE,
        STRATEGY_REDERIVE_VERIFY,
    ]
    assert STRATEGY_ALTERNATE_PROBE in {item.id for item in strategies}


def test_self_heal_protocol_is_abstract_and_multi_strategy() -> None:
    text = gate_repair_self_heal_protocol()
    assert CONTRADICTION_CLASS_CONTRACT_RUNTIME in text
    assert CONTRADICTION_CLASS_VERIFY_FROZEN in text
    assert STRATEGY_ALIGN_CONTRACT in text
    assert STRATEGY_REDERIVE_VERIFY in text
    assert STRATEGY_ALTERNATE_PROBE in text
    assert "FORBIDDEN: re-run a VERIFY argv that still contains tokens" in text
    parent = parent_repair_spawn_protocol()
    assert "WIDEN only to necessary concrete duplicates" in parent
    assert "paste the rejected/failed argv" in parent
    assert "MACHINE HANDOFF DIAGNOSTIC" in parent
    assert "Directories" in parent
    assert "companion BLOCKERS row with the SAME existing blocker id" in parent
    assert "already listed in the current shard `files:`" in parent
    assert "does not change acceptance criteria" in parent


def test_normalize_directory_and_roleless_sot_rows_before_gate_repair(tmp_path: Path) -> None:
    project = tmp_path
    epic = "T-064-dashboard-agg-event-pipeline"
    root = project / "memory-bank/app/plan" / epic
    (root / "md").mkdir(parents=True)
    (root / "yaml/steps").mkdir(parents=True)
    (root / "md/plan.md").write_text("# plan\n", encoding="utf-8")
    (root / "yaml/decompose-index.yaml").write_text(
        "schema: epic-decompose-index/v1\n"
        "steps:\n"
        "- id: s01\n"
        "  file: s01.yaml\n"
        "  status: pending\n",
        encoding="utf-8",
    )
    (root / "yaml/steps/s01.yaml").write_text("step_id: s01\n", encoding="utf-8")
    qa_path = project / "memory-bank/app/qa" / epic / "qa-repair.yaml"
    qa_path.parent.mkdir(parents=True)
    qa_path.write_text("schema: app-qa/v1\nqa_result: blocked\n", encoding="utf-8")

    handoff = normalize_blocker_handoff(
        [
            "gate_repair:allow_sot_missing | memory-bank/plan/"
            f"{epic}/ | Restore the listed ALLOW READ files.",
            "gate_repair:coverage_map_incomplete | memory-bank/plan/"
            f"{epic}/yaml/steps/s01.yaml | Add the missing coverage row.",
            "gate_repair:suite_evidence_mismatch | memory-bank/app/qa/"
            f"{epic}/qa-repair.yaml:218-273 | Reconcile the suite evidence.",
        ],
        project=project,
        role="app",
        epic_id=epic,
    )

    assert len(handoff.protocol_rows) == 1
    assert not any("allow_sot_missing" in row for row in handoff.repair_rows)
    assert handoff.repair_rows == (
        "gate_repair:coverage_map_incomplete | "
        "memory-bank/app/plan/T-064-dashboard-agg-event-pipeline/yaml/steps/s01.yaml | "
        "Add the missing coverage row.",
        "gate_repair:suite_evidence_mismatch | "
        "memory-bank/app/qa/T-064-dashboard-agg-event-pipeline/qa-repair.yaml | "
        "Reconcile the suite evidence.",
    )
    assert handoff.canonical_paths == (
        "memory-bank/app/plan/T-064-dashboard-agg-event-pipeline/md/plan.md",
        "memory-bank/app/plan/T-064-dashboard-agg-event-pipeline/yaml/decompose-index.yaml",
        "memory-bank/app/plan/T-064-dashboard-agg-event-pipeline/yaml/steps/s01.yaml",
    )


def test_normalize_blocker_handoff_strips_line_range_from_product_file(tmp_path: Path) -> None:
    product = tmp_path / "deploy/Caddyfile"
    product.parent.mkdir(parents=True)
    product.write_text(":9108\n", encoding="utf-8")

    handoff = normalize_blocker_handoff(
        ["FR-002 | deploy/Caddyfile:55-58 | Bind the metrics listener to :9108."],
        project=tmp_path,
        role="app",
        epic_id="E1",
    )

    assert handoff.repair_rows == (
        "FR-002 | deploy/Caddyfile | Bind the metrics listener to :9108.",
    )


def test_gate_repair_child_prompt_includes_self_heal_menu(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    engine.start("E1")
    prompt = SubagentLifecycle(paths).start_context(
        {
            "cwd": str(tmp_path),
            "agent_type": "gate-repair",
            "prompt": "agent_type=gate-repair\nBLOCKERS:\n- x | a.py | fix\n",
        }
    )
    assert prompt is not None
    assert "CONTRADICTION SELF-HEAL" in prompt
    assert STRATEGY_ALIGN_CONTRACT in prompt
    assert "RECOMPUTE" in prompt


def test_verifier_gate_protocol_excludes_parent_recovery_procedure(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    prompt = _gate_protocol(cursor, tmp_path, "verify-implement")
    assert "CONTRADICTION SELF-HEAL for parent spawn" not in prompt
    assert "paste rejected argv" not in prompt
    assert "blocker paths plus concrete duplicate contract surfaces" not in prompt
    assert "Kernel owns transitions" in prompt


def test_repair_recorded_recovery_requires_strategy_switch(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "repair_recorded",
            "agent_id": "gate-repair",
            "status": "fail",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "remaining_blockers": ["verify_browser_arg_rejected"],
            "fixed_blockers": [],
        }
    )
    recovery = _gate_recovery_prompt(engine.store.read(), engine)
    assert "continue repair" in recovery
    assert "Do not run the verifier while product blockers remain" in recovery
    assert "gate-repair with the same blocker ids" in recovery
    assert "switch strategy" in recovery
    assert "same BLOCKERS/ALLOW WRITE/VERIFY" not in recovery


def test_clean_partial_repair_allows_verifier_followup(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    cursor = engine.start("E1")
    engine.record_event(
        {
            "event": "repair_recorded",
            "agent_id": "gate-repair",
            "status": "partial",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "remaining_blockers": [],
            "fixed_blockers": ["x"],
        }
    )
    recovery = _gate_recovery_prompt(engine.store.read(), engine)
    assert "status is partial with remaining_blockers empty" in recovery
    assert "RECOMPUTE VERIFY" in recovery


def test_browser_scope_recovery_prompt_names_current_epic_and_forbids_foreign_journeys(tmp_path: Path) -> None:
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
            "verdict_phase_epoch": cursor.phase_epoch,
            "blockers": [
                "browser_scope_mismatch | steps/s03.yaml | verify command targets T-A14, current epic is E1"
            ],
        }
    )
    recovery = _gate_recovery_prompt(engine.store.read(), engine)
    assert "current epic is E1" in recovery
    assert "A11/A12/A13/A14" in recovery
