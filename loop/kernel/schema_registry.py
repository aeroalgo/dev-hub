from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SchemaContract:
    schema_id: str
    required_fields: tuple[str, ...]
    description: str


SCHEMA_CONTRACTS: dict[str, SchemaContract] = {
    "loop-result/v1": SchemaContract(
        "loop-result/v1",
        (
            "schema",
            "kind",
            "outcome",
            "agent_id",
            "session_id",
            "epic_id",
            "step_id",
            "recorded_at",
            "payload",
        ),
        "typed managed result envelope",
    ),
    "epic-implement/v1": SchemaContract(
        "epic-implement/v1",
        ("schema", "role", "step_id", "plan_id", "task_id", "title", "date", "status"),
        "STEP_STATUS implement artifact",
    ),
    "epic-qa/v1": SchemaContract(
        "epic-qa/v1",
        (
            "schema",
            "role",
            "task_id",
            "plan_id",
            "epic_id",
            "date",
            "qa_result",
            "scope",
            "checks",
        ),
        "qa_result (top-level field qa_result, lower) + QA packs",
    ),
    "app-qa/v1": SchemaContract(
        "app-qa/v1",
        (
            "schema",
            "role",
            "task_id",
            "plan_id",
            "epic_id",
            "date",
            "qa_result",
            "charter",
            "test_plan",
            "lanes",
        ),
        "qa_result (top-level field qa_result, lower) + APP QA lanes",
    ),
}

IMPLEMENT_ROLE_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "app": ("wire_complete",),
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


def missing_required_fields(
    payload: Any, schema_id: str, *, role: str | None = None
) -> tuple[str, ...]:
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
