from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .inventory import (
    INVENTORY_SCHEMA_MODELS,
    MANAGED_INVENTORY_AGENTS,
    SCHEMA_SUNSET_INVENTORY,
    SunsetReport,
    inventory_schema_for_agent,
)
from .schema_registry import missing_required_fields, schema_contract


SCHEMA_GATE_VERDICT = "loop-gate-verdict/v1"
SCHEMA_REPAIR_RESULT = "loop-repair-result/v1"
SCHEMA_BUGFIX_FIX_RESULT = "loop-bugfix-fix-result/v1"
SCHEMA_CONTEXT_SYNC_RESULT = "loop-context-sync-result/v1"
SCHEMA_VALIDATE_RESULT = "loop-validate-result/v1"
GateVerdictValue = Literal["PASS", "FAIL", "BLOCKED"]
RepairStatus = Literal["done", "partial", "fail"]

# Gates owned by the transactional software loop.  Workflow-pack gates such as
# video SCRIPT/EDIT/PUBLISH are not loop phases and must not enter this registry:
# accepting them here makes the boundary parse them, then reject them because no
# live loop phase can own the transition.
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
MANAGED_SUBAGENTS = LOOP_GATE_AGENTS | MANAGED_REPAIR_AGENTS | MANAGED_FIX_AGENTS | MANAGED_SYNC_AGENTS | MANAGED_INVENTORY_AGENTS
REPAIR_RESULT_ONLY_FIELDS = frozenset(
    {
        "parent_evidence_id",
        "recorded_at",
        "agent_id",
        "status",
        "fixed_blockers",
        "remaining_blockers",
        "schema",
        "repair",
    }
)
# Models often copy GATE_IDENTITY / narrative into the repair fence. Strip these
# after alias mapping so product-done repairs are not rejected on schema noise.
REPAIR_IGNORABLE_EXTRA_FIELDS = frozenset(
    {
        "session_id",
        "epic_id",
        "step_id",
        "changed_paths",
        "verification",
        "evidence",
        "evidence_sha256",
        "touched_paths",
        "findings",
        "reason",
        "gate",
        "checkpoints",
        "blockers",
        "repair_status",
        "message",
        "summary",
        "notes",
        "human_summary",
    }
)
# Accept ```json and common schema-tagged fences models emit
# (```loop-gate-verdict/v1, ```loop-repair-result/v1, unlabeled ```).
_JSON_FENCE_RE = re.compile(
    r"```[ \t]*(?P<lang>[\w./+-]*)[^\n`]*\n(?P<body>.*?)\n[ \t]*```",
    re.IGNORECASE | re.DOTALL,
)
_ALLOWED_FENCE_LANGS = frozenset(
    {
        "",
        "json",
        "javascript",
        "js",
        "loop-gate-verdict",
        "loop-gate-verdict/v1",
        "loop-repair-result",
        "loop-repair-result/v1",
        "loop-sunset-inventory",
        "loop-sunset-inventory/v1",
    }
)
_PROMPT_INCOMPLETE_RE = re.compile(r"^prompt_incomplete:(?P<section>.+)$", re.IGNORECASE)
# Machine SoT for FAIL/BLOCKED → gate-repair handoff. Same row shape parent must copy.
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
        "verdict_json_fence_missing",
        "verdict_json_fence_multiple",
    }
)

# One wire contract for every managed gate.  The boundary owns validation; the
# child only returns this object in its final fenced response.
GATE_VERDICT_ALLOWED_KEYS = (
    "schema",
    "agent_id",
    "verdict",
    "step_id",
    "session_id",
    "epic_id",
    "recorded_at",
    "evidence_sha256",
    "blockers",
)
CONTEXT_SYNC_ALLOWED_KEYS = (
    "schema",
    "agent_id",
    "epic_id",
    "status",
    "sync_path",
    "session_id",
    "recorded_at",
)


def gate_reject_reason(
    *,
    retry_number: int,
    max_retries: int,
    diagnostic_codes: list[str] | tuple[str, ...],
    errors: list[str] | tuple[str, ...],
    payload: dict[str, Any] | None = None,
) -> str:
    extras: list[str] = []
    if isinstance(payload, dict):
        extras = sorted(key for key in payload if key not in GATE_VERDICT_ALLOWED_KEYS)
    lines = [
        f"return one valid {SCHEMA_GATE_VERDICT} JSON fence (retry {retry_number}/{max_retries})",
        f"allowed_keys={','.join(GATE_VERDICT_ALLOWED_KEYS)}",
    ]
    if extras:
        lines.append(f"forbidden_keys_present={','.join(extras)}")
    if diagnostic_codes:
        lines.append("diagnostic_codes=" + ",".join(str(code) for code in diagnostic_codes))
    if errors:
        lines.append("errors=" + " | ".join(str(error)[:240] for error in errors[:3]))
    lines.append(
        "The boundary stamps blank agent_id/recorded_at (and blank GATE_IDENTITY fields) "
        "from the live cursor; only wrong values or missing product fields require a re-emit."
    )
    return "; ".join(lines)


def blocker_id_of(row: str) -> str:
    return str(row or "").split("|", 1)[0].strip()


def is_protocol_blocker_row(row: str) -> bool:
    blocker_id = blocker_id_of(row).lower()
    if not blocker_id:
        return False
    if blocker_id in PROTOCOL_BLOCKER_IDS:
        return True
    return (
        blocker_id.startswith("prompt_incomplete")
        or blocker_id.startswith("schema_")
        or blocker_id.startswith("checklist_empty")
        or blocker_id.startswith("verdict_wrong_")
        or blocker_id.startswith("session_mismatch")
    )


def validate_blocker_rows(rows: list[str]) -> list[str]:
    cleaned: list[str] = []
    for item in rows:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("blockers must be a list of non-empty strings")
        row = " ".join(item.split())
        if _BLOCKER_ROW_RE.match(row) is None:
            raise ValueError(
                "each blocker must be '<id> | <path> | <concrete_fix>' "
                f"(received {item!r})"
            )
        cleaned.append(row)
    return cleaned


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _stamp_recorded_at() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_repair_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Map common LLM aliases, then keep only RepairResult keys.

    Preserves fail-closed semantics: unknown product fields are dropped, but
    GATE_IDENTITY / narrative extras no longer cause schema_extra_forbidden.
    """
    data = dict(raw)
    if "status" not in data and isinstance(data.get("repair_status"), str):
        data["status"] = data["repair_status"]
    if "remaining_blockers" not in data and isinstance(data.get("blockers"), list):
        data["remaining_blockers"] = data["blockers"]
    if "fixed_blockers" not in data:
        data["fixed_blockers"] = []
    if "remaining_blockers" not in data:
        data["remaining_blockers"] = []
    if _blank(data.get("recorded_at")):
        data["recorded_at"] = _stamp_recorded_at()
    if _blank(data.get("agent_id")):
        data["agent_id"] = "gate-repair"
    return {key: value for key, value in data.items() if key in REPAIR_RESULT_ONLY_FIELDS}


def normalize_gate_payload(
    raw: dict[str, Any],
    *,
    identity: BoundaryIdentity | None = None,
) -> dict[str, Any]:
    """Stamp blanks + drop narrative extras; never overwrite wrong identity values.

    Models add reason/evidence/gate prose and omit agent_id/recorded_at. Restarting
    the whole phase for that is waste. Keep only GATE_VERDICT_ALLOWED_KEYS.
    """
    data = dict(raw)
    verdict = data.get("verdict")
    if isinstance(verdict, str) and verdict.strip():
        data["verdict"] = verdict.strip().upper()
    if identity is not None:
        for field in ("session_id", "epic_id", "step_id"):
            if _blank(data.get(field)):
                data[field] = getattr(identity, field)
        if _blank(data.get("agent_id")) and identity.agent_id:
            data["agent_id"] = identity.agent_id
    if _blank(data.get("recorded_at")):
        data["recorded_at"] = _stamp_recorded_at()
    return {key: value for key, value in data.items() if key in GATE_VERDICT_ALLOWED_KEYS}


def normalize_context_sync_payload(
    raw: dict[str, Any],
    *,
    session_id: str | None = None,
    epic_id: str | None = None,
) -> dict[str, Any]:
    data = dict(raw)
    if _blank(data.get("agent_id")):
        data["agent_id"] = "context-sync"
    if _blank(data.get("session_id")) and session_id:
        data["session_id"] = session_id
    if _blank(data.get("epic_id")) and epic_id:
        data["epic_id"] = epic_id
    if _blank(data.get("recorded_at")):
        data["recorded_at"] = _stamp_recorded_at()
    status = data.get("status")
    if isinstance(status, str) and status.strip():
        data["status"] = status.strip().lower()
    return {key: value for key, value in data.items() if key in CONTEXT_SYNC_ALLOWED_KEYS}


def normalize_agent_id(value: str | None) -> str:
    return str(value or "").strip().lower()


class GateVerdict(BaseModel):
    schema_id: str = Field(
        default=SCHEMA_GATE_VERDICT,
        validation_alias="schema",
        serialization_alias="schema",
    )
    agent_id: str
    verdict: GateVerdictValue
    step_id: str
    session_id: str
    epic_id: str
    recorded_at: str
    evidence_sha256: str | None = None
    blockers: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("schema_id")
    @classmethod
    def validate_schema(cls, value: str) -> str:
        if value != SCHEMA_GATE_VERDICT:
            raise ValueError(f"unsupported schema: {value!r}")
        return value

    @field_validator("agent_id", "step_id", "session_id", "epic_id", mode="before")
    @classmethod
    def require_non_empty_string(cls, value: object) -> object:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("agent_id")
    @classmethod
    def normalize_agent(cls, value: str) -> str:
        normalized = normalize_agent_id(value)
        if normalized not in LOOP_GATE_AGENTS:
            raise ValueError(f"unsupported gate agent: {value!r}")
        return normalized

    @field_validator("recorded_at")
    @classmethod
    def validate_recorded_at(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("recorded_at must be a non-empty ISO 8601 timestamp")
        cleaned = value.strip().replace("Z", "+00:00")
        try:
            datetime.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError("recorded_at must be a valid ISO 8601 timestamp") from exc
        return value.strip()

    @field_validator("blockers", mode="before")
    @classmethod
    def normalize_blockers(cls, value: object) -> object:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("blockers must be a list of strings")
        return validate_blocker_rows([str(item) for item in value])

    @model_validator(mode="after")
    def blockers_match_verdict(self) -> GateVerdict:
        if self.verdict == "BLOCKED" and self.agent_id != "verify-qa":
            raise ValueError("BLOCKED is reserved for verify-qa; other gates use FAIL with blockers")
        if self.verdict == "PASS":
            if self.blockers:
                raise ValueError("PASS forbids non-empty blockers")
            return self
        if not self.blockers:
            raise ValueError(
                "FAIL/BLOCKED requires non-empty blockers "
                "('<id> | <path> | <concrete_fix>'); bare FAIL is forbidden"
            )
        return self


class StructuredRepairPayload(BaseModel):
    operation: str
    classification: Literal["schema", "product", "runtime", "board", "workflow"]
    input_hash: str
    error: str
    changed_paths: list[str] = Field(default_factory=list)
    verification: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid")

    @field_validator("operation", "classification", "input_hash", "error", mode="before")
    @classmethod
    def require_text(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("changed_paths", "verification", mode="before")
    @classmethod
    def require_list(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError("must be a list of non-empty strings")
        return [item.strip() for item in value]


class RepairResult(BaseModel):
    schema_id: str = Field(
        default=SCHEMA_REPAIR_RESULT,
        validation_alias="schema",
        serialization_alias="schema",
    )
    agent_id: str
    parent_evidence_id: str
    status: RepairStatus
    fixed_blockers: list[str]
    remaining_blockers: list[str]
    recorded_at: str
    repair: "StructuredRepairPayload | None" = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("schema_id")
    @classmethod
    def validate_schema(cls, value: str) -> str:
        if value != SCHEMA_REPAIR_RESULT:
            raise ValueError(f"unsupported schema: {value!r}")
        return value

    @field_validator("agent_id", "parent_evidence_id", "recorded_at", mode="before")
    @classmethod
    def require_non_empty_string(cls, value: object) -> object:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("fixed_blockers", "remaining_blockers", mode="before")
    @classmethod
    def require_string_list(cls, value: object) -> object:
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError("must be a list of non-empty strings")
        return [item.strip() for item in value]

    @field_validator("recorded_at")
    @classmethod
    def validate_repair_timestamp(cls, value: str) -> str:
        cleaned = value.replace("Z", "+00:00")
        try:
            datetime.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError("recorded_at must be a valid ISO 8601 timestamp") from exc
        return value


class BugfixFixResult(BaseModel):
    schema_id: str = Field(
        default=SCHEMA_BUGFIX_FIX_RESULT,
        validation_alias="schema",
        serialization_alias="schema",
    )
    agent_id: str
    item_id: str
    status: Literal["done", "fail"]
    changed_paths: list[str]
    evidence: str
    session_id: str
    epic_id: str
    recorded_at: str

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("schema_id")
    @classmethod
    def validate_schema(cls, value: str) -> str:
        if value != SCHEMA_BUGFIX_FIX_RESULT:
            raise ValueError(f"unsupported schema: {value!r}")
        return value

    @field_validator("agent_id", "item_id", "evidence", "session_id", "epic_id", "recorded_at", mode="before")
    @classmethod
    def require_non_empty_string(cls, value: object) -> object:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("agent_id")
    @classmethod
    def validate_agent(cls, value: str) -> str:
        normalized = normalize_agent_id(value)
        if normalized not in MANAGED_FIX_AGENTS:
            raise ValueError(f"unsupported fix agent: {value!r}")
        return normalized

    @field_validator("changed_paths", mode="before")
    @classmethod
    def require_string_list(cls, value: object) -> object:
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError("must be a list of non-empty strings")
        return [item.strip() for item in value]

    @field_validator("recorded_at")
    @classmethod
    def validate_timestamp(cls, value: str) -> str:
        cleaned = value.replace("Z", "+00:00")
        try:
            datetime.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError("recorded_at must be a valid ISO 8601 timestamp") from exc
        return value



class ContextSyncResult(BaseModel):
    schema_id: str = Field(
        default=SCHEMA_CONTEXT_SYNC_RESULT,
        validation_alias="schema",
        serialization_alias="schema",
    )
    agent_id: str
    epic_id: str
    status: Literal["done", "fail"]
    sync_path: str
    session_id: str
    recorded_at: str

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("schema_id")
    @classmethod
    def validate_schema(cls, value: str) -> str:
        if value != SCHEMA_CONTEXT_SYNC_RESULT:
            raise ValueError(f"unsupported schema: {value!r}")
        return value

    @field_validator("agent_id", "epic_id", "sync_path", "session_id", "recorded_at", mode="before")
    @classmethod
    def require_non_empty_string(cls, value: object) -> object:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("agent_id")
    @classmethod
    def validate_agent(cls, value: str) -> str:
        normalized = normalize_agent_id(value)
        if normalized not in MANAGED_SYNC_AGENTS:
            raise ValueError(f"unsupported sync agent: {value!r}")
        return normalized

    @field_validator("recorded_at")
    @classmethod
    def validate_timestamp(cls, value: str) -> str:
        cleaned = value.replace("Z", "+00:00")
        try:
            datetime.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError("recorded_at must be a valid ISO 8601 timestamp") from exc
        return value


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
        valid=valid,
        schema_id=schema_id,
        errors=tuple(errors),
        diagnostic_codes=tuple(diagnostic_codes),
        record=record,
    )


def extract_json_fence(text: str | None) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    if not isinstance(text, str):
        return None, ("verdict_message_missing",)
    payloads: list[dict[str, Any]] = []
    for match in _JSON_FENCE_RE.finditer(text):
        lang = (match.group("lang") or "").strip().lower()
        if lang and lang not in _ALLOWED_FENCE_LANGS and not lang.startswith("loop-"):
            continue
        try:
            payload = json.loads(match.group("body"))
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    if not payloads:
        return None, ("verdict_json_fence_missing",)
    if len(payloads) == 1:
        return payloads[0], ()
    # Prefer the unique loop-* schema fence when prose also contains helper JSON.
    schema_hits = [
        item
        for item in payloads
        if str(item.get("schema") or "").startswith("loop-")
    ]
    if len(schema_hits) == 1:
        return schema_hits[0], ()
    return None, ("verdict_json_fence_multiple",)


def validate_boundary(
    schema_id: str,
    payload: str | dict[str, Any],
    *,
    identity: BoundaryIdentity | None = None,
) -> ValidationResult:
    schema_models: dict[str, type[BaseModel]] = {
        SCHEMA_GATE_VERDICT: GateVerdict,
        SCHEMA_REPAIR_RESULT: RepairResult,
        SCHEMA_BUGFIX_FIX_RESULT: BugfixFixResult,
        SCHEMA_CONTEXT_SYNC_RESULT: ContextSyncResult,
        **INVENTORY_SCHEMA_MODELS,
    }
    model = schema_models.get(schema_id)
    if model is None:
        return _result(
            False,
            schema_id,
            errors=(f"unknown schema: {schema_id!r}",),
            diagnostic_codes=("schema_unknown",),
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
                diagnostic_codes=("verdict_json_decode_error",),
            )
    if not isinstance(raw, dict):
        return _result(
            False,
            schema_id,
            errors=("payload must be a JSON object",),
            diagnostic_codes=("verdict_payload_not_object",),
        )
    if "schema" not in raw:
        return _result(
            False,
            schema_id,
            errors=("payload must explicitly contain schema",),
            diagnostic_codes=("verdict_schema_missing",),
        )
    if schema_id == SCHEMA_REPAIR_RESULT:
        raw = normalize_repair_payload(raw)
    elif schema_id == SCHEMA_GATE_VERDICT:
        raw = normalize_gate_payload(raw, identity=identity)
    elif schema_id == SCHEMA_CONTEXT_SYNC_RESULT:
        raw = normalize_context_sync_payload(
            raw,
            session_id=identity.session_id if identity is not None else None,
            epic_id=identity.epic_id if identity is not None else None,
        )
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
    try:
        record = model.model_validate(raw)
    except ValidationError as exc:
        errors = tuple(str(error) for error in exc.errors())
        codes = tuple(
            "schema_" + str(error.get("type") or "invalid")
            for error in exc.errors()
        )
        return _result(False, schema_id, errors=errors, diagnostic_codes=codes)

    if identity is None or schema_id != SCHEMA_GATE_VERDICT:
        return _result(True, schema_id, record=record)

    mismatches: list[tuple[str, str]] = []
    for field in ("session_id", "epic_id", "step_id"):
        expected = str(getattr(identity, field))
        actual = str(getattr(record, field))
        if actual != expected:
            mismatches.append((field, actual))
    if identity.agent_id:
        expected_agent = normalize_agent_id(identity.agent_id)
        if record.agent_id != expected_agent:
            mismatches.append(("agent_id", record.agent_id))
    if mismatches:
        errors = tuple(
            f"{field} does not match boundary identity (received {value!r})"
            for field, value in mismatches
        )
        codes = tuple(f"verdict_wrong_{field}" for field, _ in mismatches)
        return _result(False, schema_id, errors=errors, diagnostic_codes=codes)
    return _result(True, schema_id, record=record)


def validate_message(
    message: str | None,
    *,
    identity: BoundaryIdentity | None = None,
) -> ValidationResult:
    payload, diagnostics = extract_json_fence(message)
    if payload is None:
        return _result(
            False,
            SCHEMA_GATE_VERDICT,
            errors=diagnostics,
            diagnostic_codes=diagnostics,
        )
    return validate_boundary(SCHEMA_GATE_VERDICT, payload, identity=identity)


def repair_contract_errors(
    record: RepairResult,
    *,
    session_id: str | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    errors: list[str] = []
    codes: list[str] = []
    if session_id and record.parent_evidence_id != session_id:
        errors.append(
            "parent_evidence_id must equal GATE_IDENTITY session_id "
            f"(expected {session_id!r}, received {record.parent_evidence_id!r})"
        )
        codes.append("repair_wrong_parent_evidence_id")
    for blocker in record.remaining_blockers:
        match = _PROMPT_INCOMPLETE_RE.match(blocker.strip())
        if match is None:
            continue
        section = match.group("section").strip().lower().replace(" ", "_")
        if section in REPAIR_RESULT_ONLY_FIELDS or section.replace("-", "_") in REPAIR_RESULT_ONLY_FIELDS:
            errors.append(
                "parent_evidence_id and other result-only fields are never missing prompt sections; "
                f"copy GATE_IDENTITY session_id into parent_evidence_id and repair BLOCKERS "
                f"(forbidden remaining_blocker {blocker!r})"
            )
            codes.append("repair_invented_prompt_incomplete")
    return tuple(errors), tuple(codes)


def validate_repair_message(
    message: str | None,
    *,
    session_id: str | None = None,
) -> ValidationResult:
    payload, diagnostics = extract_json_fence(message)
    if payload is None:
        return _result(
            False,
            SCHEMA_REPAIR_RESULT,
            errors=diagnostics,
            diagnostic_codes=diagnostics,
        )
    result = validate_boundary(SCHEMA_REPAIR_RESULT, payload)
    if not result.valid or result.record is None:
        return result
    if not isinstance(result.record, RepairResult):
        return result
    errors, codes = repair_contract_errors(result.record, session_id=session_id)
    if errors:
        return _result(
            False,
            SCHEMA_REPAIR_RESULT,
            errors=errors,
            diagnostic_codes=codes,
        )
    return result


def validate_context_sync_message(
    message: str | None,
    *,
    session_id: str | None = None,
    epic_id: str | None = None,
) -> ValidationResult:
    payload, diagnostics = extract_json_fence(message)
    if payload is None:
        return _result(
            False,
            SCHEMA_CONTEXT_SYNC_RESULT,
            errors=diagnostics,
            diagnostic_codes=diagnostics,
        )
    identity = None
    if session_id or epic_id:
        identity = BoundaryIdentity(
            session_id=str(session_id or ""),
            epic_id=str(epic_id or ""),
            step_id="DONE",
            agent_id="context-sync",
        )
    if isinstance(payload, dict):
        payload = normalize_context_sync_payload(
            payload,
            session_id=session_id,
            epic_id=epic_id,
        )
    result = validate_boundary(SCHEMA_CONTEXT_SYNC_RESULT, payload, identity=identity)
    if not result.valid or result.record is None:
        return result
    if not isinstance(result.record, ContextSyncResult):
        return result
    mismatches: list[tuple[str, str, str]] = []
    if session_id and result.record.session_id != session_id:
        mismatches.append(("session_id", result.record.session_id, session_id))
    if epic_id and result.record.epic_id != epic_id:
        mismatches.append(("epic_id", result.record.epic_id, epic_id))
    if mismatches:
        return _result(
            False,
            SCHEMA_CONTEXT_SYNC_RESULT,
            errors=tuple(
                f"{field} does not match boundary identity (received {actual!r})"
                for field, actual, _expected in mismatches
            ),
            diagnostic_codes=tuple(f"context_sync_wrong_{field}" for field, _actual, _expected in mismatches),
        )
    return result


def validate_inventory_message(
    message: str | None,
    *,
    agent_id: str,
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
            False,
            schema_id,
            errors=diagnostics,
            diagnostic_codes=diagnostics,
        )
    return validate_boundary(schema_id, payload)


__all__ = [
    "BoundaryIdentity",
    "GATE_VERDICT_ALLOWED_KEYS",
    "CONTEXT_SYNC_ALLOWED_KEYS",
    "GateVerdict",
    "LOOP_GATE_AGENTS",
    "MANAGED_INVENTORY_AGENTS",
    "MANAGED_REPAIR_AGENTS",
    "MANAGED_FIX_AGENTS",
    "MANAGED_SYNC_AGENTS",
    "MANAGED_SUBAGENTS",
    "PROTOCOL_BLOCKER_IDS",
    "REPAIR_IGNORABLE_EXTRA_FIELDS",
    "REPAIR_RESULT_ONLY_FIELDS",
    "SCHEMA_GATE_VERDICT",
    "SCHEMA_REPAIR_RESULT",
    "SCHEMA_BUGFIX_FIX_RESULT",
    "SCHEMA_CONTEXT_SYNC_RESULT",
    "SCHEMA_SUNSET_INVENTORY",
    "SCHEMA_VALIDATE_RESULT",
    "gate_reject_reason",
    "RepairResult",
    "StructuredRepairPayload",
    "BugfixFixResult",
    "ContextSyncResult",
    "SunsetReport",
    "ValidationResult",
    "blocker_id_of",
    "extract_json_fence",
    "is_protocol_blocker_row",
    "normalize_context_sync_payload",
    "normalize_gate_payload",
    "normalize_repair_payload",
    "validate_blocker_rows",
    "normalize_agent_id",
    "repair_contract_errors",
    "validate_boundary",
    "validate_context_sync_message",
    "validate_inventory_message",
    "validate_message",
    "validate_repair_message",
]
