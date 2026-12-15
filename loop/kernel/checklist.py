"""Checklist references derived from phase-owned artifacts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .implement_schema import validate_implement_artifact
from .index import (
    bugfix_queue_path,
    bugfix_report_paths,
    execute_path,
    load_queue,
    load_step_decompose,
    phase_artifacts,
    phase_payload,
    shard_path,
    validate_decompose_tree,
)
from .security_schema import validate_security_artifact


class ChecklistError(ValueError):
    """The phase-owned checklist or required evidence is invalid."""


@dataclass(frozen=True)
class ChecklistReference:
    checklist_id: str
    source_path: str
    digest: str
    evidence_class: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


_QA_FROZEN_FIELDS = ("ac_plus", "ac_minus", "section_011", "prior_blockers")


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _relative(project: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError as exc:
        raise ChecklistError(f"checklist source outside project: {path}") from exc


def _file_reference(project: Path, path: Path, *, checklist_id: str, evidence_class: str) -> ChecklistReference:
    if not path.is_file():
        raise ChecklistError(f"checklist source missing: {path}")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ChecklistError(f"checklist source unreadable: {path}: {exc}") from exc
    return ChecklistReference(
        checklist_id=checklist_id,
        source_path=_relative(project, path),
        digest=_digest(raw),
        evidence_class=evidence_class,
    )


def _non_empty_list(payload: dict[str, Any], field: str, *, source: Path) -> None:
    if not isinstance(payload.get(field), list) or not payload[field]:
        raise ChecklistError(f"checklist {field} missing or empty: {source}")


def _step_checklist(project: Path, *, role: str, epic_id: str, step_id: str, kind: str, evidence_class: str) -> tuple[ChecklistReference, Any, Any]:
    queue = load_queue(project, role, epic_id, kind=kind)
    step = next((item for item in queue.steps if item.step_id == step_id), None)
    if step is None:
        raise ChecklistError(f"checklist step missing from index: {step_id}")
    source = shard_path(project, queue, step)
    payload = phase_payload(source) if source is not None else None
    if not isinstance(payload, dict):
        raise ChecklistError(f"checklist source is not parseable YAML mapping: {source}")
    _non_empty_list(payload, "verify", source=source)
    _non_empty_list(payload, "checkpoints", source=source)
    return (
        _file_reference(
            project,
            source,
            checklist_id=f"{kind}:{role}:{epic_id}:{step_id}",
            evidence_class=evidence_class,
        ),
        queue,
        step,
    )


def _qa_frozen_digest(payload: dict[str, Any], path: Path) -> str:
    frozen: dict[str, list[Any]] = {}
    for field in _QA_FROZEN_FIELDS:
        value = payload.get(field)
        if not isinstance(value, list):
            raise ChecklistError(f"qa frozen checklist field missing or invalid: {field} ({path})")
        frozen[field] = value
    return _digest(json.dumps(frozen, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _qa_reference(project: Path, *, role: str, epic_id: str) -> ChecklistReference:
    artifacts = phase_artifacts(project, role, epic_id, "qa")
    if not artifacts:
        raise ChecklistError("qa frozen checklist source missing")
    path = artifacts[-1]
    payload = phase_payload(path)
    if not isinstance(payload, dict):
        raise ChecklistError(f"qa frozen checklist source is not parseable: {path}")
    digest = _qa_frozen_digest(payload, path)
    declared = str(payload.get("checklist_sha256") or "").strip()
    if not declared:
        raise ChecklistError(f"qa checklist_sha256 missing: {path}")
    if declared != digest:
        raise ChecklistError(f"qa checklist_sha256 mismatch: expected {digest}, got {declared} ({path})")
    return ChecklistReference(
        checklist_id=f"qa:{role}:{epic_id}:{path.name}",
        source_path=_relative(project, path),
        digest=digest,
        evidence_class="qa_evidence_packs",
    )


def _qa_evidence_shape(project: Path, *, role: str, epic_id: str) -> ChecklistReference:
    reference = _qa_reference(project, role=role, epic_id=epic_id)
    payload = phase_payload(project / reference.source_path)
    assert isinstance(payload, dict)
    for field in ("test_plan", "review", "test_audit", "browser", "retro"):
        if not isinstance(payload.get(field), dict):
            raise ChecklistError(f"qa evidence pack missing or invalid: {field}")
    if not isinstance(payload.get("coverage_map"), list):
        raise ChecklistError("qa evidence pack missing or invalid: coverage_map")
    if role == "app" and not isinstance(payload.get("lanes"), list):
        raise ChecklistError("qa evidence pack missing or invalid: lanes")
    return reference


def _bugfix_reference(project: Path, *, role: str, epic_id: str) -> ChecklistReference:
    queue_path = bugfix_queue_path(project, role, epic_id)
    if not isinstance(phase_payload(queue_path), dict):
        raise ChecklistError(f"bugfix queue is not parseable: {queue_path}")
    reports = bugfix_report_paths(project, role, epic_id)
    if not reports:
        raise ChecklistError("bugfix report missing")
    try:
        if not reports[-1].read_text(encoding="utf-8").strip():
            raise ChecklistError(f"bugfix report empty: {reports[-1]}")
    except OSError as exc:
        raise ChecklistError(f"bugfix report unreadable: {reports[-1]}: {exc}") from exc
    return _file_reference(project, queue_path, checklist_id=f"bugfix:{role}:{epic_id}", evidence_class="bugfix_queue_and_report")


def checklist_reference(
    project: Path,
    *,
    role: str,
    epic_id: str,
    step_id: str,
    agent_id: str,
    kind: str = "feature",
    validate_evidence: bool = True,
) -> ChecklistReference:
    """Resolve and validate the existing artifact-owned checklist for a PASS."""
    if agent_id == "verify-decompose":
        validate_decompose_tree(project, role, epic_id, require_fresh_pending=True)
        source = project / "memory-bank" / role / "plan" / epic_id / "yaml" / "decompose-index.yaml"
        return _file_reference(project, source, checklist_id=f"decompose:{role}:{epic_id}", evidence_class="decompose_tree")
    if agent_id == "verify-implement":
        reference, queue, step = _step_checklist(project, role=role, epic_id=epic_id, step_id=step_id, kind=kind, evidence_class="implement_evidence")
        if validate_evidence:
            decompose = load_step_decompose(project, queue, step)
            validate_implement_artifact(
                execute_path(project, queue.role, queue.epic_id, step, kind=kind),
                expected_step_id=step_id,
                expected_plan_id=epic_id,
                rewrite=False,
                require_wire_evidence=bool(decompose.get("wire_complete_required") is True),
            )
        return reference
    if agent_id == "verify-security":
        reference, queue, step = _step_checklist(project, role=role, epic_id=epic_id, step_id=step_id, kind="security", evidence_class="security_execute_evidence")
        artifact = validate_security_artifact(
            execute_path(project, queue.role, queue.epic_id, step, kind="security"),
            expected_step_id=step_id,
            expected_plan_id=epic_id,
            rewrite=False,
        )
        if not artifact.checkpoints:
            raise ChecklistError("security evidence checkpoints missing")
        if not (artifact.scope_paths or artifact.threats or artifact.evidence_commands or artifact.findings):
            raise ChecklistError("security evidence empty")
        return reference
    if agent_id == "verify-bugfix":
        return _bugfix_reference(project, role=role, epic_id=epic_id)
    if agent_id == "verify-qa":
        return _qa_evidence_shape(project, role=role, epic_id=epic_id)
    raise ChecklistError(f"no checklist contract for agent: {agent_id}")


def checklist_prompt_block(project: Path, *, role: str, epic_id: str, step_id: str, agent_id: str, kind: str = "feature") -> str:
    """Render a reference-only prompt block; never copy acceptance text."""
    try:
        reference = checklist_reference(project, role=role, epic_id=epic_id, step_id=step_id, agent_id=agent_id, kind=kind)
    except (ChecklistError, FileNotFoundError, OSError, ValueError) as exc:
        return f"CHECKLIST_REF invalid: {exc}"
    return (
        "CHECKLIST_REF "
        f"id={reference.checklist_id} source={reference.source_path} "
        f"digest={reference.digest} evidence_class={reference.evidence_class}"
    )


__all__ = ["ChecklistError", "ChecklistReference", "checklist_prompt_block", "checklist_reference"]
