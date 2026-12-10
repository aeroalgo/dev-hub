"""Machine contract for epic REFACTOR execute artifacts."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .implement_schema import (
    CHECKPOINT_STATUS_ALIASES,
    STEP_STATUS_ALIASES,
    CheckpointStatus,
    coerce_checkpoint_status,
    coerce_step_status,
)


SCHEMA_REFACTOR = "epic-refactor/v1"
RefactorStepStatus = Literal["in_progress", "completed"]


class RefactorCheckpoint(BaseModel):
    id: str
    criterion: str = ""
    status: CheckpointStatus
    verify: str | None = None

    model_config = ConfigDict(extra="allow")

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> CheckpointStatus:
        return coerce_checkpoint_status(value)


class RefactorArtifact(BaseModel):
    schema_id: str = Field(validation_alias="schema", serialization_alias="schema")
    role: str
    step_id: str
    plan_id: str
    task_id: str
    title: str
    status: RefactorStepStatus
    date: str
    behavior_freeze: str
    decompose_ref: str
    done: list[Any] = Field(default_factory=list)
    files: list[Any] = Field(default_factory=list)
    deletes: list[Any] = Field(default_factory=list)
    tests: list[Any] = Field(default_factory=list)
    checkpoints: list[RefactorCheckpoint] = Field(default_factory=list)

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    @field_validator("schema_id")
    @classmethod
    def _schema(cls, value: str) -> str:
        if value != SCHEMA_REFACTOR:
            raise ValueError(f"unsupported refactor schema: {value!r}")
        return value

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> RefactorStepStatus:
        return coerce_step_status(value)  # type: ignore[return-value]

    @field_validator("role")
    @classmethod
    def _role(cls, value: str) -> str:
        normalized = "integration" if value.lower() == "integ" else value.lower()
        if normalized not in {"back", "front", "app", "integration"}:
            raise ValueError(f"unsupported refactor role: {value!r}")
        return normalized

    @field_validator("role", "step_id", "plan_id", "task_id", "title", "behavior_freeze", "decompose_ref", mode="before")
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

    @field_validator("done", "files", "deletes", "tests", mode="before")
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


def _coerce_payload_aliases(payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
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


def _rewrite_status_aliases(text: str) -> str:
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
            raw = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("'\"")
            try:
                canonical = coerce_checkpoint_status(raw) if in_checkpoints else coerce_step_status(raw)
            except ValueError:
                out.append(line)
                continue
            prefix = line[: len(line) - len(stripped)]
            suffix = "\n" if line.endswith("\n") else ""
            out.append(f"{prefix}status: {canonical}{suffix}")
            continue
        out.append(line)
    return "".join(out)


def validate_refactor_artifact(
    path: Path,
    *,
    expected_step_id: str | None = None,
    expected_plan_id: str | None = None,
    rewrite: bool = False,
) -> RefactorArtifact:
    if not path.is_file():
        raise FileNotFoundError(f"refactor artifact not found: {path}")
    original = path.read_text(encoding="utf-8")
    try:
        raw_payload = yaml.safe_load(original)
    except yaml.YAMLError as exc:
        raise ValueError(f"malformed YAML in refactor artifact {path}: {exc}") from exc
    if not isinstance(raw_payload, dict):
        raise ValueError(f"refactor artifact must be a YAML mapping: {path}")
    payload, repairs = _coerce_payload_aliases(dict(raw_payload))
    try:
        model = RefactorArtifact.model_validate(payload)
    except ValidationError as exc:
        messages = [f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in exc.errors()]
        raise ValueError(f"refactor artifact validation failed ({path}): {'; '.join(messages)}") from exc
    if expected_step_id and model.step_id != expected_step_id:
        raise ValueError(f"refactor step_id mismatch: expected {expected_step_id!r}, got {model.step_id!r} ({path})")
    if expected_plan_id and model.plan_id != expected_plan_id:
        raise ValueError(f"refactor plan_id mismatch: expected {expected_plan_id!r}, got {model.plan_id!r} ({path})")
    if rewrite and repairs:
        rewritten = _rewrite_status_aliases(original)
        if rewritten != original:
            path.write_text(rewritten, encoding="utf-8")
    return model


def refactor_artifact_problems(path: Path, *, expected_step_id: str | None = None, expected_plan_id: str | None = None) -> list[str]:
    try:
        validate_refactor_artifact(path, expected_step_id=expected_step_id, expected_plan_id=expected_plan_id, rewrite=True)
    except (ValueError, FileNotFoundError) as exc:
        return [str(exc)]
    return []


def _force_status_literals(text: str, *, step_status: RefactorStepStatus, checkpoint_status: CheckpointStatus) -> str:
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
            prefix = line[: len(line) - len(stripped)]
            suffix = "\n" if line.endswith("\n") else ""
            target = checkpoint_status if in_checkpoints else step_status
            out.append(f"{prefix}status: {target}{suffix}")
            continue
        out.append(line)
    return "".join(out)


def _evidence_ready(model: RefactorArtifact) -> bool:
    return bool(model.done or model.files or model.deletes or model.tests)


def flush_refactor_for_verify(path: Path, *, expected_step_id: str | None = None, expected_plan_id: str | None = None) -> RefactorArtifact:
    model = validate_refactor_artifact(path, expected_step_id=expected_step_id, expected_plan_id=expected_plan_id, rewrite=True)
    if not model.checkpoints:
        raise ValueError(f"refactor artifact has no checkpoints to flush: {path}")
    if not _evidence_ready(model):
        raise ValueError(f"cannot flush refactor statuses: evidence empty (need non-empty done|files|deletes|tests): {path}")
    original = path.read_text(encoding="utf-8")
    rewritten = _force_status_literals(original, step_status="in_progress", checkpoint_status="done")
    if rewritten != original:
        path.write_text(rewritten, encoding="utf-8")
    return validate_refactor_artifact(path, expected_step_id=expected_step_id, expected_plan_id=expected_plan_id)


def complete_refactor_artifact(path: Path, *, expected_step_id: str | None = None, expected_plan_id: str | None = None) -> RefactorArtifact:
    model = flush_refactor_for_verify(path, expected_step_id=expected_step_id, expected_plan_id=expected_plan_id)
    original = path.read_text(encoding="utf-8")
    rewritten = _force_status_literals(original, step_status="completed", checkpoint_status="done")
    if rewritten != original:
        path.write_text(rewritten, encoding="utf-8")
    return validate_refactor_artifact(path, expected_step_id=expected_step_id, expected_plan_id=expected_plan_id)


def ensure_refactor_artifact(path: Path, *, role: str, epic_id: str, step_id: str, title: str, decompose: dict[str, Any] | None = None) -> dict[str, Any]:
    decompose = decompose or {}
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        return {"ok": True, "created": False, "path": str(path), "repairs": []}
    payload: dict[str, Any] = {
        "schema": SCHEMA_REFACTOR,
        "role": role,
        "step_id": step_id,
        "plan_id": epic_id,
        "task_id": epic_id,
        "title": title or f"{step_id} — REFACTOR",
        "status": "in_progress",
        "date": date.today().isoformat(),
        "behavior_freeze": str(decompose.get("behavior_freeze") or "Preserve the external contract, UX meaning and API shape."),
        "decompose_ref": f"memory-bank/{role}/refactor/plan/{epic_id}/yaml/steps/{step_id}.yaml",
        "done": [],
        "files": [str(item) for item in decompose.get("files") or []],
        "deletes": [str(item) for item in decompose.get("deletes") or []],
        "tests": [str(item) for item in decompose.get("verify") or []],
        "checkpoints": [
            {"id": str(item.get("id")), "criterion": str(item.get("criterion") or ""), "status": "pending"}
            for item in decompose.get("checkpoints") or []
            if isinstance(item, dict) and item.get("id")
        ],
    }
    path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    return {"ok": True, "created": True, "path": str(path), "repairs": ["created from decompose/cursor identity"]}


__all__ = [
    "SCHEMA_REFACTOR",
    "RefactorArtifact",
    "complete_refactor_artifact",
    "ensure_refactor_artifact",
    "flush_refactor_for_verify",
    "refactor_artifact_problems",
    "validate_refactor_artifact",
]
