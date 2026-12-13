from __future__ import annotations

from pathlib import Path

from loop.kernel.qa_route import (
    qa_artifact_wire_appetite_conflict,
    qa_fail_blocker_queue_coverage,
    qa_live_wire_deferred_in_plan,
)
from loop.tests.test_kernel import write


def test_qa_live_wire_deferred_reads_appetite_cut_list(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/plan/E1/yaml/decompose-index.yaml",
        """schema: epic-decompose-index/v1
epic_id: E1
appetite:
  cut_list:
    - fixture-only harness for closing QA
""",
    )
    assert qa_live_wire_deferred_in_plan(tmp_path, "app", "E1")


class _FakeStore:
    def __init__(self, event: dict) -> None:
        self._event = event

    def latest_event(self, name: str):
        if name == "verdict_recorded":
            return self._event
        return None


class _FakeCursor:
    session_id = "s1"
    epic_id = "E1"
    step_id = "QA"
    phase_epoch = "1"


def test_qa_fail_blocker_queue_coverage_counts_active_items(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-001
    status: open
""",
    )
    store = _FakeStore(
        {
            "agent_id": "verify-qa",
            "verdict": "FAIL",
            "session_id": "s1",
            "epic_id": "E1",
            "step_id": "QA",
            "verdict_phase_epoch": "1",
            "blockers": ["a | p | x", "b | p | y"],
        }
    )
    ok, reason = qa_fail_blocker_queue_coverage(
        tmp_path, "app", "E1", store, _FakeCursor()
    )
    assert not ok
    assert "bugfix_queue_blockers_incomplete" in reason


def test_qa_wire_appetite_conflict_detects_required_blocked_wire(tmp_path: Path) -> None:
    write(
        tmp_path / "memory-bank/app/plan/E1/yaml/decompose-index.yaml",
        """schema: epic-decompose-index/v1
epic_id: E1
appetite:
  cut_list:
    - owner cut — live peer wire deferred
""",
    )
    write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261213.yaml",
        """schema: app-qa/v1
qa_result: fail
lanes:
  - id: wire_journey
    required: true
    status: blocked
""",
    )
    ok, reason = qa_artifact_wire_appetite_conflict(tmp_path, "app", "E1")
    assert not ok
    assert "qa_wire_blocked_conflicts_appetite_cut" in reason