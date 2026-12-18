from loop.kernel.recovery import (
    RECOVERY_REGISTRY,
    RUNTIME_BOOTSTRAP_MAX_CYCLES,
    RecoveryAction,
    RecoveryEvent,
    RecoveryOwner,
    qa_pass_recovery_event,
    recovery_route_for,
    recovery_rule,
)
from loop.kernel.model import Cursor
from loop.kernel.recovery import resolve_recovery_route


class _RecoveryStore:
    def __init__(self, repair: dict[str, object]) -> None:
        self.repair = repair

    def latest_event(self, event: str) -> dict[str, object] | None:
        return self.repair if event == "repair_recorded" else None


class _RecoveryEngine:
    @staticmethod
    def _required_gate_agent(phase: str) -> str:
        assert phase == "QA"
        return "verify-qa"

    def __init__(self, cursor: Cursor) -> None:
        self.cursor = cursor
        self.store = _RecoveryStore(
            {
                "event": "repair_recorded",
                "agent_id": "gate-repair",
                "status": "done",
                "phase": cursor.phase,
                "step_id": cursor.step_id,
                "epic_id": cursor.epic_id,
                "session_id": cursor.session_id,
            }
        )

    def qa_context_sync_pending(self, cursor: Cursor) -> bool:
        return False

    def latest_gate_failure(self, cursor: Cursor) -> None:
        return None

    def latest_qa_gate_repair(self, cursor: Cursor) -> dict[str, object]:
        return {
            "event": "qa_gate_repair_required",
            "reason": "runtime_evidence_command_mismatch",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
        }


def test_each_recovery_event_has_one_owned_action_and_terminal_policy() -> None:
    assert set(RECOVERY_REGISTRY) == set(RecoveryEvent)
    for event in RecoveryEvent:
        rule = recovery_rule(event)
        assert rule.event is event
        assert isinstance(rule.owner, RecoveryOwner)
        assert isinstance(rule.action, RecoveryAction)
        assert isinstance(rule.terminal_action, RecoveryAction)
        assert rule.retry_budget is None or rule.retry_budget >= 0


def test_schema_and_stale_recovery_rules_are_bounded_or_terminal() -> None:
    assert (
        recovery_rule(RecoveryEvent.INVALID_RESULT_FENCE).retry_budget
        is None
    )
    assert (
        recovery_rule(RecoveryEvent.IDENTITY_CONTRACT_FAILURE).action
        is RecoveryAction.REEMIT_SAME_AGENT
    )
    assert (
        recovery_rule(RecoveryEvent.REPAIR_OR_FIX_REJECTED).action
        is RecoveryAction.REEMIT_SAME_AGENT
    )
    assert recovery_rule(RecoveryEvent.STALE_CHILD).action is RecoveryAction.DISCARD
    assert recovery_rule(RecoveryEvent.DUPLICATE_RESULT).action is RecoveryAction.NOOP
    assert (
        recovery_rule(RecoveryEvent.NO_PROGRESS).action
        is RecoveryAction.HALT_NEED_HUMAN
    )
    assert (
        recovery_rule(RecoveryEvent.BUGFIX_NEEDS_HUMAN).action
        is RecoveryAction.HALT_NEED_HUMAN
    )


def test_qa_rejection_classification_keeps_product_and_handoff_routes_separate() -> (
    None
):
    assert (
        qa_pass_recovery_event("runtime_evidence_stale")
        is RecoveryEvent.QA_PASS_HANDOFF_REJECTED
    )
    assert (
        qa_pass_recovery_event("runtime_evidence_status_missing")
        is RecoveryEvent.QA_PASS_HANDOFF_REJECTED
    )
    assert (
        qa_pass_recovery_event("runtime_evidence_command_missing")
        is RecoveryEvent.QA_PASS_HANDOFF_REJECTED
    )
    assert (
        qa_pass_recovery_event("qa_new_artifact_required")
        is RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED
    )
    assert (
        qa_pass_recovery_event("product_assertion_failed")
        is RecoveryEvent.QA_PASS_PRODUCT_EVIDENCE_REJECTED
    )
    assert (
        recovery_rule(RecoveryEvent.QA_RUNTIME_BLOCKED).retry_budget
        == RUNTIME_BOOTSTRAP_MAX_CYCLES
    )


def test_registry_action_is_the_only_source_for_recovery_child_route() -> None:
    assert recovery_route_for(
        RecoveryEvent.INVALID_RESULT_FENCE,
        expected_agent="verify-qa",
        reason="schema rejected",
        event_name="verdict_transition_rejected",
    ).agent_id == "verify-qa"
    assert recovery_route_for(
        RecoveryEvent.QA_PASS_HANDOFF_REJECTED,
        expected_agent="verify-qa",
        reason="handoff rejected",
        event_name="qa_gate_repair_required",
    ).agent_id == "gate-repair"
    assert recovery_route_for(
        RecoveryEvent.QA_NEW_ARTIFACT_REQUIRED,
        expected_agent="gate-repair",
        reason="new artifact",
        event_name="qa_gate_repair_required",
    ).agent_id == "verify-qa"
    product_route = recovery_route_for(
        RecoveryEvent.ACCEPTED_QA_FAILURE,
        expected_agent="verify-qa",
        reason="product fail",
        event_name="verdict_recorded",
    )
    assert product_route is not None
    assert product_route.action is RecoveryAction.ROUTE_BUGFIX
    assert product_route.agent_id == ""


def test_completed_qa_gate_repair_unblocks_only_verify_qa() -> None:
    cursor = Cursor(
        epic_id="E1",
        role="app",
        phase="QA",
        step_id="QA",
        session_id="session-1",
    )

    route = resolve_recovery_route(_RecoveryEngine(cursor), cursor)

    assert route is not None
    assert route.agent_id == "verify-qa"
    assert route.event_name == "repair_recorded"
