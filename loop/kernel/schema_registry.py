from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SchemaContract:
    schema_id: str
    required_fields: tuple[str, ...]
    description: str


SCHEMA_CONTRACTS: dict[str, SchemaContract] = {
    "loop-gate-verdict/v1": SchemaContract(
        "loop-gate-verdict/v1",
        ("schema", "agent_id", "verdict", "step_id", "session_id", "epic_id", "recorded_at"),
        "GATE_VERDICT (wire field verdict, UPPER)",
    ),
    "loop-repair-result/v1": SchemaContract(
        "loop-repair-result/v1",
        ("schema", "agent_id", "parent_evidence_id", "status", "fixed_blockers", "remaining_blockers", "recorded_at"),
        "REPAIR_STATUS (wire field status)",
    ),
    "loop-bugfix-fix-result/v1": SchemaContract(
        "loop-bugfix-fix-result/v1",
        ("schema", "agent_id", "item_id", "status", "changed_paths", "evidence", "session_id", "epic_id", "recorded_at"),
        "FIX_STATUS (wire field status)",
    ),
    "loop-context-sync-result/v1": SchemaContract(
        "loop-context-sync-result/v1",
        ("schema", "agent_id", "epic_id", "status", "sync_path", "session_id", "recorded_at"),
        "SYNC_STATUS (wire field status)",
    ),
    "epic-implement/v1": SchemaContract(
        "epic-implement/v1",
        ("schema", "role", "step_id", "plan_id", "task_id", "title", "date", "status"),
        "STEP_STATUS implement artifact",
    ),
    "epic-qa/v1": SchemaContract(
        "epic-qa/v1",
        ("schema", "role", "task_id", "plan_id", "epic_id", "date", "verdict", "scope", "checks"),
        "YAML_VERDICT (wire field verdict, lower) + QA packs",
    ),
    "app-qa/v1": SchemaContract(
        "app-qa/v1",
        ("schema", "role", "task_id", "plan_id", "epic_id", "date", "verdict", "charter", "test_plan", "lanes"),
        "YAML_VERDICT (wire field verdict, lower) + APP QA lanes",
    ),
}

IMPLEMENT_ROLE_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "back": (),
    "front": (),
    "app": ("wire_complete",),
    "integration": ("element_ref", "gaps", "grep_control", "verification_results"),
}


def schema_contract(schema_id: str) -> SchemaContract | None:
    return SCHEMA_CONTRACTS.get(str(schema_id or "").strip())


def required_fields_for(schema_id: str, *, role: str | None = None) -> tuple[str, ...]:
    contract = schema_contract(schema_id)
    if contract is None:
        return ()
    fields = list(contract.required_fields)
    if schema_id == "epic-implement/v1":
        normalized_role = str(role or "").strip().lower()
        fields.extend(IMPLEMENT_ROLE_REQUIRED_FIELDS.get(normalized_role, ()))
    return tuple(dict.fromkeys(fields))


def missing_required_fields(payload: Any, schema_id: str, *, role: str | None = None) -> tuple[str, ...]:
    if not isinstance(payload, dict):
        return required_fields_for(schema_id, role=role)
    missing: list[str] = []
    for field in required_fields_for(schema_id, role=role):
        value = payload.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(field)
    return tuple(missing)


__all__ = [
    "IMPLEMENT_ROLE_REQUIRED_FIELDS",
    "SCHEMA_CONTRACTS",
    "SchemaContract",
    "missing_required_fields",
    "required_fields_for",
    "schema_contract",
]
