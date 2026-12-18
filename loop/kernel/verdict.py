from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .inventory import (
    INVENTORY_SCHEMA_MODELS,
    MANAGED_INVENTORY_AGENTS,
    SCHEMA_SUNSET_INVENTORY,
    SunsetReport,
    inventory_schema_for_agent,
)
from .schema_registry import missing_required_fields, schema_contract


SCHEMA_LOOP_RESULT = "loop-result/v1"
SCHEMA_VALIDATE_RESULT = "loop-validate-result/v1"
GateOutcome = Literal["pass", "fail", "blocked"]
RepairOutcome = Literal["done", "partial", "fail"]

LOOP_GATE_AGENTS = frozenset(
    {
        "verify-implement",
        "verify-bugfix",
        "verify-qa",
        "verify-decompose",
        "verify-security",
    }
)
MANAGED_REPAIR_AGENTS = frozenset({"gate-repair", "runtime-bootstrap"})
MANAGED_FIX_AGENTS = frozenset({"bugfix-fix"})
MANAGED_SYNC_AGENTS = frozenset({"context-sync"})
MANAGED_SUBAGENTS = (
    LOOP_GATE_AGENTS
    | MANAGED_REPAIR_AGENTS
    | MANAGED_FIX_AGENTS
    | MANAGED_SYNC_AGENTS
    | MANAGED_INVENTORY_AGENTS
)
LOOP_RESULT_ALLOWED_KEYS = (
    "schema",
    "kind",
    "outcome",
    "agent_id",
    "session_id",
    "epic_id",
    "step_id",
    "recorded_at",
    "payload",
)
_JSON_FENCE_RE = re.compile(
    r"```[ \t]*(?P<lang>[\w./+-]*)[^\n`]*\n(?P<body>.*?)\n[ \t]*```",
    re.IGNORECASE | re.DOTALL,
)
# Codex can label a schema-specific result fence as ``loop-result/v1`` even
# though the body is JSON.  Accept that exact machine schema label alongside
# normal JSON fences; the payload still goes through the full schema and
# transport-identity validation below.
_ALLOWED_FENCE_LANGS = frozenset({"", "json", "loop-result/v1"})
_PROMPT_INCOMPLETE_RE = re.compile(
    r"^prompt_incomplete:(?P<section>.+)$", re.IGNORECASE
)
_BLOCKER_ROW_RE = re.compile(
    r"^(?P<id>[^\s|]+)\s*\|\s*(?P<path>[^|]+?)\s*\|\s*(?P<fix>.+)$"
)
PROTOCOL_BLOCKER_IDS = frozenset(
    {
        "checkpoints_pending",
        "incomplete_analysis",
        "step_missing",
        "decompose_missing",
        "step_status",
        "template_mismatch",
        "step_path_mismatch",
        "result_json_fence_missing",
        "result_json_fence_multiple",
    }
)


def normalize_agent_id(value: str | None) -> str:
    return str(value or "").strip().lower()


def _stamp_recorded_at() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _non_empty_text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("must be a non-empty string")
    return value.strip()


def _timestamp(value: object) -> str:
    text = _non_empty_text(value)
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("must be a valid ISO 8601 timestamp") from exc
    return text


def blocker_id_of(row: str) -> str:
    return str(row or "").split("|", 1)[0].strip()


def is_protocol_blocker_row(row: str) -> bool:
    blocker_id = blocker_id_of(row).lower()
    return bool(
        blocker_id
        and (
            blocker_id in PROTOCOL_BLOCKER_IDS
            or blocker_id.startswith("prompt_incomplete")
            or blocker_id.startswith("schema_")
            or blocker_id.startswith("result_")
            or blocker_id.startswith("session_mismatch")
        )
    )


def validate_blocker_rows(rows: list[str]) -> list[str]:
    cleaned: list[str] = []
    for item in rows:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("blockers must be a list of non-empty strings")
        row = " ".join(item.split())
        if _BLOCKER_ROW_RE.match(row) is None:
            raise ValueError("each blocker must be '<id> | <path> | <concrete_fix>'")
        cleaned.append(row)
    return cleaned


class GatePayload(BaseModel):
    evidence_sha256: str | None = None
    blockers: list[str] = Field(default_factory=list)
    model_config = ConfigDict(extra="forbid")

    @field_validator("blockers", mode="before")
    @classmethod
    def validate_blockers(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("blockers must be a list of strings")
        return validate_blocker_rows(value)


class StructuredRepairPayload(BaseModel):
    operation: str
    classification: Literal["schema", "product", "runtime", "board", "workflow"]
    input_hash: str
    error: str
    changed_paths: list[str] = Field(default_factory=list)
    verification: list[str] = Field(default_factory=list)
    model_config = ConfigDict(extra="forbid")

    @field_validator(
        "operation", "classification", "input_hash", "error", mode="before"
    )
    @classmethod
    def validate_text(cls, value: object) -> str:
        return _non_empty_text(value)

    @field_validator("changed_paths", "verification", mode="before")
    @classmethod
    def validate_paths(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise ValueError("must be a list of non-empty strings")
        return [item.strip() for item in value]


class RepairPayload(BaseModel):
    parent_evidence_id: str
    fixed_blockers: list[str]
    remaining_blockers: list[str]
    repair: StructuredRepairPayload | None = None
    model_config = ConfigDict(extra="forbid")

    @field_validator("parent_evidence_id", mode="before")
    @classmethod
    def validate_parent_evidence(cls, value: object) -> str:
        return _non_empty_text(value)

    @field_validator("fixed_blockers", "remaining_blockers", mode="before")
    @classmethod
    def validate_rows(cls, value: object) -> list[str]:
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise ValueError("must be a list of non-empty strings")
        return [item.strip() for item in value]


class FixPayload(BaseModel):
    item_id: str
    changed_paths: list[str]
    evidence: str
    model_config = ConfigDict(extra="forbid")

    @field_validator("item_id", "evidence", mode="before")
    @classmethod
    def validate_text(cls, value: object) -> str:
        return _non_empty_text(value)

    @field_validator("changed_paths", mode="before")
    @classmethod
    def validate_paths(cls, value: object) -> list[str]:
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise ValueError("must be a list of non-empty strings")
        return [item.strip() for item in value]


class SyncPayload(BaseModel):
    sync_path: str | None = None
    model_config = ConfigDict(extra="forbid")

    @field_validator("sync_path", mode="before")
    @classmethod
    def validate_path(cls, value: object) -> str | None:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return _non_empty_text(value)


class LoopResult(BaseModel):
    schema_id: Literal[SCHEMA_LOOP_RESULT] = Field(
        validation_alias="schema", serialization_alias="schema"
    )
    kind: Literal["gate", "sync", "repair", "fix"]
    outcome: str
    agent_id: str
    session_id: str
    epic_id: str
    step_id: str
    recorded_at: str
    model_config = ConfigDict(extra="forbid")

    @field_validator("agent_id", "session_id", "epic_id", "step_id", mode="before")
    @classmethod
    def validate_identity_text(cls, value: object) -> str:
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError("identity must be a non-empty exact string")
        return value

    @field_validator("recorded_at", mode="before")
    @classmethod
    def validate_recorded_at(cls, value: object) -> str:
        return _timestamp(value)


class GateVerdict(LoopResult):
    kind: Literal["gate"]
    outcome: GateOutcome
    payload: GatePayload

    @field_validator("agent_id")
    @classmethod
    def validate_agent(cls, value: str) -> str:
        normalized = normalize_agent_id(value)
        if value != normalized or normalized not in LOOP_GATE_AGENTS:
            raise ValueError(f"unsupported gate agent: {value!r}")
        return normalized

    @model_validator(mode="after")
    def validate_outcome_payload(self) -> GateVerdict:
        if self.outcome == "blocked" and self.agent_id != "verify-qa":
            raise ValueError("blocked is reserved for verify-qa")
        if self.outcome == "pass" and self.payload.blockers:
            raise ValueError("pass forbids non-empty blockers")
        if self.outcome != "pass" and not self.payload.blockers:
            raise ValueError("fail/blocked requires non-empty blockers")
        return self

    @property
    def verdict(self) -> str:
        return self.outcome.upper()

    @property
    def blockers(self) -> list[str]:
        return self.payload.blockers

    @property
    def evidence_sha256(self) -> str | None:
        return self.payload.evidence_sha256


class RepairResult(LoopResult):
    kind: Literal["repair"]
    outcome: RepairOutcome
    payload: RepairPayload

    @field_validator("agent_id")
    @classmethod
    def validate_agent(cls, value: str) -> str:
        normalized = normalize_agent_id(value)
        if value != normalized or normalized not in MANAGED_REPAIR_AGENTS:
            raise ValueError(f"unsupported repair agent: {value!r}")
        return normalized

    @property
    def status(self) -> str:
        return self.outcome

    @property
    def parent_evidence_id(self) -> str:
        return self.payload.parent_evidence_id

    @property
    def fixed_blockers(self) -> list[str]:
        return self.payload.fixed_blockers

    @property
    def remaining_blockers(self) -> list[str]:
        return self.payload.remaining_blockers

    @property
    def repair(self) -> StructuredRepairPayload | None:
        return self.payload.repair


class FixResult(LoopResult):
    kind: Literal["fix"]
    outcome: Literal["done", "fail"]
    payload: FixPayload

    @field_validator("agent_id")
    @classmethod
    def validate_agent(cls, value: str) -> str:
        normalized = normalize_agent_id(value)
        if value != normalized or normalized not in MANAGED_FIX_AGENTS:
            raise ValueError(f"unsupported fix agent: {value!r}")
        return normalized


class ContextSyncResult(LoopResult):
    kind: Literal["sync"]
    outcome: Literal["done", "fail"]
    payload: SyncPayload

    @field_validator("agent_id")
    @classmethod
    def validate_agent(cls, value: str) -> str:
        normalized = normalize_agent_id(value)
        if value != normalized or normalized not in MANAGED_SYNC_AGENTS:
            raise ValueError(f"unsupported sync agent: {value!r}")
        return normalized

    @property
    def status(self) -> str:
        return self.outcome

    @property
    def sync_path(self) -> str | None:
        return self.payload.sync_path


@dataclass(frozen=True)
class BoundaryIdentity:
    session_id: str
    epic_id: str
    step_id: str
    agent_id: str | None = None


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    schema_id: str
    errors: tuple[str, ...] = ()
    diagnostic_codes: tuple[str, ...] = ()
    record: BaseModel | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VALIDATE_RESULT,
            "schema_id": self.schema_id,
            "valid": self.valid,
            "errors": list(self.errors),
            "diagnostic_codes": list(self.diagnostic_codes),
        }


def _result(
    valid: bool,
    schema_id: str,
    *,
    errors: list[str] | tuple[str, ...] = (),
    diagnostic_codes: list[str] | tuple[str, ...] = (),
    record: BaseModel | None = None,
) -> ValidationResult:
    return ValidationResult(
        valid, schema_id, tuple(errors), tuple(diagnostic_codes), record
    )


def extract_json_fence(
    text: str | None,
) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    if not isinstance(text, str):
        return None, ("result_message_missing",)
    payloads: list[dict[str, Any]] = []
    for match in _JSON_FENCE_RE.finditer(text):
        if (match.group("lang") or "").strip().lower() not in _ALLOWED_FENCE_LANGS:
            continue
        try:
            payload = json.loads(match.group("body"))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    if not payloads:
        return None, ("result_json_fence_missing",)
    if len(payloads) != 1:
        return None, ("result_json_fence_multiple",)
    return payloads[0], ()


def _result_model(kind: object) -> type[LoopResult] | None:
    return {
        "gate": GateVerdict,
        "sync": ContextSyncResult,
        "repair": RepairResult,
        "fix": FixResult,
    }.get(kind)


def _stamp_transport_identity(
    raw: dict[str, Any], identity: BoundaryIdentity | None
) -> dict[str, Any]:
    data = dict(raw)
    if identity is not None:
        for field in ("session_id", "epic_id", "step_id"):
            if field not in data:
                data[field] = getattr(identity, field)
        if "agent_id" not in data and identity.agent_id:
            data["agent_id"] = identity.agent_id
    if "recorded_at" not in data:
        data["recorded_at"] = _stamp_recorded_at()
    return data


def _identity_errors(
    record: LoopResult, identity: BoundaryIdentity | None
) -> ValidationResult | None:
    if identity is None:
        return None
    mismatches: list[tuple[str, str]] = []
    for field in ("session_id", "epic_id", "step_id"):
        actual, expected = str(getattr(record, field)), str(getattr(identity, field))
        if actual != expected:
            mismatches.append((field, actual))
    if identity.agent_id and record.agent_id != identity.agent_id:
        mismatches.append(("agent_id", record.agent_id))
    if not mismatches:
        return None
    return _result(
        False,
        SCHEMA_LOOP_RESULT,
        errors=tuple(
            f"{field} does not match boundary identity (received {value!r})"
            for field, value in mismatches
        ),
        diagnostic_codes=tuple(f"result_wrong_{field}" for field, _ in mismatches),
    )


def validate_boundary(
    schema_id: str,
    payload: str | dict[str, Any],
    *,
    identity: BoundaryIdentity | None = None,
) -> ValidationResult:
    if schema_id in INVENTORY_SCHEMA_MODELS:
        model = INVENTORY_SCHEMA_MODELS[schema_id]
        raw: Any = payload
        if isinstance(payload, str):
            try:
                raw = json.loads(payload)
            except json.JSONDecodeError as exc:
                return _result(
                    False,
                    schema_id,
                    errors=(str(exc),),
                    diagnostic_codes=("result_json_decode_error",),
                )
        if not isinstance(raw, dict):
            return _result(
                False,
                schema_id,
                errors=("payload must be a JSON object",),
                diagnostic_codes=("result_payload_not_object",),
            )
        try:
            return _result(True, schema_id, record=model.model_validate(raw))
        except ValidationError as exc:
            return _result(
                False,
                schema_id,
                errors=tuple(str(error) for error in exc.errors()),
                diagnostic_codes=tuple(
                    "schema_" + str(error.get("type") or "invalid")
                    for error in exc.errors()
                ),
            )
    if schema_id != SCHEMA_LOOP_RESULT:
        diagnostic = (
            "legacy_schema_rejected"
            if str(schema_id).startswith("loop-")
            else "schema_unknown"
        )
        return _result(
            False,
            schema_id,
            errors=(f"unsupported schema: {schema_id!r}",),
            diagnostic_codes=(diagnostic,),
        )
    raw: Any = payload
    if isinstance(payload, str):
        try:
            raw = json.loads(payload)
        except json.JSONDecodeError as exc:
            return _result(
                False,
                schema_id,
                errors=(str(exc),),
                diagnostic_codes=("result_json_decode_error",),
            )
    if not isinstance(raw, dict):
        return _result(
            False,
            schema_id,
            errors=("payload must be a JSON object",),
            diagnostic_codes=("result_payload_not_object",),
        )
    if raw.get("schema") != SCHEMA_LOOP_RESULT:
        diagnostic = (
            "legacy_schema_rejected"
            if str(raw.get("schema") or "").startswith("loop-")
            else "result_schema_invalid"
        )
        return _result(
            False,
            schema_id,
            errors=("payload schema must be loop-result/v1",),
            diagnostic_codes=(diagnostic,),
        )
    raw = _stamp_transport_identity(raw, identity)
    contract = schema_contract(schema_id)
    if contract is not None:
        missing = missing_required_fields(raw, schema_id)
        if missing:
            return _result(
                False,
                schema_id,
                errors=(f"required fields missing: {', '.join(missing)}",),
                diagnostic_codes=("schema_required_fields_missing",),
            )
    model = _result_model(raw.get("kind"))
    if model is None:
        return _result(
            False,
            schema_id,
            errors=(f"unsupported result kind: {raw.get('kind')!r}",),
            diagnostic_codes=("result_kind_invalid",),
        )
    try:
        record = model.model_validate(raw)
    except ValidationError as exc:
        return _result(
            False,
            schema_id,
            errors=tuple(str(error) for error in exc.errors()),
            diagnostic_codes=tuple(
                "schema_" + str(error.get("type") or "invalid")
                for error in exc.errors()
            ),
        )
    mismatch = _identity_errors(record, identity)
    return mismatch if mismatch is not None else _result(True, schema_id, record=record)


def validate_gate_message(
    message: str | None, *, identity: BoundaryIdentity | None = None
) -> ValidationResult:
    payload, diagnostics = extract_json_fence(message)
    if payload is None:
        return _result(
            False, SCHEMA_LOOP_RESULT, errors=diagnostics, diagnostic_codes=diagnostics
        )
    result = validate_boundary(SCHEMA_LOOP_RESULT, payload, identity=identity)
    if result.valid and not isinstance(result.record, GateVerdict):
        return _result(
            False,
            SCHEMA_LOOP_RESULT,
            errors=("result kind must be gate",),
            diagnostic_codes=("result_kind_mismatch",),
        )
    return result


def repair_contract_errors(
    record: RepairResult, *, session_id: str | None = None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if session_id and record.parent_evidence_id != session_id:
        return ("parent_evidence_id must equal the live session_id",), (
            "repair_wrong_parent_evidence_id",
        )
    for blocker in record.remaining_blockers:
        match = _PROMPT_INCOMPLETE_RE.match(blocker.strip())
        if (
            match
            and match.group("section").strip().lower().replace(" ", "_")
            == "parent_evidence_id"
        ):
            return (
                "parent_evidence_id is transport-linked evidence, not a prompt section",
            ), ("repair_invented_prompt_incomplete",)
    return (), ()


def validate_repair_message(
    message: str | None, *, identity: BoundaryIdentity | None = None
) -> ValidationResult:
    payload, diagnostics = extract_json_fence(message)
    if payload is None:
        return _result(
            False, SCHEMA_LOOP_RESULT, errors=diagnostics, diagnostic_codes=diagnostics
        )
    result = validate_boundary(SCHEMA_LOOP_RESULT, payload, identity=identity)
    if not result.valid or not isinstance(result.record, RepairResult):
        return (
            _result(
                False,
                SCHEMA_LOOP_RESULT,
                errors=("result kind must be repair",),
                diagnostic_codes=("result_kind_mismatch",),
            )
            if result.valid
            else result
        )
    errors, codes = repair_contract_errors(
        result.record, session_id=identity.session_id if identity else None
    )
    return (
        result
        if not errors
        else _result(False, SCHEMA_LOOP_RESULT, errors=errors, diagnostic_codes=codes)
    )


def validate_sync_message(
    message: str | None, *, identity: BoundaryIdentity | None = None
) -> ValidationResult:
    payload, diagnostics = extract_json_fence(message)
    if payload is None:
        return _result(
            False, SCHEMA_LOOP_RESULT, errors=diagnostics, diagnostic_codes=diagnostics
        )
    result = validate_boundary(SCHEMA_LOOP_RESULT, payload, identity=identity)
    if result.valid and not isinstance(result.record, ContextSyncResult):
        return _result(
            False,
            SCHEMA_LOOP_RESULT,
            errors=("result kind must be sync",),
            diagnostic_codes=("result_kind_mismatch",),
        )
    return result


def validate_inventory_message(
    message: str | None, *, agent_id: str
) -> ValidationResult:
    schema_id = inventory_schema_for_agent(agent_id)
    if schema_id is None:
        return _result(
            False,
            SCHEMA_VALIDATE_RESULT,
            errors=(f"unsupported inventory agent: {agent_id!r}",),
            diagnostic_codes=("inventory_agent_unknown",),
        )
    payload, diagnostics = extract_json_fence(message)
    if payload is None:
        return _result(
            False, schema_id, errors=diagnostics, diagnostic_codes=diagnostics
        )
    return validate_boundary(schema_id, payload)


__all__ = [
    "BoundaryIdentity",
    "ContextSyncResult",
    "FixResult",
    "GatePayload",
    "GateVerdict",
    "LOOP_GATE_AGENTS",
    "LOOP_RESULT_ALLOWED_KEYS",
    "MANAGED_FIX_AGENTS",
    "MANAGED_INVENTORY_AGENTS",
    "MANAGED_REPAIR_AGENTS",
    "MANAGED_SUBAGENTS",
    "MANAGED_SYNC_AGENTS",
    "PROTOCOL_BLOCKER_IDS",
    "RepairPayload",
    "RepairResult",
    "SCHEMA_LOOP_RESULT",
    "SCHEMA_SUNSET_INVENTORY",
    "SCHEMA_VALIDATE_RESULT",
    "SunsetReport",
    "SyncPayload",
    "ValidationResult",
    "blocker_id_of",
    "extract_json_fence",
    "is_protocol_blocker_row",
    "normalize_agent_id",
    "repair_contract_errors",
    "validate_blocker_rows",
    "validate_boundary",
    "validate_gate_message",
    "validate_inventory_message",
    "validate_repair_message",
    "validate_sync_message",
]
