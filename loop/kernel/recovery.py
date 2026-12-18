from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .model import Cursor

RUNTIME_BOOTSTRAP_MAX_CYCLES = 2
NO_PROGRESS_MAX_REPEATS = 2


class RecoveryEvent(StrEnum):
    INVALID_RESULT_FENCE = "invalid_result_fence"
    IDENTITY_CONTRACT_FAILURE = "identity_contract_failure"
    SPAWN_DENIED = "spawn_denied"
    ACCEPTED_PRODUCT_GATE_FAILURE = "accepted_product_gate_failure"
    ACCEPTED_PROTOCOL_GATE_FAILURE = "accepted_protocol_gate_failure"
    ACCEPTED_QA_FAILURE = "accepted_qa_failure"
    QA_RUNTIME_BLOCKED = "qa_runtime_blocked"
    QA_PASS_PRODUCT_EVIDENCE_REJECTED = "qa_pass_product_evidence_rejected"
    QA_PASS_HANDOFF_REJECTED = "qa_pass_handoff_rejected"
    QA_NEW_ARTIFACT_REQUIRED = "qa_new_artifact_required"
    REPAIR_OR_FIX_REJECTED = "repair_or_fix_rejected"
    REPAIR_COMPLETED = "repair_completed"
    REPAIR_HANDOFF_INVALID = "repair_handoff_invalid"
    REPAIR_INCOMPLETE = "repair_incomplete"
    STALE_CHILD = "stale_child"
    DUPLICATE_RESULT = "duplicate_result"
    NO_PROGRESS = "no_progress"
    BUGFIX_NEEDS_HUMAN = "bugfix_needs_human"


class RecoveryOwner(StrEnum):
    BOUNDARY = "boundary"
    KERNEL = "kernel"
    PARENT = "parent"


class RecoveryAction(StrEnum):
    REEMIT_SAME_AGENT = "reemit_same_agent"
    ROUTE_BUGFIX = "route_bugfix"
    RUNTIME_BOOTSTRAP = "runtime_bootstrap"
    WRITE_QA_FAILURE_AND_ROUTE_BUGFIX = "write_qa_failure_and_route_bugfix"
    REPAIR_BOUNDARY_THEN_REVERIFY = "repair_boundary_then_reverify"
    WRITE_NEW_QA_ARTIFACT_THEN_REVERIFY = "write_new_qa_artifact_then_reverify"
    DISCARD = "discard"
    NOOP = "noop"
    HALT_NEED_HUMAN = "halt_need_human"


@dataclass(frozen=True)
class RecoveryRule:
    event: RecoveryEvent
    owner: RecoveryOwner
    action: RecoveryAction
    retry_budget: int | None
    terminal_action: RecoveryAction


@dataclass(frozen=True)
class RecoveryRoute:
    """The single worker/action allowed by the live recovery state."""

    agent_id: str
    reason: str
    event_name: str
    action: RecoveryAction


def recovery_route_for(
    event: RecoveryEvent,
    *,
    expected_agent: str | None,
    reason: str,
    event_name: str,
) -> RecoveryRoute | None:
    """Render the only child route permitted by a registry-owned action."""

    action = recovery_rule(event).action
    if action is RecoveryAction.REEMIT_SAME_AGENT:
        agent_id = str(expected_agent or "").strip()
    elif action is RecoveryAction.REPAIR_BOUNDARY_THEN_REVERIFY:
        agent_id = "gate-repair"
    elif action is RecoveryAction.WRITE_NEW_QA_ARTIFACT_THEN_REVERIFY:
        agent_id = "verify-qa"
    elif action is RecoveryAction.RUNTIME_BOOTSTRAP:
        agent_id = "runtime-bootstrap"
    elif action in {RecoveryAction.ROUTE_BUGFIX, RecoveryAction.WRITE_QA_FAILURE_AND_ROUTE_BUGFIX}:
        return RecoveryRoute("", reason, event_name, action)
    else:
        return None
    return RecoveryRoute(agent_id, reason, event_name, action) if agent_id else None


def _matches_step(event: dict[str, Any], cursor: Cursor) -> bool:
    return all(
        str(event.get(field) or "") == str(getattr(cursor, field) or "")
        for field in ("phase", "step_id", "epic_id")
    )


def _matches_live(event: dict[str, Any], cursor: Cursor) -> bool:
    return _matches_step(event, cursor) and str(event.get("session_id") or "") == str(
        cursor.session_id
    )


def resolve_recovery_route(engine: Any, cursor: Cursor) -> RecoveryRoute | None:
    """Resolve the one recovery worker for a live cursor.

    This is deliberately shared by prompt construction and the managed-child
    guard.  A recovery event is a routing state, not extra advice appended to
    the normal phase instructions.  Keeping the resolver here prevents the
    prompt builder and lifecycle hook from choosing different workers.
    """

    # A successful QA gate has a separate, normal context-sync close path.  It
    # is intentionally not classified as gate recovery here.
    if cursor.phase == "QA" and engine.qa_context_sync_pending(cursor):
        return None

    live_repair = engine.store.latest_event("repair_recorded")
    gate_failure = engine.latest_gate_failure(cursor)
    repair_rejected = engine.store.latest_event("repair_result_rejected")
    if repair_rejected is not None and _matches_live(repair_rejected, cursor):
        latest = next(
            (event for event in reversed(engine.store.events())
             if event == repair_rejected or event == gate_failure or event == live_repair),
            None,
        )
        if latest == repair_rejected:
            return recovery_route_for(
                RecoveryEvent.REPAIR_OR_FIX_REJECTED,
                expected_agent="gate-repair",
                reason="repair_result_rejected: fix the fence and re-emit gate-repair",
                event_name="repair_result_rejected",
            )
    if (
        live_repair is not None
        and str(live_repair.get("event") or "") == "repair_recorded"
        and str(live_repair.get("agent_id") or "") == "gate-repair"
        and _matches_live(live_repair, cursor)
    ):
        if gate_failure is None or next(
            (event == live_repair for event in reversed(engine.store.events())
             if event == live_repair or event == gate_failure),
            False,
        ):
            repair_route = route_for_repair_recorded(engine, cursor, live_repair)
            if repair_route is not None:
                return repair_route

    if gate_failure is not None and _matches_live(gate_failure, cursor):
        from .verdict import is_protocol_blocker_row

        blockers = [
            str(row).strip() for row in gate_failure.get("blockers") or [] if str(row).strip()
        ]
        if blockers and not all(is_protocol_blocker_row(row) for row in blockers):
            if cursor.phase == "QA":
                if str(gate_failure.get("verdict") or "").upper() == "FAIL":
                    return recovery_route_for(
                        RecoveryEvent.ACCEPTED_QA_FAILURE,
                        expected_agent=None,
                        reason="merge the accepted QA blockers into the queue and finish QA",
                        event_name="verdict_recorded",
                    )
                return None
            return recovery_route_for(
                RecoveryEvent.ACCEPTED_PRODUCT_GATE_FAILURE,
                expected_agent=engine._required_gate_agent(cursor.phase),
                reason="fix accepted product blockers in parent, then reverify",
                event_name="verdict_recorded",
            )
        if blockers:
            return recovery_route_for(
                RecoveryEvent.ACCEPTED_PROTOCOL_GATE_FAILURE,
                expected_agent=engine._required_gate_agent(cursor.phase),
                reason="fix the gate protocol or fence, then reverify",
                event_name="verdict_recorded",
            )

    if cursor.phase == "QA":
        qa_repair = engine.latest_qa_gate_repair(cursor)
        if (
            qa_repair is not None
            and str(qa_repair.get("event") or "") == "qa_product_failure_required"
            and _matches_live(qa_repair, cursor)
        ):
            return recovery_route_for(
                RecoveryEvent.QA_PASS_PRODUCT_EVIDENCE_REJECTED,
                expected_agent=None,
                reason="write the QA failure, merge the queue, and finish QA",
                event_name="qa_product_failure_required",
            )
        if (
            qa_repair is not None
            and str(qa_repair.get("event") or "") == "qa_gate_repair_required"
            and _matches_live(qa_repair, cursor)
        ):
            reason = str(qa_repair.get("reason") or "qa_gate_repair_required")
            repair = engine.store.latest_event("repair_recorded")
            if (
                repair is not None
                and str(repair.get("agent_id") or "") == "gate-repair"
                and str(repair.get("status") or "") == "done"
                and _matches_live(repair, cursor)
            ):
                return recovery_route_for(
                    RecoveryEvent.REPAIR_COMPLETED,
                    expected_agent="verify-qa",
                    reason=f"qa_gate_repair_required ({reason}) was repaired; re-run verify-qa",
                    event_name="repair_recorded",
                )
            if reason == "qa_new_artifact_required":
                return recovery_route_for(
                    RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED,
                    expected_agent="verify-qa",
                    reason="qa_new_artifact_required: write a NEW qa-*.yaml before re-verifying",
                    event_name="qa_gate_repair_required",
                )
            return recovery_route_for(
                RecoveryEvent.QA_PASS_HANDOFF_REJECTED,
                expected_agent="gate-repair",
                reason=f"qa_gate_repair_required ({reason}) must be repaired before verify-qa",
                event_name="qa_gate_repair_required",
            )

    event = engine.store.latest_event_any(
        {
            "managed_child_spawn_rejected",
            "repair_result_rejected",
            "qa_gate_repair_required",
            "verdict_transition_rejected",
            "repair_recorded",
        }
    )
    if event is None:
        return None

    event_name = str(event.get("event") or "")
    if not _matches_live(event, cursor):
        return None

    if event_name == "managed_child_spawn_rejected":
        expected = str(event.get("expected_agent_id") or "").strip()
        if expected:
            return recovery_route_for(
                RecoveryEvent.SPAWN_DENIED,
                expected_agent=expected,
                reason="the previously requested managed child was denied by the kernel",
                event_name=event_name,
            )
    if event_name == "repair_result_rejected":
        return recovery_route_for(
            RecoveryEvent.REPAIR_OR_FIX_REJECTED,
            expected_agent="gate-repair",
            reason="repair_result_rejected must be repaired before the verifier is rerun",
            event_name=event_name,
        )
    if (
        event_name == "verdict_transition_rejected"
        and str(event.get("source") or "") == "pre-kernel"
    ):
        expected = engine._required_gate_agent(cursor.phase)
        if expected:
            return recovery_route_for(
                RecoveryEvent.INVALID_RESULT_FENCE,
                expected_agent=expected,
                reason="pre-kernel gate validation failed before kernel transition",
                event_name=event_name,
            )
    if event_name == "qa_gate_repair_required":
        reason = str(event.get("reason") or "qa_gate_repair_required")
        if reason == "qa_new_artifact_required":
            return recovery_route_for(
                RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED,
                expected_agent="verify-qa",
                reason="qa_new_artifact_required: write a NEW qa-*.yaml then respawn verify-qa",
                event_name=event_name,
            )
        return recovery_route_for(
            RecoveryEvent.QA_PASS_HANDOFF_REJECTED,
            expected_agent="gate-repair",
            reason=f"qa_gate_repair_required ({reason}) must be repaired before the verifier is rerun",
            event_name=event_name,
        )
    if event_name == "repair_recorded" and str(event.get("agent_id") or "") == "gate-repair":
        return route_for_repair_recorded(engine, cursor, event)
    return None


def _repair_remaining(event: dict[str, Any]) -> list[str]:
    return [str(item).strip() for item in (event.get("remaining_blockers") or []) if str(item).strip()]


def _phase_gate_agent(engine: Any, phase: str) -> str:
    return str(engine._required_gate_agent(phase) or "").strip()


def route_for_repair_recorded(
    engine: Any, cursor: Cursor, event: dict[str, Any]
) -> RecoveryRoute | None:
    """Map an accepted repair_recorded onto the only allowed next worker.

    ``done`` / clean ``partial`` unlocks the phase verifier. A ``fail`` with
    ``prompt_incomplete:*`` means the parent handoff was malformed: re-run the
    verifier for a fresh blocker set (never treat it as a successful repair).
    Other remaining product blockers require another ``gate-repair`` cycle.
    """

    status = str(event.get("status") or "").lower()
    remaining = _repair_remaining(event)
    prompt_incomplete = any(
        row.lower().startswith("prompt_incomplete") for row in remaining
    )
    if prompt_incomplete or status == "fail":
        if prompt_incomplete:
            expected = _phase_gate_agent(engine, cursor.phase)
            if expected:
                return recovery_route_for(
                    RecoveryEvent.REPAIR_HANDOFF_INVALID,
                    expected_agent=expected,
                    reason="gate-repair rejected malformed parent handoff; "
                    "re-run the verifier for a fresh blocker set before another repair",
                    event_name="repair_recorded",
                )
        return recovery_route_for(
            RecoveryEvent.REPAIR_INCOMPLETE,
            expected_agent="gate-repair",
            reason="gate-repair remaining blockers require another repair cycle",
            event_name="repair_recorded",
        )
    if status in {"done", "partial"}:
        if remaining:
            return recovery_route_for(
                RecoveryEvent.REPAIR_INCOMPLETE,
                expected_agent="gate-repair",
                reason="gate-repair remaining blockers require another repair cycle",
                event_name="repair_recorded",
            )
        expected = _phase_gate_agent(engine, cursor.phase)
        if expected:
            return recovery_route_for(
                RecoveryEvent.REPAIR_COMPLETED,
                expected_agent=expected,
                reason="gate-repair result requires verifier re-run",
                event_name="repair_recorded",
            )
    return None


RECOVERY_REGISTRY: dict[RecoveryEvent, RecoveryRule] = {
    RecoveryEvent.SPAWN_DENIED: RecoveryRule(
        RecoveryEvent.SPAWN_DENIED,
        RecoveryOwner.BOUNDARY,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.ACCEPTED_PRODUCT_GATE_FAILURE: RecoveryRule(
        RecoveryEvent.ACCEPTED_PRODUCT_GATE_FAILURE,
        RecoveryOwner.PARENT,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.ACCEPTED_PROTOCOL_GATE_FAILURE: RecoveryRule(
        RecoveryEvent.ACCEPTED_PROTOCOL_GATE_FAILURE,
        RecoveryOwner.PARENT,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.INVALID_RESULT_FENCE: RecoveryRule(
        RecoveryEvent.INVALID_RESULT_FENCE,
        RecoveryOwner.BOUNDARY,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.IDENTITY_CONTRACT_FAILURE: RecoveryRule(
        RecoveryEvent.IDENTITY_CONTRACT_FAILURE,
        RecoveryOwner.BOUNDARY,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.ACCEPTED_QA_FAILURE: RecoveryRule(
        RecoveryEvent.ACCEPTED_QA_FAILURE,
        RecoveryOwner.KERNEL,
        RecoveryAction.ROUTE_BUGFIX,
        0,
        RecoveryAction.ROUTE_BUGFIX,
    ),
    RecoveryEvent.QA_RUNTIME_BLOCKED: RecoveryRule(
        RecoveryEvent.QA_RUNTIME_BLOCKED,
        RecoveryOwner.KERNEL,
        RecoveryAction.RUNTIME_BOOTSTRAP,
        RUNTIME_BOOTSTRAP_MAX_CYCLES,
        RecoveryAction.ROUTE_BUGFIX,
    ),
    RecoveryEvent.QA_PASS_PRODUCT_EVIDENCE_REJECTED: RecoveryRule(
        RecoveryEvent.QA_PASS_PRODUCT_EVIDENCE_REJECTED,
        RecoveryOwner.PARENT,
        RecoveryAction.WRITE_QA_FAILURE_AND_ROUTE_BUGFIX,
        1,
        RecoveryAction.ROUTE_BUGFIX,
    ),
    RecoveryEvent.QA_PASS_HANDOFF_REJECTED: RecoveryRule(
        RecoveryEvent.QA_PASS_HANDOFF_REJECTED,
        RecoveryOwner.KERNEL,
        RecoveryAction.REPAIR_BOUNDARY_THEN_REVERIFY,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED: RecoveryRule(
        RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED,
        RecoveryOwner.PARENT,
        RecoveryAction.WRITE_NEW_QA_ARTIFACT_THEN_REVERIFY,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.REPAIR_OR_FIX_REJECTED: RecoveryRule(
        RecoveryEvent.REPAIR_OR_FIX_REJECTED,
        RecoveryOwner.BOUNDARY,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.REPAIR_COMPLETED: RecoveryRule(
        RecoveryEvent.REPAIR_COMPLETED,
        RecoveryOwner.KERNEL,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.REPAIR_HANDOFF_INVALID: RecoveryRule(
        RecoveryEvent.REPAIR_HANDOFF_INVALID,
        RecoveryOwner.PARENT,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.REPAIR_INCOMPLETE: RecoveryRule(
        RecoveryEvent.REPAIR_INCOMPLETE,
        RecoveryOwner.PARENT,
        RecoveryAction.REEMIT_SAME_AGENT,
        None,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.STALE_CHILD: RecoveryRule(
        RecoveryEvent.STALE_CHILD,
        RecoveryOwner.KERNEL,
        RecoveryAction.DISCARD,
        0,
        RecoveryAction.DISCARD,
    ),
    RecoveryEvent.DUPLICATE_RESULT: RecoveryRule(
        RecoveryEvent.DUPLICATE_RESULT,
        RecoveryOwner.KERNEL,
        RecoveryAction.NOOP,
        0,
        RecoveryAction.NOOP,
    ),
    RecoveryEvent.NO_PROGRESS: RecoveryRule(
        RecoveryEvent.NO_PROGRESS,
        RecoveryOwner.KERNEL,
        RecoveryAction.HALT_NEED_HUMAN,
        NO_PROGRESS_MAX_REPEATS,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
    RecoveryEvent.BUGFIX_NEEDS_HUMAN: RecoveryRule(
        RecoveryEvent.BUGFIX_NEEDS_HUMAN,
        RecoveryOwner.KERNEL,
        RecoveryAction.HALT_NEED_HUMAN,
        0,
        RecoveryAction.HALT_NEED_HUMAN,
    ),
}


_QA_HANDOFF_REASONS = frozenset(
    {
        "qa_artifact_missing",
        "qa_artifact_invalid",
        "qa_suite_scope_app_lanes_required",
        "runtime_evidence_command_mismatch",
        "runtime_evidence_schema_missing",
        "runtime_evidence_command_missing",
        "runtime_evidence_status_missing",
        "runtime_evidence_type_missing",
        "runtime_evidence_type_invalid",
        "runtime_evidence_timestamp_missing",
        "runtime_evidence_anchor_invalid",
        "runtime_evidence_anchor_mismatch",
        "runtime_evidence_stale",
    }
)


def recovery_rule(event: RecoveryEvent | str) -> RecoveryRule:
    return RECOVERY_REGISTRY[RecoveryEvent(event)]


def qa_pass_recovery_event(reason: str) -> RecoveryEvent:
    cleaned = str(reason or "").strip()
    if cleaned == RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED:
        return RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED
    if cleaned in _QA_HANDOFF_REASONS:
        return RecoveryEvent.QA_PASS_HANDOFF_REJECTED
    return RecoveryEvent.QA_PASS_PRODUCT_EVIDENCE_REJECTED


__all__ = [
    "NO_PROGRESS_MAX_REPEATS",
    "RECOVERY_REGISTRY",
    "RUNTIME_BOOTSTRAP_MAX_CYCLES",
    "RecoveryAction",
    "RecoveryEvent",
    "RecoveryOwner",
    "RecoveryRoute",
    "RecoveryRule",
    "qa_pass_recovery_event",
    "recovery_route_for",
    "recovery_rule",
    "resolve_recovery_route",
]
