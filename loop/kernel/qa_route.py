"""QA → BUGFIX routing checks (charter, appetite cut, full blocker queue)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .index import (
    bugfix_queue_path,
    bugfix_queue_route_intake,
    index_path,
    phase_artifacts,
    phase_payload,
    qa_verdict,
    sync_bugfix_queue_evidence,
)

_LIVE_WIRE_DEFERRED_CUT = re.compile(
    r"(live peer wire|wire_journey deferred|fixture[- ]only|fixture contract harness|"
    r"owner cut.*wire|peer wire deferred)",
    re.IGNORECASE,
)

_ACTIVE_QUEUE_STATUSES = frozenset({"open", "in_progress", "blocked"})


def qa_live_wire_deferred_in_plan(project: Path, role: str, epic_id: str) -> bool:
    """True when decompose appetite cut_list defers live peer / wire_journey."""

    path = index_path(project, role, epic_id)
    payload = phase_payload(path)
    if not isinstance(payload, dict):
        return False
    appetite = payload.get("appetite")
    if not isinstance(appetite, dict):
        return False
    cuts = appetite.get("cut_list")
    if not isinstance(cuts, list):
        return False
    for entry in cuts:
        text = str(entry or "").strip()
        if text and _LIVE_WIRE_DEFERRED_CUT.search(text):
            return True
    return False


def qa_artifact_wire_appetite_conflict(
    project: Path, role: str, epic_id: str
) -> tuple[bool, str]:
    """Fail when plan defers live wire but QA still claims required blocked wire_journey."""

    if not qa_live_wire_deferred_in_plan(project, role, epic_id):
        return True, "qa_appetite_wire_ok"
    artifacts = phase_artifacts(project, role, epic_id, "qa")
    if not artifacts:
        return True, "qa_appetite_wire_ok"
    payload = phase_payload(artifacts[-1])
    if not isinstance(payload, dict):
        return True, "qa_appetite_wire_ok"

    charter = payload.get("charter")
    if isinstance(charter, dict):
        surfaces = charter.get("surfaces_required")
        if isinstance(surfaces, list) and "wire_journey" in {
            str(s).strip() for s in surfaces if str(s).strip()
        }:
            lanes = payload.get("lanes")
            wire_lane = None
            if isinstance(lanes, list):
                for lane in lanes:
                    if isinstance(lane, dict) and str(lane.get("id") or "").strip() == "wire_journey":
                        wire_lane = lane
                        break
            if wire_lane is None or wire_lane.get("required") is True:
                status = (
                    str(wire_lane.get("status") or "").strip().lower()
                    if wire_lane
                    else ""
                )
                if status in {"blocked", "fail", "failed"}:
                    return (
                        False,
                        "qa_wire_blocked_conflicts_appetite_cut: plan cut_list defers live "
                        "peer wire — wire_journey must be not_applicable/skipped with owner "
                        "cut reason, not required+blocked",
                    )

    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        return True, "qa_appetite_wire_ok"
    for lane in lanes:
        if not isinstance(lane, dict):
            continue
        if str(lane.get("id") or "").strip() != "wire_journey":
            continue
        if lane.get("required") is not True:
            continue
        status = str(lane.get("status") or "").strip().lower()
        if status in {"blocked", "fail", "failed"}:
            return (
                False,
                "qa_wire_blocked_conflicts_appetite_cut: plan cut_list defers live peer "
                "wire — set wire_journey not_applicable (or remove from surfaces_required) "
                "before verify-qa/finish QA",
            )
    return True, "qa_appetite_wire_ok"


def _latest_verify_qa_fail_blockers(store: Any, cursor: Any) -> list[str]:
    event = store.latest_event("verdict_recorded")
    if not isinstance(event, dict):
        return []
    expected = (
        ("session_id", str(getattr(cursor, "session_id", "") or "")),
        ("epic_id", str(getattr(cursor, "epic_id", "") or "")),
        ("step_id", str(getattr(cursor, "step_id", "") or "")),
        ("agent_id", "verify-qa"),
        ("verdict_phase_epoch", str(getattr(cursor, "phase_epoch", "") or "")),
    )
    if not all(str(event.get(field) or "") == value for field, value in expected):
        return []
    if str(event.get("verdict") or "").upper() not in {"FAIL", "BLOCKED"}:
        return []
    return [str(row).strip() for row in event.get("blockers") or [] if str(row).strip()]


def qa_fail_blocker_queue_coverage(
    project: Path,
    role: str,
    epic_id: str,
    store: Any,
    cursor: Any,
) -> tuple[bool, str]:
    """Require bugfix-queue open items to cover every verify-qa FAIL blocker (merge, not one-by-one)."""

    blockers = _latest_verify_qa_fail_blockers(store, cursor)
    if not blockers:
        return True, "bugfix_queue_blockers_not_required"
    payload = phase_payload(bugfix_queue_path(project, role, epic_id))
    if not isinstance(payload, dict):
        return False, "bugfix_queue_missing"
    items = payload.get("items")
    if not isinstance(items, list):
        return False, "bugfix_queue_items_missing"
    active = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip().lower()
        if status in _ACTIVE_QUEUE_STATUSES:
            active += 1
    needed = len(blockers)
    if active < needed:
        return (
            False,
            f"bugfix_queue_blockers_incomplete: verify-qa listed {needed} blocker(s) but "
            f"queue has {active} open/in_progress/blocked item(s); merge all blockers "
            "into bugfix-queue.yaml before finish --step QA",
        )
    return True, "bugfix_queue_blockers_covered"


def qa_failure_route_ready(
    project: Path,
    role: str,
    epic_id: str,
    store: Any,
    cursor: Any,
) -> tuple[bool, str]:
    """Full machine check for QA fail/blocked → BUGFIX (single batch queue)."""

    artifacts = phase_artifacts(project, role, epic_id, "qa")
    qa_status = qa_verdict(artifacts[-1]) if artifacts else None
    if str(getattr(cursor, "phase", "") or "") != "QA":
        return False, "not_qa_phase"
    if qa_status not in {"fail", "failed", "blocked"}:
        return False, "qa_result_not_fail"
    synced, sync_reason = sync_bugfix_queue_evidence(project, role, epic_id)
    if not synced:
        return False, sync_reason
    wire_ok, wire_reason = qa_artifact_wire_appetite_conflict(project, role, epic_id)
    if not wire_ok:
        return False, wire_reason
    intake_ok, intake_reason = bugfix_queue_route_intake(project, role, epic_id)
    if not intake_ok:
        return False, intake_reason
    cover_ok, cover_reason = qa_fail_blocker_queue_coverage(
        project, role, epic_id, store, cursor
    )
    if not cover_ok:
        return False, cover_reason
    return True, "qa_failure_route_ready"


__all__ = [
    "qa_artifact_wire_appetite_conflict",
    "qa_fail_blocker_queue_coverage",
    "qa_failure_route_ready",
    "qa_live_wire_deferred_in_plan",
]