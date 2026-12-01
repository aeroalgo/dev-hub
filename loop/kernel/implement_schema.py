from __future__ import annotations

from pathlib import Path
from datetime import date
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .schema_registry import missing_required_fields

SCHEMA_IMPLEMENT = "epic-implement/v1"

ImplementStepStatus = Literal["in_progress", "completed"]
CheckpointStatus = Literal["pending", "done"]

WIRE_EVIDENCE_KEYS: tuple[str, ...] = (
    "call_sites",
    "enforce_path",
    "dual_path_rg",
    "instruction_rg",
)
IDENTITY_KEYS: tuple[str, ...] = (
    "schema",
    "role",
    "step_id",
    "plan_id",
    "task_id",
    "title",
    "date",
    "status",
)
LIST_KEYS: tuple[str, ...] = (
    "done",
    "files",
    "deletes",
    "tests",
    "integration_check",
)

STEP_STATUS_ALIASES: dict[str, ImplementStepStatus] = {
    "in-progress": "in_progress",
    "inprogress": "in_progress",
    "progress": "in_progress",
    "wip": "in_progress",
    "active": "in_progress",
    "complete": "completed",
    "done": "completed",
    "finished": "completed",
    "passed": "completed",
}

CHECKPOINT_STATUS_ALIASES: dict[str, CheckpointStatus] = {
    "pass": "done",
    "passed": "done",
    "complete": "done",
    "completed": "done",
    "ok": "done",
    "success": "done",
    "fixed": "done",
    "green": "done",
    "todo": "pending",
    "open": "pending",
    "wip": "pending",
    "in_progress": "pending",
    "in-progress": "pending",
}


def _norm_token(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "_")


def coerce_step_status(value: Any) -> ImplementStepStatus:
    raw = _norm_token(value)
    if raw in {"in_progress", "completed"}:
        return raw  # type: ignore[return-value]
    if raw in STEP_STATUS_ALIASES:
        return STEP_STATUS_ALIASES[raw]
    raise ValueError(
        f"implement status must be one of ['in_progress', 'completed'] "
        f"(aliases: {sorted(STEP_STATUS_ALIASES)}); got {value!r}"
    )


def coerce_checkpoint_status(value: Any) -> CheckpointStatus:
    raw = _norm_token(value)
    if raw in {"pending", "done"}:
        return raw  # type: ignore[return-value]
    if raw in CHECKPOINT_STATUS_ALIASES:
        return CHECKPOINT_STATUS_ALIASES[raw]
    raise ValueError(
        f"checkpoint status must be one of ['pending', 'done'] "
        f"(aliases: {sorted(CHECKPOINT_STATUS_ALIASES)}); got {value!r}"
    )


class ImplementCheckpoint(BaseModel):
    id: str
    criterion: str = ""
    status: CheckpointStatus
    verify: str | None = None

    model_config = ConfigDict(extra="allow")

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> CheckpointStatus:
        return coerce_checkpoint_status(value)


class ImplementArtifact(BaseModel):
    schema_id: str = Field(
        validation_alias="schema",
        serialization_alias="schema",
    )
    role: str
    step_id: str
    plan_id: str
    task_id: str
    title: str
    date: str
    status: ImplementStepStatus
    done: list[Any] = Field(default_factory=list)
    files: list[Any] = Field(default_factory=list)
    deletes: list[Any] = Field(default_factory=list)
    tests: list[Any] = Field(default_factory=list)
    integration_check: list[Any] = Field(default_factory=list)
    checkpoints: list[ImplementCheckpoint] = Field(default_factory=list)
    wire_complete: dict[str, Any] | None = None
    element_ref: str | None = None
    gaps: Any = None
    grep_control: list[Any] | None = None
    verification_results: list[Any] | None = None
    discovery: list[Any] | None = None

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    @field_validator("schema_id")
    @classmethod
    def _schema(cls, value: str) -> str:
        if value != SCHEMA_IMPLEMENT:
            raise ValueError(f"unsupported implement schema: {value!r}")
        return value

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> ImplementStepStatus:
        return coerce_step_status(value)

    @field_validator("role", "step_id", "plan_id", "task_id", "title", mode="before")
    @classmethod
    def _required_text(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("date", mode="before")
    @classmethod
    def _date(cls, value: Any) -> str:
        if isinstance(value, date):
            return value.isoformat()
        if not isinstance(value, str) or not value.strip():
            raise ValueError("date must be an ISO date")
        try:
            date.fromisoformat(value.strip())
        except ValueError as exc:
            raise ValueError("date must be an ISO date") from exc
        return value.strip()

    @field_validator("role")
    @classmethod
    def _role(cls, value: str) -> str:
        normalized = "integration" if value.lower() == "integ" else value.lower()
        if normalized not in {"back", "front", "app", "integration"}:
            raise ValueError(f"unsupported implement role: {value!r}")
        return normalized

    @field_validator("done", "files", "deletes", "tests", "integration_check", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list[Any]:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        raise ValueError("must be a list")

    @field_validator("checkpoints", mode="before")
    @classmethod
    def _checkpoints(cls, value: Any) -> list[Any]:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        raise ValueError("checkpoints must be a list")

    @model_validator(mode="after")
    def _role_contract(self) -> "ImplementArtifact":
        if self.role == "app" and self.wire_complete is None:
            raise ValueError("APP implement artifact requires wire_complete evidence")
        if self.role == "integration":
            missing = [
                field
                for field in ("element_ref", "gaps", "grep_control", "verification_results")
                if getattr(self, field) is None
            ]
            if missing:
                raise ValueError(f"integration implement artifact missing fields {missing}")
        return self


def _coerce_payload_aliases(payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Normalize known aliases in-place; return (payload, human repairs)."""
    repairs: list[str] = []
    if "status" in payload:
        before = payload.get("status")
        try:
            after = coerce_step_status(before)
        except ValueError:
            after = before
        if after != before:
            payload["status"] = after
            repairs.append(f"status: {before!r} → {after!r}")
    checkpoints = payload.get("checkpoints")
    if isinstance(checkpoints, list):
        for index, item in enumerate(checkpoints):
            if not isinstance(item, dict) or "status" not in item:
                continue
            before = item.get("status")
            try:
                after = coerce_checkpoint_status(before)
            except ValueError:
                continue
            if after != before:
                item["status"] = after
                repairs.append(f"checkpoints[{index}].status: {before!r} → {after!r}")
    return payload, repairs


def app_wire_scaffold() -> dict[str, Any]:
    """Machine-owned APP wire_complete shell. Evidence lists stay empty until the agent fills them."""
    return {
        "deny_old_proven": True,
        "call_sites": [],
        "enforce_path": [],
        "dual_path_rg": [],
        "instruction_rg": [],
    }


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _dump_yaml(payload: dict[str, Any]) -> str:
    return yaml.safe_dump(
        payload,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    )


def _normalize_implement_role(role: str) -> str:
    value = str(role or "").strip().lower()
    if value == "integration":
        return "integ"
    return value


def _extract_files(decompose: dict[str, Any]) -> list[str]:
    files: list[str] = []
    raw_files = decompose.get("files")
    if isinstance(raw_files, list):
        files.extend(str(item).strip() for item in raw_files if str(item).strip())
    if files:
        return list(dict.fromkeys(files))
    contract = decompose.get("plan_contract")
    if isinstance(contract, dict):
        layout = contract.get("layout_paths")
        if isinstance(layout, list):
            files.extend(str(item).strip() for item in layout if str(item).strip())
    if files:
        return list(dict.fromkeys(files))
    context = decompose.get("context")
    if isinstance(context, dict):
        produces = context.get("produces")
        if isinstance(produces, list):
            for item in produces:
                if isinstance(item, dict):
                    path = str(item.get("path") or "").strip()
                    if path:
                        files.append(path)
                elif isinstance(item, str) and item.strip():
                    files.append(item.strip())
    return list(dict.fromkeys(files))


def _extract_checkpoints(decompose: dict[str, Any]) -> list[dict[str, Any]]:
    checkpoints: list[dict[str, Any]] = []
    raw = decompose.get("checkpoints")
    if not isinstance(raw, list):
        return checkpoints
    for item in raw:
        if not isinstance(item, dict):
            continue
        cp_id = str(item.get("id") or "").strip()
        if not cp_id:
            continue
        entry: dict[str, Any] = {
            "id": cp_id,
            "criterion": str(item.get("criterion") or "").strip(),
            "status": "pending",
        }
        verify = item.get("verify")
        if isinstance(verify, str) and verify.strip():
            entry["verify"] = verify.strip()
        checkpoints.append(entry)
    return checkpoints


def _extract_string_list(decompose: dict[str, Any], field: str) -> list[str]:
    raw = decompose.get(field)
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def build_implement_identity(
    *,
    role: str,
    epic_id: str,
    step_id: str,
    title: str | None = None,
    task_id: str | None = None,
    date_value: str | None = None,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA_IMPLEMENT,
        "role": _normalize_implement_role(role),
        "step_id": str(step_id).strip(),
        "plan_id": str(epic_id).strip(),
        "task_id": str(task_id or epic_id).strip(),
        "title": str(title or f"{step_id} — IMPLEMENT").strip(),
        "date": str(date_value or date.today().isoformat()).strip(),
        "status": "in_progress",
    }


def build_implement_seed_payload(
    *,
    identity: dict[str, Any],
    decompose: dict[str, Any] | None = None,
    ensure_wire: bool = False,
) -> dict[str, Any]:
    decompose = decompose or {}
    payload: dict[str, Any] = {key: identity[key] for key in IDENTITY_KEYS if key in identity}
    payload["done"] = []
    payload["files"] = _extract_files(decompose)
    payload["deletes"] = _extract_string_list(decompose, "deletes")
    payload["tests"] = _extract_string_list(decompose, "verify")
    payload["integration_check"] = []
    payload["checkpoints"] = _extract_checkpoints(decompose)
    if payload["checkpoints"]:
        payload["resume_from"] = payload["checkpoints"][0]["id"]
    wire_required = ensure_wire or bool(decompose.get("wire_complete_required") is True)
    role = str(payload.get("role") or "").strip().lower()
    if role == "app" or wire_required:
        payload["wire_complete"] = app_wire_scaffold()
    if role in {"integ", "integration"}:
        shard_name = str(decompose.get("step_id") or identity.get("step_id") or "e01").strip()
        plan_id = str(identity.get("plan_id") or "").strip()
        payload.setdefault(
            "element_ref",
            f"memory-bank/integration/plan/{plan_id}/yaml/steps/{shard_name}.yaml",
        )
        payload.setdefault("gaps", {"status": "none"})
        payload.setdefault("grep_control", [])
        payload.setdefault("verification_results", [])
        payload.setdefault("discovery", [])
    return payload


def backfill_implement_payload(
    payload: dict[str, Any],
    identity: dict[str, Any],
    *,
    decompose: dict[str, Any] | None = None,
    ensure_wire: bool = False,
) -> list[str]:
    """Fill missing identity / list types / APP wire scaffold. Does not invent evidence text."""
    repairs: list[str] = []
    decompose = decompose or {}
    for key in IDENTITY_KEYS:
        if key not in identity:
            continue
        if _blank(payload.get(key)):
            payload[key] = identity[key]
            repairs.append(f"{key}: seeded from cursor/decompose")
    for key in LIST_KEYS:
        if key not in payload or payload.get(key) is None:
            payload[key] = []
            repairs.append(f"{key}: []")
        elif not isinstance(payload.get(key), list):
            payload[key] = []
            repairs.append(f"{key}: coerced to list")
    if not payload.get("files"):
        files = _extract_files(decompose)
        if files:
            payload["files"] = files
            repairs.append("files: seeded from decompose")
    if not payload.get("checkpoints"):
        checkpoints = _extract_checkpoints(decompose)
        if checkpoints:
            payload["checkpoints"] = checkpoints
            repairs.append("checkpoints: seeded from decompose")
            if not payload.get("resume_from"):
                payload["resume_from"] = checkpoints[0]["id"]
    if not payload.get("tests"):
        tests = _extract_string_list(decompose, "verify")
        if tests:
            payload["tests"] = tests
            repairs.append("tests: seeded from decompose.verify")
    if not payload.get("deletes"):
        deletes = _extract_string_list(decompose, "deletes")
        if deletes:
            payload["deletes"] = deletes
            repairs.append("deletes: seeded from decompose")
    role = str(payload.get("role") or identity.get("role") or "").strip().lower()
    wire_required = (
        ensure_wire
        or role == "app"
        or bool(decompose.get("wire_complete_required") is True)
    )
    if wire_required:
        wire = payload.get("wire_complete")
        if not isinstance(wire, dict):
            payload["wire_complete"] = app_wire_scaffold()
            repairs.append("wire_complete: APP scaffold")
        else:
            if wire.get("deny_old_proven") is not True:
                wire["deny_old_proven"] = True
                repairs.append("wire_complete.deny_old_proven: true")
            for key in WIRE_EVIDENCE_KEYS:
                if key not in wire or wire.get(key) is None:
                    wire[key] = []
                    repairs.append(f"wire_complete.{key}: []")
    return repairs


def ensure_implement_artifact(
    path: Path,
    *,
    role: str,
    epic_id: str,
    step_id: str,
    title: str | None = None,
    decompose: dict[str, Any] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create or backfill implement YAML. Evidence texts stay empty until the agent fills them."""
    decompose = decompose or {}
    identity = build_implement_identity(
        role=role,
        epic_id=epic_id,
        step_id=step_id,
        title=title or str(decompose.get("title") or "") or None,
    )
    ensure_wire = (
        identity["role"] == "app" or bool(decompose.get("wire_complete_required") is True)
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    if overwrite or not path.is_file():
        payload = build_implement_seed_payload(
            identity=identity,
            decompose=decompose,
            ensure_wire=ensure_wire,
        )
        path.write_text(_dump_yaml(payload), encoding="utf-8")
        return {
            "ok": True,
            "created": True,
            "path": str(path),
            "repairs": ["created from decompose/cursor identity"],
        }
    original = path.read_text(encoding="utf-8")
    try:
        payload = yaml.safe_load(original) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid implement YAML: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"implement YAML root must be a mapping: {path}")
    repairs = backfill_implement_payload(
        payload,
        identity,
        decompose=decompose,
        ensure_wire=ensure_wire,
    )
    if repairs:
        path.write_text(_dump_yaml(payload), encoding="utf-8")
    return {
        "ok": True,
        "created": False,
        "path": str(path),
        "repairs": repairs,
    }


def _rewrite_status_aliases(text: str) -> str:
    """Surgical rewrite of status aliases; preserves comments/order."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_checkpoints = False
    checkpoints_indent: int | None = None
    for line in lines:
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        if stripped.startswith("#") or not stripped.strip():
            out.append(line)
            continue
        key = stripped.split(":", 1)[0].strip()
        if key == "checkpoints" and ":" in stripped:
            in_checkpoints = True
            checkpoints_indent = indent
            out.append(line)
            continue
        if in_checkpoints and checkpoints_indent is not None and indent <= checkpoints_indent and key != "-":
            in_checkpoints = False
            checkpoints_indent = None
        if key == "status" and ":" in stripped:
            raw_value = stripped.split(":", 1)[1].strip()
            # drop inline comment for parse; keep original suffix rewrite via full match
            value_token = raw_value.split("#", 1)[0].strip().strip("\"'")
            try:
                if in_checkpoints:
                    coerced = coerce_checkpoint_status(value_token)
                else:
                    coerced = coerce_step_status(value_token)
            except ValueError:
                out.append(line)
                continue
            if _norm_token(value_token) != coerced:
                comment = ""
                if "#" in raw_value:
                    comment = " #" + raw_value.split("#", 1)[1]
                # preserve list-item dash indent style
                prefix = line[: len(line) - len(stripped)]
                out.append(f"{prefix}status: {coerced}{comment}\n" if line.endswith("\n") else f"{prefix}status: {coerced}{comment}")
                continue
        out.append(line)
    return "".join(out)


def validate_implement_artifact(
    path: Path,
    *,
    expected_step_id: str | None = None,
    expected_plan_id: str | None = None,
    rewrite: bool = True,
    require_wire_evidence: bool = True,
) -> ImplementArtifact:
    """Load, coerce aliases, pydantic-validate, optionally rewrite file."""
    if not path.is_file():
        raise ValueError(f"implement artifact missing: {path}")
    original = path.read_text(encoding="utf-8")
    try:
        payload = yaml.safe_load(original) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid implement YAML: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"implement YAML root must be a mapping: {path}")

    payload, repairs = _coerce_payload_aliases(payload)
    missing = missing_required_fields(
        payload,
        SCHEMA_IMPLEMENT,
        role=str(payload.get("role") or ""),
    )
    if "wire_complete" in missing:
        raise ValueError(
            f"APP implement artifact requires wire_complete evidence: {path}. "
            "Run `loop.py implement-seed` to create the APP scaffold, then fill "
            "non-empty call_sites/enforce_path/dual_path_rg/instruction_rg after wire."
        )
    if missing:
        raise ValueError(
            f"invalid implement artifact {path}: required fields missing: {', '.join(missing)}. "
            "Run `loop.py implement-seed` (machine backfills plan_id/task_id/title/date from "
            "cursor/decompose); do not invent identity by hand and do not use gate-repair."
        )
    try:
        model = ImplementArtifact.model_validate(payload)
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg')}"
            for err in exc.errors()
        )
        raise ValueError(f"invalid implement artifact {path}: {errors}") from exc

    if expected_step_id and model.step_id != expected_step_id:
        raise ValueError(
            f"implement step_id mismatch: expected {expected_step_id!r}, got {model.step_id!r} ({path})"
        )
    if expected_plan_id and model.plan_id != expected_plan_id:
        raise ValueError(
            f"implement plan_id mismatch: expected {expected_plan_id!r}, got {model.plan_id!r} ({path})"
        )
    _validate_app_wire_contract(
        model,
        path,
        require_evidence=require_wire_evidence,
    )

    if rewrite and repairs:
        rewritten = _rewrite_status_aliases(original)
        if rewritten != original:
            path.write_text(rewritten, encoding="utf-8")
    return model


def implement_artifact_problems(
    path: Path,
    *,
    expected_step_id: str | None = None,
    expected_plan_id: str | None = None,
    require_wire_evidence: bool = True,
) -> list[str]:
    try:
        validate_implement_artifact(
            path,
            expected_step_id=expected_step_id,
            expected_plan_id=expected_plan_id,
            rewrite=True,
            require_wire_evidence=require_wire_evidence,
        )
    except ValueError as exc:
        return [str(exc)]
    return []


def _force_status_literals(
    text: str,
    *,
    step_status: ImplementStepStatus,
    checkpoint_status: CheckpointStatus,
) -> str:
    """Machine-only writer: overwrite every status field to the given Literals."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_checkpoints = False
    checkpoints_indent: int | None = None
    for line in lines:
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        if stripped.startswith("#") or not stripped.strip():
            out.append(line)
            continue
        key = stripped.split(":", 1)[0].strip()
        if key == "checkpoints" and ":" in stripped:
            in_checkpoints = True
            checkpoints_indent = indent
            out.append(line)
            continue
        if in_checkpoints and checkpoints_indent is not None and indent <= checkpoints_indent and not stripped.startswith("-"):
            in_checkpoints = False
            checkpoints_indent = None
        if key == "status" and ":" in stripped:
            raw_value = stripped.split(":", 1)[1].strip()
            comment = ""
            if "#" in raw_value:
                comment = " #" + raw_value.split("#", 1)[1]
            target = checkpoint_status if in_checkpoints else step_status
            prefix = line[: len(line) - len(stripped)]
            ending = "\n" if line.endswith("\n") else ""
            out.append(f"{prefix}status: {target}{comment}{ending}")
            continue
        out.append(line)
    return "".join(out)


def _evidence_ready(model: ImplementArtifact) -> bool:
    return bool(model.done or model.files or model.tests or model.integration_check)


def _validate_app_wire_contract(
    model: ImplementArtifact,
    path: Path,
    *,
    require_evidence: bool = True,
) -> None:
    """Keep APP IMPLEMENT fail-closed at the mixed contract boundary."""

    if model.role.strip().lower() != "app":
        return
    wire = model.wire_complete
    if not isinstance(wire, dict):
        raise ValueError(
            f"APP implement artifact requires wire_complete evidence: {path}. "
            "Run `loop.py implement-seed` for the scaffold."
        )
    if wire.get("deny_old_proven") is not True:
        raise ValueError(
            f"APP wire_complete.deny_old_proven must be true: {path}. "
            "`implement-seed` / identity backfill sets this; do not leave it false."
        )
    if not require_evidence:
        return
    missing = [key for key in WIRE_EVIDENCE_KEYS if not wire.get(key)]
    if missing:
        raise ValueError(
            f"APP wire_complete missing evidence fields {missing}: {path}. "
            "Scaffold keys are machine-owned after implement-seed; fill non-empty "
            "call_sites/enforce_path/dual_path_rg/instruction_rg after the wire lands. "
            "FORBIDDEN: invent evidence via gate-repair; FORBIDDEN: empty lists at flush."
        )


def flush_implement_for_verify(
    path: Path,
    *,
    expected_step_id: str | None = None,
    expected_plan_id: str | None = None,
    role: str | None = None,
    title: str | None = None,
    decompose: dict[str, Any] | None = None,
) -> ImplementArtifact:
    """Atomic pre-verify status write (machine-owned).

    Sets step ``in_progress`` and every checkpoint ``done``.
    FORBIDDEN for agents to invent status literals — call this instead.
    Identity/list/wire scaffold gaps are backfilled from cursor/decompose first;
    wire evidence texts are never invented.
    """
    if expected_plan_id and expected_step_id and role:
        ensure_implement_artifact(
            path,
            role=role,
            epic_id=expected_plan_id,
            step_id=expected_step_id,
            title=title,
            decompose=decompose,
            overwrite=False,
        )
    model = validate_implement_artifact(
        path,
        expected_step_id=expected_step_id,
        expected_plan_id=expected_plan_id,
        rewrite=True,
        require_wire_evidence=True,
    )
    if not model.checkpoints:
        raise ValueError(f"implement artifact has no checkpoints to flush: {path}")
    if not _evidence_ready(model):
        raise ValueError(
            f"cannot flush implement statuses: evidence empty "
            f"(need non-empty done|files|tests|integration_check): {path}"
        )
    _validate_app_wire_contract(model, path, require_evidence=True)
    original = path.read_text(encoding="utf-8")
    rewritten = _force_status_literals(
        original, step_status="in_progress", checkpoint_status="done"
    )
    if rewritten != original:
        path.write_text(rewritten, encoding="utf-8")
    return validate_implement_artifact(
        path,
        expected_step_id=expected_step_id,
        expected_plan_id=expected_plan_id,
        rewrite=False,
        require_wire_evidence=True,
    )


def complete_implement_artifact(
    path: Path,
    *,
    expected_step_id: str | None = None,
    expected_plan_id: str | None = None,
    role: str | None = None,
    title: str | None = None,
    decompose: dict[str, Any] | None = None,
) -> ImplementArtifact:
    """Atomic finish status write: step ``completed`` + all checkpoints ``done``."""
    model = flush_implement_for_verify(
        path,
        expected_step_id=expected_step_id,
        expected_plan_id=expected_plan_id,
        role=role,
        title=title,
        decompose=decompose,
    )
    original = path.read_text(encoding="utf-8")
    rewritten = _force_status_literals(
        original, step_status="completed", checkpoint_status="done"
    )
    if rewritten != original:
        path.write_text(rewritten, encoding="utf-8")
    return validate_implement_artifact(
        path,
        expected_step_id=expected_step_id,
        expected_plan_id=expected_plan_id,
        rewrite=False,
    )


__all__ = [
    "CHECKPOINT_STATUS_ALIASES",
    "CheckpointStatus",
    "IDENTITY_KEYS",
    "ImplementArtifact",
    "ImplementCheckpoint",
    "ImplementStepStatus",
    "SCHEMA_IMPLEMENT",
    "STEP_STATUS_ALIASES",
    "WIRE_EVIDENCE_KEYS",
    "app_wire_scaffold",
    "backfill_implement_payload",
    "build_implement_identity",
    "build_implement_seed_payload",
    "coerce_checkpoint_status",
    "coerce_step_status",
    "complete_implement_artifact",
    "ensure_implement_artifact",
    "flush_implement_for_verify",
    "implement_artifact_problems",
    "validate_implement_artifact",
]
