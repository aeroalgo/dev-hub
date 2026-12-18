from __future__ import annotations

import pytest
from pydantic import ValidationError

from loop.kernel.verdict import SCHEMA_LOOP_RESULT, GateVerdict, validate_boundary


def _base(*, kind: str, outcome: str, agent_id: str) -> dict[str, object]:
    return {
        "schema": SCHEMA_LOOP_RESULT,
        "kind": kind,
        "outcome": outcome,
        "agent_id": agent_id,
        "session_id": "session-1",
        "epic_id": "E1",
        "step_id": "s01",
        "recorded_at": "2026-11-27T10:00:00+00:00",
    }


def test_boundary_requires_the_canonical_envelope_fields() -> None:
    result = validate_boundary(
        SCHEMA_LOOP_RESULT,
        {"schema": SCHEMA_LOOP_RESULT, "kind": "sync", "agent_id": "context-sync"},
    )

    assert not result.valid
    assert "schema_required_fields_missing" in result.diagnostic_codes


def test_gate_result_rejects_internal_schema_name_as_wire_alias() -> None:
    payload = _base(kind="gate", outcome="pass", agent_id="verify-implement")
    payload["schema_id"] = payload.pop("schema")
    payload["payload"] = {"blockers": []}
    with pytest.raises(ValidationError):
        GateVerdict.model_validate(payload)


@pytest.mark.parametrize("field,value", [("agent_id", "VERIFY-IMPLEMENT"), ("session_id", " session-1 ")])
def test_gate_result_rejects_noncanonical_identity(field: str, value: str) -> None:
    payload = _base(kind="gate", outcome="pass", agent_id="verify-implement")
    payload["payload"] = {"blockers": []}
    payload[field] = value
    assert not validate_boundary(SCHEMA_LOOP_RESULT, payload).valid


def test_sync_result_requires_typed_payload_and_live_identity() -> None:
    payload = _base(kind="sync", outcome="done", agent_id="context-sync")
    payload["payload"] = {}

    result = validate_boundary(SCHEMA_LOOP_RESULT, payload)

    assert result.valid and result.record is not None
    assert result.record.kind == "sync"
    assert result.record.outcome == "done"


def test_repair_result_has_a_machine_valid_payload() -> None:
    payload = _base(kind="repair", outcome="done", agent_id="gate-repair")
    payload["payload"] = {
        "parent_evidence_id": "session-1",
        "fixed_blockers": ["schema_gap"],
        "remaining_blockers": [],
        "repair": {
            "operation": "repair-artifact",
            "classification": "schema",
            "input_hash": "sha256:input",
            "error": "missing required field",
            "changed_paths": ["memory-bank/app/implement/E1/s01.yaml"],
            "verification": ["bin/pytest loop/tests/test_implement_schema.py -q"],
        },
    }

    result = validate_boundary(SCHEMA_LOOP_RESULT, payload)

    assert result.valid


def test_legacy_and_cross_kind_results_are_rejected() -> None:
    legacy = validate_boundary("loop-old-result/v1", {"schema": "loop-old-result/v1"})
    assert not legacy.valid
    assert legacy.diagnostic_codes == ("legacy_schema_rejected",)

    payload = _base(kind="gate", outcome="done", agent_id="verify-implement")
    payload["payload"] = {"blockers": []}
    invalid = validate_boundary(SCHEMA_LOOP_RESULT, payload)
    assert not invalid.valid
    assert "schema_literal_error" in invalid.diagnostic_codes
