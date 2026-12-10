from __future__ import annotations

from pathlib import Path

from loop.kernel.verdict import validate_boundary


def test_boundary_uses_canonical_required_fields() -> None:
    result = validate_boundary(
        "loop-context-sync-result/v1",
        {"schema": "loop-context-sync-result/v1", "agent_id": "context-sync"},
    )

    assert not result.valid
    assert "schema_required_fields_missing" in result.diagnostic_codes


def test_context_sync_stamps_blank_agent_id_and_recorded_at() -> None:
    result = validate_boundary(
        "loop-context-sync-result/v1",
        {
            "schema": "loop-context-sync-result/v1",
            "epic_id": "E1",
            "status": "done",
            "sync_path": "memory-bank/back/context-sync/E1/sync.md",
            "session_id": "session-1",
        },
    )
    assert result.valid and result.record is not None
    assert result.record.agent_id == "context-sync"
    assert result.record.recorded_at
    emitted = result.as_dict()
    assert emitted["valid"] is True
    assert "emit_exactly" not in emitted


def test_structured_repair_payload_is_machine_valid() -> None:
    result = validate_boundary(
        "loop-repair-result/v1",
        {
            "schema": "loop-repair-result/v1",
            "agent_id": "gate-repair",
            "parent_evidence_id": "session-1",
            "status": "done",
            "fixed_blockers": ["schema_gap"],
            "remaining_blockers": [],
            "recorded_at": "2026-11-27T10:00:00+00:00",
            "repair": {
                "operation": "repair-artifact",
                "classification": "schema",
                "input_hash": "sha256:input",
                "error": "missing required field",
                "changed_paths": ["memory-bank/back/implement/E1/s01.yaml"],
                "verification": ["bin/pytest loop/tests/test_implement_schema.py -q"],
            },
        },
    )

    assert result.valid
    assert result.record is not None
    assert result.record.repair is not None
    assert result.record.repair.classification == "schema"


def test_implement_template_contains_identity_contract() -> None:
    root = Path(__file__).resolve().parents[2]
    template = (root / "harness/cursor/templates/implement/epic-step.yaml").read_text(encoding="utf-8")
    assert "task_id:" in template
    assert "title:" in template
    assert "date:" in template
