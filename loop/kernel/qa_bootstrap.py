from __future__ import annotations

from typing import Any

from .recovery import RUNTIME_BOOTSTRAP_MAX_CYCLES


def runtime_bootstrap_cycle_count(store: Any, cursor: Any) -> int:
    phase = str(getattr(cursor, "phase", "") or "")
    if not phase:
        return 0
    return int(
        store.event_match_count(
            "repair_recorded",
            {
                "agent_id": "runtime-bootstrap",
                "phase": phase,
                "parent_evidence_id": cursor.session_id,
            },
        )
    )


def runtime_bootstrap_budget_exhausted(store: Any, cursor: Any) -> bool:
    phase = str(getattr(cursor, "phase", "") or "")
    if phase not in {"QA", "BUGFIX"}:
        return False
    return runtime_bootstrap_cycle_count(store, cursor) >= RUNTIME_BOOTSTRAP_MAX_CYCLES


def qa_runtime_bootstrap_handoff_required(
    store: Any,
    cursor: Any,
    *,
    latest_event: dict[str, Any] | None = None,
) -> bool:
    """Force QA→BUGFIX handoff after bootstrap budget is spent and the gap remains."""
    if str(getattr(cursor, "phase", "") or "") != "QA":
        return False
    if not runtime_bootstrap_budget_exhausted(store, cursor):
        return False
    event = latest_event
    if event is None:
        event = store.latest_event_any({"verdict_recorded", "repair_recorded"})
    if event is None:
        return True
    name = str(event.get("event") or "")
    if name == "verdict_recorded":
        verdict = str(event.get("verdict") or "").upper()
        return verdict in {"BLOCKED", "FAIL"}
    if name == "repair_recorded" and str(event.get("agent_id") or "") == "runtime-bootstrap":
        status = str(event.get("status") or "").lower()
        # After max cycles, fail/partial must hand off immediately. status=done still
        # gets one parent lane re-run; handoff is forced only if verify-qa stays BLOCKED.
        return status in {"fail", "partial"}
    return False


def qa_runtime_bootstrap_handoff_prompt(*, cycles: int, blockers_block: str = "") -> str:
    return (
        "\nGATE CLOSE CONTRACT: runtime-bootstrap budget exhausted "
        f"({cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES} accepted repair_recorded cycles). "
        "Parent-visible runtime activation did not clear the required lane/wire gap "
        "(including false status=done that left ELMS_BROWSER_TEST_* / seed unavailable to the parent). "
        f"{blockers_block}"
        "HARD: FORBIDDEN spawn agent_type=runtime-bootstrap again. "
        "FORBIDDEN respawn verify-qa to chase the same runtime BLOCKED. "
        "Write/update canonical qa-*.yaml with qa_result: blocked|fail and eligible blockers, "
        "create/merge open bugfix-queue.yaml item runtime_bootstrap_failed "
        "(or the concrete remaining product/runtime gap), then MUST run "
        "`python3 $DEV_HUB/bin/loop.py finish --project <cwd> --step QA` once → BUGFIX. "
        "Only respawn verify-qa if the qa artifact or bugfix-queue is invalid for finish.\n"
    )


__all__ = [
    "RUNTIME_BOOTSTRAP_MAX_CYCLES",
    "qa_runtime_bootstrap_handoff_prompt",
    "qa_runtime_bootstrap_handoff_required",
    "runtime_bootstrap_budget_exhausted",
    "runtime_bootstrap_cycle_count",
]
