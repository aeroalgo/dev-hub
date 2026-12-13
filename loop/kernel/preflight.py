"""Deterministic validation immediately before a gate reaches the kernel."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .checklist import ChecklistError, checklist_reference
from .implement_schema import validate_implement_artifact
from .index import (
    implement_path,
    load_queue,
    load_step_decompose,
    qa_pass_state,
    validate_decompose_tree,
)
from .recovery import RecoveryAction, qa_pass_recovery_event, recovery_rule
from .verdict import GateVerdict, ValidationResult

if TYPE_CHECKING:
    from .model import Cursor


SCHEMA_PREKERNEL_VALIDATION = "loop-pre-kernel-validation/v1"


def classify_qa_gate_reason(reason: str) -> tuple[str, str]:
    """Classify a QA PASS rejection into repair or product recovery."""

    cleaned = str(reason or "").strip() or "qa_pass_gate_invalid"
    rule = recovery_rule(qa_pass_recovery_event(cleaned))
    if rule.action in {
        RecoveryAction.REPAIR_BOUNDARY_THEN_REVERIFY,
        RecoveryAction.WRITE_NEW_QA_ARTIFACT_THEN_REVERIFY,
    }:
        return "gate_repair", cleaned
    return "product_failure", cleaned


@dataclass(frozen=True)
class PreKernelValidation:
    valid: bool
    agent_id: str
    verdict: str
    diagnostic_codes: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    reason: str = ""
    recovery_agent: str | None = None
    recovery_class: str | None = None

    def correction(self, *, cursor: Cursor) -> dict[str, Any]:
        """Return the machine-readable correction for the parent agent."""

        action = "accept"
        if not self.valid:
            action = (
                "write_qa_failure_and_route_bugfix"
                if self.recovery_class == "product_failure"
                else "repair_and_reemit"
            )
        return {
            "schema": SCHEMA_PREKERNEL_VALIDATION,
            "stage": "pre-kernel",
            "valid": self.valid,
            "kernel_called": False,
            "agent_id": self.agent_id,
            "verdict": self.verdict,
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "session_id": cursor.session_id,
            "diagnostic_codes": list(self.diagnostic_codes),
            "errors": list(self.errors),
            "reason": self.reason,
            "action": action,
            "required_agent": self.recovery_agent,
            "recovery_class": self.recovery_class,
        }


def protocol_correction(
    *,
    cursor: Cursor,
    agent_id: str,
    schema: str,
    validation: ValidationResult,
    allowed_keys: tuple[str, ...],
    required_keys: tuple[str, ...],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the one correction shape for a malformed managed-child fence.

    This is deliberately separate from ``GateVerdict`` parsing: when parsing
    fails there is no record to pass to the kernel and no retry/restart budget
    should be consumed.  The live cursor is the source of truth for identity;
    the child only receives diagnostics and the exact wire contract to emit.
    """

    received_keys = sorted(payload) if isinstance(payload, dict) else []
    forbidden_keys = sorted(
        key for key in received_keys if key not in set(allowed_keys)
    )
    return {
        "schema": SCHEMA_PREKERNEL_VALIDATION,
        "stage": "pre-kernel",
        "valid": False,
        "kernel_called": False,
        "wire_schema": schema,
        "agent_id": agent_id,
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "diagnostic_codes": list(validation.diagnostic_codes),
        "errors": list(validation.errors),
        "action": "repair_and_reemit",
        "required_agent": agent_id,
        "allowed_keys": list(allowed_keys),
        "required_keys": list(required_keys),
        "received_keys": received_keys,
        "forbidden_keys": forbidden_keys,
    }


def _valid(record: GateVerdict) -> PreKernelValidation:
    return PreKernelValidation(
        valid=True, agent_id=record.agent_id, verdict=record.verdict
    )


def _invalid(
    record: GateVerdict,
    *,
    code: str,
    error: str,
    reason: str,
    recovery_agent: str | None,
    recovery_class: str | None,
) -> PreKernelValidation:
    return PreKernelValidation(
        valid=False,
        agent_id=record.agent_id,
        verdict=record.verdict,
        diagnostic_codes=(code,),
        errors=(error,),
        reason=reason,
        recovery_agent=recovery_agent,
        recovery_class=recovery_class,
    )


def _machine_owned_status_invalid(
    engine: Any,
    cursor: Cursor,
    record: GateVerdict,
) -> PreKernelValidation | None:
    if record.agent_id != "verify-implement" or cursor.phase not in {
        "IMPLEMENT",
        "TASK",
        "REFACTOR",
    }:
        return None
    try:
        queue = load_queue(engine.paths.project, cursor.role, cursor.epic_id)
        step = next(item for item in queue.steps if item.step_id == cursor.step_id)
        artifact = validate_implement_artifact(
            implement_path(engine.paths.project, queue.role, queue.epic_id, step),
            expected_step_id=cursor.step_id,
            expected_plan_id=queue.epic_id,
            rewrite=False,
            require_wire_evidence=bool(
                load_step_decompose(engine.paths.project, queue, step).get("wire_complete_required") is True
            ),
        )
    except (FileNotFoundError, StopIteration, ValueError, OSError) as exc:
        return _invalid(
            record,
            code="implement_artifact_invalid",
            error=f"cannot validate machine-owned implement status: {exc}",
            reason="implement_artifact_invalid",
            recovery_agent="verify-implement",
            recovery_class="protocol",
        )
    if artifact.status != "in_progress":
        return _invalid(
            record,
            code="step_status_machine_owned",
            error=(
                "verify-implement PASS requires kernel-flushed status=in_progress; "
                f"received {artifact.status!r}"
            ),
            reason="step_status_machine_owned",
            recovery_agent="verify-implement",
            recovery_class="protocol",
        )
    flushed = engine.store.event_match_count(
        "machine_status_flushed",
        {
            "session_id": cursor.session_id,
            "epic_id": cursor.epic_id,
            "step_id": cursor.step_id,
            "agent_id": record.agent_id,
        },
    )
    if flushed and any(checkpoint.status != "done" for checkpoint in artifact.checkpoints):
        return _invalid(
            record,
            code="checkpoint_status_machine_owned",
            error="verify-implement PASS requires every kernel-flushed checkpoint status=done",
            reason="checkpoint_status_machine_owned",
            recovery_agent="verify-implement",
            recovery_class="protocol",
        )
    return None


def preflight_gate_verdict(
    engine: Any,
    cursor: Cursor,
    record: GateVerdict,
    *,
    expected_agent_id: str,
) -> PreKernelValidation:
    """Validate the gate contract and phase artifact before kernel mutation."""

    if record.agent_id != expected_agent_id:
        return _invalid(
            record,
            code="verdict_wrong_agent_id",
            error=(
                f"verdict agent mismatch: expected={expected_agent_id}, "
                f"received={record.agent_id}"
            ),
            reason="verdict_wrong_agent_id",
            recovery_agent=expected_agent_id,
            recovery_class="protocol",
        )
    if record.session_id != cursor.session_id:
        return _invalid(
            record,
            code="verdict_wrong_session_id",
            error="verdict session mismatch",
            reason="verdict_wrong_session_id",
            recovery_agent=expected_agent_id,
            recovery_class="protocol",
        )
    if record.epic_id != cursor.epic_id:
        return _invalid(
            record,
            code="verdict_wrong_epic_id",
            error=f"verdict epic mismatch: cursor={cursor.epic_id}, received={record.epic_id}",
            reason="verdict_wrong_epic_id",
            recovery_agent=expected_agent_id,
            recovery_class="protocol",
        )
    if record.step_id != cursor.step_id:
        return _invalid(
            record,
            code="verdict_wrong_step_id",
            error=f"verdict step mismatch: cursor={cursor.step_id}, received={record.step_id}",
            reason="verdict_wrong_step_id",
            recovery_agent=expected_agent_id,
            recovery_class="protocol",
        )
    if record.verdict != "PASS":
        return _valid(record)

    machine_status_invalid = _machine_owned_status_invalid(engine, cursor, record)
    if machine_status_invalid is not None:
        return machine_status_invalid

    if record.agent_id not in {"verify-decompose", "verify-qa"}:
        try:
            checklist_reference(
                engine.paths.project,
                role=cursor.role,
                epic_id=cursor.epic_id,
                step_id=cursor.step_id,
                agent_id=record.agent_id,
                kind=getattr(cursor, "kind", "feature") or "feature",
            )
        except (ChecklistError, FileNotFoundError, OSError, ValueError) as exc:
            return _invalid(
                record,
                code="checklist_contract_invalid",
                error=f"cannot accept {record.agent_id} PASS: {exc}",
                reason="checklist_contract_invalid",
                recovery_agent=record.agent_id,
                recovery_class="protocol",
            )

    if record.agent_id == "verify-decompose" and cursor.phase == "DECOMPOSE":
        try:
            validate_decompose_tree(
                engine.paths.project,
                cursor.role,
                cursor.epic_id,
                require_fresh_pending=True,
            )
        except (ValueError, FileNotFoundError, OSError) as exc:
            error = (
                f"cannot accept verify-decompose PASS: invalid decompose tree — {exc}"
            )
            return _invalid(
                record,
                code="decompose_tree_invalid",
                error=error,
                reason="decompose_tree_invalid",
                recovery_agent="verify-decompose",
                recovery_class="protocol",
            )

    if record.agent_id == "verify-qa" and cursor.phase == "QA":
        qa_ready, qa_reason = qa_pass_state(
            engine.paths.project,
            cursor.role,
            cursor.epic_id,
        )
        if not qa_ready:
            recovery_class, reason = classify_qa_gate_reason(qa_reason)
            code = (
                "qa_gate_repair_required"
                if recovery_class == "gate_repair"
                else "qa_product_failure_required"
            )
            recovery_agent = "gate-repair" if recovery_class == "gate_repair" else None
            return _invalid(
                record,
                code=code,
                error=f"qa_pass_gate_invalid:{qa_reason}",
                reason=reason,
                recovery_agent=recovery_agent,
                recovery_class=recovery_class,
            )
        if engine.qa_prior_artifact_is_stale_baseline(cursor):
            return _invalid(
                record,
                code="qa_gate_repair_required",
                error="qa_pass_gate_invalid:qa_new_artifact_required",
                reason="qa_new_artifact_required",
                recovery_agent="verify-qa",
                recovery_class="gate_repair",
            )
        try:
            checklist_reference(
                engine.paths.project,
                role=cursor.role,
                epic_id=cursor.epic_id,
                step_id=cursor.step_id,
                agent_id=record.agent_id,
                kind=getattr(cursor, "kind", "feature") or "feature",
            )
        except (ChecklistError, FileNotFoundError, OSError, ValueError) as exc:
            return _invalid(
                record,
                code="checklist_contract_invalid",
                error=f"cannot accept {record.agent_id} PASS: {exc}",
                reason="checklist_contract_invalid",
                recovery_agent="gate-repair",
                recovery_class="gate_repair",
            )

    return _valid(record)


__all__ = [
    "SCHEMA_PREKERNEL_VALIDATION",
    "PreKernelValidation",
    "classify_qa_gate_reason",
    "preflight_gate_verdict",
    "protocol_correction",
]
