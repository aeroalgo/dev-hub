from loop.kernel.recovery import (
    RECOVERY_REGISTRY,
    RUNTIME_BOOTSTRAP_MAX_CYCLES,
    SCHEMA_REEMIT_MAX_RETRIES,
    RecoveryAction,
    RecoveryEvent,
    RecoveryOwner,
    qa_pass_recovery_event,
    recovery_rule,
)


def test_each_recovery_event_has_one_owned_action_and_terminal_policy() -> None:
    assert set(RECOVERY_REGISTRY) == set(RecoveryEvent)
    for event in RecoveryEvent:
        rule = recovery_rule(event)
        assert rule.event is event
        assert isinstance(rule.owner, RecoveryOwner)
        assert isinstance(rule.action, RecoveryAction)
        assert isinstance(rule.terminal_action, RecoveryAction)
        assert rule.retry_budget >= 0


def test_schema_and_stale_recovery_rules_are_bounded_or_terminal() -> None:
    assert (
        recovery_rule(RecoveryEvent.INVALID_RESULT_FENCE).retry_budget
        == SCHEMA_REEMIT_MAX_RETRIES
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
