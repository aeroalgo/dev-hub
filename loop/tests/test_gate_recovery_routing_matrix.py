"""One GATE CLOSE life for IMPLEMENT — verify → PASS | FAIL | DENY.

Crooked paths that must stay dead:
- spawn DENY must not steal a later product FAIL
- spawn DENY continues via gate_close_continue but does not burn FAIL cycles
- FAIL + spawn noise → parent fixes product blockers, then reverifies
"""

from __future__ import annotations

from pathlib import Path

import pytest

from loop.kernel.cli import (
    _gate_recovery_prompt,
    _phase_incomplete_continue_prompt,
    _phase_instruction,
    main,
)
from loop.kernel.engine import LoopEngine, TransitionError
from loop.kernel.model import RuntimeResult
from loop.kernel.recovery import RecoveryAction, resolve_recovery_route
from loop.kernel.lifecycle import SubagentLifecycle
from loop.kernel.runtime import CodexRuntime
from loop.kernel.repair_policy import gate_spawn_ritual_block
from loop.kernel.session import SessionOutcome, SessionRun, SessionSupervisor
from loop.tests.test_kernel import _finish_via_gate, seed_project


PRODUCT_BLOCKER = (
    "cp3 | src/domain/indicator.rs | Add an admitted or blocked registry record "
    "for eligible EhlersLeading"
)


class _GateCloseRuntime:
    def run(self, prompt, *, model, project, log_path, timeout):
        return RuntimeResult("codex", 0, log_path)


def _cursor(engine: LoopEngine):
    cursor = engine.store.read()
    assert cursor is not None
    return cursor


def _record_spawn_reject(
    engine: LoopEngine,
    *,
    expected_agent: str,
    agent_id: str = "unknown",
    codes: list[str] | None = None,
    error: str = "managed child spawn denied",
) -> None:
    cursor = _cursor(engine)
    engine.record_event(
        {
            "event": "managed_child_spawn_rejected",
            "agent_id": agent_id,
            "expected_agent_id": expected_agent,
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "diagnostic_codes": codes
            or ["managed_child_spawn_rejected", "verifier_pack_incomplete"],
            "errors": [error],
        }
    )


def _record_product_fail(
    engine: LoopEngine, *, blocker: str, agent_id: str = "verify-implement"
) -> None:
    cursor = _cursor(engine)
    engine.record_event(
        {
            "event": "verdict_recorded",
            "agent_id": agent_id,
            "verdict": "FAIL",
            "outcome": "fail",
            "phase": cursor.phase,
            "step_id": cursor.step_id,
            "epic_id": cursor.epic_id,
            "session_id": cursor.session_id,
            "phase_epoch": cursor.phase_epoch,
            "blockers": [blocker],
        }
    )


def _run_managed_stop(engine: LoopEngine, label: str):
    return SessionSupervisor(
        engine, _GateCloseRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step(label, model="test", project=engine.paths.project)


def _assert_product_fail_recovery(engine: LoopEngine, *, blocker: str, run) -> None:
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert run.reason == "gate_close_continue:product:verify-implement:FAIL"
    recovered = _cursor(engine)
    retry = engine.store.latest_event("retry")
    assert retry is not None
    details = retry["details"]
    assert details["recovery_agent"] == "verify-implement"
    assert details["trigger"] == "accepted_gate_failure"
    assert details["recovery_event"]["event"] == "verdict_recorded"
    assert details["gate_failure"]["blockers"] == [blocker]
    assert details.get("gate_close_continue") is True
    route = resolve_recovery_route(engine, recovered)
    assert route is not None and route.agent_id == "verify-implement"
    recovery = _gate_recovery_prompt(recovered, engine)
    assert "classify each VERIFIER BLOCKER" in recovery or "BLOCKER ROUTE" in recovery
    assert "VERIFIER BLOCKERS" in recovery
    assert blocker.split("|", 1)[0].strip() in recovery
    body = engine._render_body(recovered)
    assert "VERIFIER BLOCKERS" in body
    assert "GATE CLOSE CONTRACT" in body or "VERIFIER BLOCKERS" in body
    phase = _phase_instruction(recovered, engine.paths.project, engine)
    assert "gate-repair" in phase or "GATE CLOSE CONTRACT" in phase


def _assert_spawn_deny_continue(engine: LoopEngine, *, expected_agent: str, run) -> None:
    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert run.reason == "gate_close_continue:spawn_denied"
    recovered = _cursor(engine)
    retry = engine.store.latest_event("retry")
    assert retry is not None
    details = retry["details"]
    assert details.get("gate_close_continue") is True
    assert details["recovery_event"]["event"] == "managed_child_spawn_rejected"
    assert details["recovery_agent"] == expected_agent
    route = resolve_recovery_route(engine, recovered)
    assert route is not None and route.agent_id == expected_agent


_MATRIX_CASES = [
    (
        "stale_non_gate_collab_then_product_fail",
        lambda engine: (
            _record_spawn_reject(
                engine,
                expected_agent="verify-implement",
                agent_id="unknown",
                codes=["managed_child_spawn_rejected", "non_gate_collab_spawn"],
                error="non_gate_collab_spawn",
            ),
            _record_product_fail(engine, blocker=PRODUCT_BLOCKER),
        ),
        lambda engine, run: _assert_product_fail_recovery(
            engine, blocker=PRODUCT_BLOCKER, run=run
        ),
    ),
    (
        "stale_checklist_mismatch_then_product_fail",
        lambda engine: (
            _record_spawn_reject(
                engine,
                expected_agent="verify-implement",
                agent_id="verify-implement",
                codes=["managed_child_spawn_rejected", "prompt_empty"],
                error="checklist_ref_mismatch",
            ),
            _record_product_fail(engine, blocker=PRODUCT_BLOCKER),
        ),
        lambda engine, run: _assert_product_fail_recovery(
            engine, blocker=PRODUCT_BLOCKER, run=run
        ),
    ),
    (
        "many_stale_spawn_denies_then_product_fail",
        lambda engine: (
            [
                _record_spawn_reject(
                    engine,
                    expected_agent="verify-implement",
                    agent_id="unknown",
                    codes=["managed_child_spawn_rejected", "non_gate_collab_spawn"],
                    error="non_gate_collab_spawn",
                )
                for _ in range(3)
            ],
            _record_product_fail(engine, blocker=PRODUCT_BLOCKER),
        ),
        lambda engine, run: _assert_product_fail_recovery(
            engine, blocker=PRODUCT_BLOCKER, run=run
        ),
    ),
    (
        "product_fail_then_spawn_noise_still_product",
        lambda engine: (
            _record_product_fail(
                engine,
                blocker="ownership_gap | s03.yaml | repair the missing owner",
            ),
            _record_spawn_reject(
                engine,
                expected_agent="gate-repair",
                agent_id="verify-implement",
                error="expected gate-repair",
            ),
        ),
        lambda engine, run: _assert_product_fail_recovery(
            engine,
            blocker="ownership_gap | s03.yaml | repair the missing owner",
            run=run,
        ),
    ),
    (
        "pure_product_fail",
        lambda engine: (_record_product_fail(engine, blocker=PRODUCT_BLOCKER),),
        lambda engine, run: _assert_product_fail_recovery(
            engine, blocker=PRODUCT_BLOCKER, run=run
        ),
    ),
    (
        "pure_spawn_deny_continues_gate_close",
        lambda engine: (
            _record_spawn_reject(
                engine,
                expected_agent="verify-implement",
                agent_id="verify-implement",
                codes=["managed_child_spawn_rejected", "prompt_empty"],
                error="prompt_empty",
            ),
        ),
        lambda engine, run: _assert_spawn_deny_continue(
            engine, expected_agent="verify-implement", run=run
        ),
    ),
]


@pytest.mark.parametrize(
    "case_id,setup,assert_fn",
    _MATRIX_CASES,
    ids=[case[0] for case in _MATRIX_CASES],
)
def test_gate_recovery_routing_matrix(tmp_path: Path, case_id, setup, assert_fn) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    assert _cursor(engine).phase == "IMPLEMENT"
    session_id = _cursor(engine).session_id
    phase_epoch = _cursor(engine).phase_epoch
    setup(engine)
    run = _run_managed_stop(engine, case_id)
    assert _cursor(engine).session_id == session_id
    assert _cursor(engine).phase_epoch == phase_epoch
    assert_fn(engine, run)


def test_spawn_deny_then_product_fail_is_one_life_not_exhausted(tmp_path: Path) -> None:
    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    _record_spawn_reject(
        engine,
        expected_agent="verify-implement",
        codes=["managed_child_spawn_rejected", "non_gate_collab_spawn"],
        error="non_gate_collab_spawn",
    )
    first = _run_managed_stop(engine, "spawn deny")
    assert first.reason == "gate_close_continue:spawn_denied"
    assert engine.store.latest_event("retry")["details"].get("gate_close_continue") is True
    assert engine.store.latest_event("retry")["details"].get("trigger") == "managed_child_spawn_rejected"

    _record_product_fail(engine, blocker=PRODUCT_BLOCKER)
    second = _run_managed_stop(engine, "product fail after spawn continue")
    assert second.reason == "gate_close_continue:product:verify-implement:FAIL"
    assert _cursor(engine).status.value != "halted"
    route = resolve_recovery_route(engine, _cursor(engine))
    assert route is not None and route.agent_id == "verify-implement"
    body = engine._render_body(_cursor(engine))
    assert "VERIFIER BLOCKERS" in body


def test_second_product_fail_continues_gate_close_not_exhausted(tmp_path: Path) -> None:
    """Ritual must keep FAIL→fix→verify; no halt after one product recovery."""

    paths = seed_project(tmp_path)
    engine = LoopEngine(paths)
    _record_product_fail(engine, blocker=PRODUCT_BLOCKER)
    first = _run_managed_stop(engine, "product fail")
    assert first.reason == "gate_close_continue:product:verify-implement:FAIL"

    _record_product_fail(
        engine,
        blocker=(
            "cp3_again | src/domain/indicator.rs | Still missing EhlersLeading admission"
        ),
    )
    second = _run_managed_stop(engine, "product fail")
    assert second.outcome == SessionOutcome.SESSION_ROTATED
    assert "exhausted" not in (second.reason or "")
    assert second.reason == "gate_close_continue:product:verify-implement:FAIL"
    assert _cursor(engine).status.value != "halted"
    route = resolve_recovery_route(engine, _cursor(engine))
    assert route is not None and route.agent_id == "verify-implement"


def test_gate_close_timeout_after_deny_keeps_identity_and_route(tmp_path: Path) -> None:
    engine = LoopEngine(seed_project(tmp_path))
    session_id = _cursor(engine).session_id
    _record_spawn_reject(engine, expected_agent="verify-implement")
    _run_managed_stop(engine, "spawn deny")

    class TimedOutRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            return RuntimeResult("codex", 124, log_path, timed_out=True)

    run = SessionSupervisor(
        engine, TimedOutRuntime(), timeout=1, max_attempts=1, backoff=0
    ).run_step("timeout during gate close", model="test", project=engine.paths.project)

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert _cursor(engine).session_id == session_id
    assert _cursor(engine).status.value == "active"
    assert engine.store.latest_event("retry")["details"]["gate_close_continue"] is True
    assert resolve_recovery_route(engine, _cursor(engine)).agent_id == "verify-implement"
    assert engine.store.latest_event("step_restarted") is None


def test_gate_close_repair_done_then_deny_requires_same_verifier(tmp_path: Path) -> None:
    engine = LoopEngine(seed_project(tmp_path))
    cursor = _cursor(engine)
    _record_product_fail(engine, blocker=PRODUCT_BLOCKER)
    failure = engine.latest_gate_failure(cursor)
    engine.retry("gate_close_continue:product", details={
        "gate_close_continue": True,
        "gate_failure": failure,
        "recovery_event": failure,
        "recovery_agent": "verify-implement",
    })
    engine.record_event({
        "event": "repair_recorded",
        "agent_id": "gate-repair",
        "status": "done",
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "epic_id": cursor.epic_id,
        "session_id": cursor.session_id,
        "remaining_blockers": [],
    })
    runtime = CodexRuntime(progress=False)
    runtime._collab_lifecycle = SubagentLifecycle(engine.paths)

    correction = runtime._denied_spawn_correction("prompt_empty")

    assert "agent_type=verify-implement" in correction
    assert "ACCEPTED BLOCKERS" not in correction
    assert resolve_recovery_route(engine, cursor).agent_id == "verify-implement"
    prompt = _gate_recovery_prompt(_cursor(engine), engine)
    assert "repair_recorded" in prompt
    assert "fix the concrete VERIFIER BLOCKERS in parent" not in prompt


def test_gate_close_qa_product_failure_routes_queue_not_verifier() -> None:
    ritual = gate_spawn_ritual_block(agent_id="verify-qa")
    assert "bugfix queue" in ritual
    assert "finish QA once to route BUGFIX" in ritual
    assert "For protocol/fence blockers" in ritual
    with pytest.raises(ValueError, match="exact agent_type"):
        gate_spawn_ritual_block(agent_id="")


def test_gate_close_qa_product_failure_registry_routes_parent_to_bugfix(tmp_path: Path) -> None:
    engine = LoopEngine(seed_project(tmp_path))
    _finish_via_gate(engine)
    _finish_via_gate(engine)
    cursor = _cursor(engine)
    assert cursor.phase == "QA"
    _record_product_fail(engine, blocker=PRODUCT_BLOCKER, agent_id="verify-qa")

    route = resolve_recovery_route(engine, cursor)
    assert route is not None and route.action is RecoveryAction.ROUTE_BUGFIX
    assert route.agent_id == ""
    prompt = _phase_instruction(cursor, tmp_path, engine)
    assert "bugfix-queue.yaml" in prompt
    assert "Do not send a product QA failure to gate-repair" in prompt
    with pytest.raises(TransitionError, match="qa_product_failure_required"):
        SubagentLifecycle(engine.paths)._guard_child_spawn("verify-qa", cursor)


def test_gate_close_new_product_work_is_not_false_no_progress(tmp_path: Path) -> None:
    engine = LoopEngine(seed_project(tmp_path))
    _record_product_fail(engine, blocker=PRODUCT_BLOCKER)
    _run_managed_stop(engine, "same prompt")

    class ProductFixRuntime:
        def run(self, prompt, *, model, project, log_path, timeout):
            (project / "product-progress.txt").write_text("new work", encoding="utf-8")
            cursor = _cursor(engine)
            engine.record_event({
                "event": "verdict_recorded", "agent_id": "verify-implement", "verdict": "FAIL",
                "phase": cursor.phase, "step_id": cursor.step_id, "epic_id": cursor.epic_id,
                "session_id": cursor.session_id, "phase_epoch": cursor.phase_epoch,
                "recorded_at": "2026-12-18T00:00:01Z", "blockers": [PRODUCT_BLOCKER],
            })
            return RuntimeResult("codex", 0, log_path)

    run = SessionSupervisor(
        engine, ProductFixRuntime(), timeout=1, max_attempts=3, backoff=0
    ).run_step("same prompt", model="test", project=engine.paths.project)

    assert run.reason == "gate_close_continue:product:verify-implement:FAIL"
    assert _cursor(engine).status.value == "active"
    assert engine.store.latest_event("retry")["details"]["no_progress_count"] == 0


def test_gate_close_unchanged_exit_halts_only_for_no_progress(tmp_path: Path) -> None:
    engine = LoopEngine(seed_project(tmp_path))
    _record_spawn_reject(engine, expected_agent="verify-implement")
    _run_managed_stop(engine, "spawn deny")
    first = _run_managed_stop(engine, "no boundary")
    assert first.reason == "gate_close_continue:no_new_gate_verdict"
    second = _run_managed_stop(engine, "no boundary")
    assert second.reason.startswith("NEED_HUMAN:no_progress:")
    assert engine.store.latest_event("step_restarted") is None


def test_implement_prose_exit_is_gate_close_continue_not_finish_not_committed(
    tmp_path: Path,
) -> None:
    """Diary-blocker / pre-gate bailout must keep GATE CLOSE same step life."""

    engine = LoopEngine(seed_project(tmp_path))
    before = _cursor(engine)
    assert before.phase == "IMPLEMENT"
    implement = (
        tmp_path
        / "memory-bank/app/implement/E1/s01-one.yaml"
    )
    implement.write_text(
        implement.read_text(encoding="utf-8")
        + """
evidence:
  - command: NEFTEGAZ_BROWSER=chromium scripts/run_browser_qa.py
    result: blocked before browser startup; .venv playwright missing sync_playwright
decisions:
  - decision: Stop at Playwright env boundary
    why: Chromium download failed with ECONNRESET; must bootstrap project .venv
""",
        encoding="utf-8",
    )

    run = SessionSupervisor(
        engine, _GateCloseRuntime(), timeout=1, max_attempts=1, backoff=0
    ).run_step(
        "blocked diary",
        model="test",
        project=engine.paths.project,
        session_id=before.session_id,
    )

    assert run.outcome == SessionOutcome.SESSION_ROTATED
    assert "gate_close_continue:phase_incomplete:verify-implement" in run.reason
    assert not run.reason.startswith("finish_not_committed")
    assert engine.store.latest_event("step_restarted") is None
    retry = engine.store.latest_event("retry")
    assert retry is not None
    assert retry["details"]["gate_close_continue"] is True
    assert retry["details"]["trigger"] == "phase_incomplete_without_gate"
    assert retry["details"]["required_gate"] == "verify-implement"
    open_blockers = retry["details"].get("open_blockers") or []
    assert open_blockers
    assert any("sync_playwright" in row for row in open_blockers)
    carried = engine.store.latest_event("step_open_blockers")
    assert carried is not None
    assert carried["source"] == "phase_incomplete_without_gate"

    after = _cursor(engine)
    prompt = _phase_incomplete_continue_prompt(after, engine)
    assert "GATE CLOSE CONTRACT (continue this step" in prompt
    assert "verify-implement" in prompt
    assert "Environment bootstrap" in prompt
    assert "OPEN BLOCKERS" in prompt
    assert "sync_playwright" in prompt


def test_step_restart_carries_open_blockers_into_handoff(tmp_path: Path) -> None:
    """Limit restart must keep OPEN BLOCKERS visible and actionable."""

    engine = LoopEngine(seed_project(tmp_path))
    before = _cursor(engine)
    engine.record_event(
        {
            "event": "step_open_blockers",
            "epic_id": before.epic_id,
            "step_id": before.step_id,
            "phase": before.phase,
            "session_id": before.session_id,
            "source": "test",
            "blockers": [
                "evidence:browser | blocked; missing sync_playwright in .venv",
            ],
        }
    )
    restarted = engine.restart_step(
        "session_attempts_exhausted:finish_not_committed",
        expected_revision=before.revision,
    )
    assert restarted.changed
    body = engine.paths.active_context.read_text(encoding="utf-8")
    assert "STEP RESTART" in body
    assert "OPEN BLOCKERS" in body
    assert "sync_playwright" in body
    assert "KEEP and FIX carried OPEN BLOCKERS" in body
    assert "NOT a clean-slate" in body
    carried = engine.store.latest_event("step_open_blockers")
    assert carried is not None
    assert carried["source"] == "step_restart_carry"


def test_gate_close_deny_does_not_consume_run_step_budget(tmp_path: Path, monkeypatch) -> None:
    seed_project(tmp_path)
    monkeypatch.setattr("loop.kernel.cli.activate_loop_process", lambda **kwargs: None)
    monkeypatch.setattr("loop.kernel.cli.project_after_transition", lambda **kwargs: None)
    monkeypatch.setattr("loop.kernel.cli.runtime_for", lambda *args, **kwargs: object())
    calls = []

    class FakeSupervisor:
        def __init__(self, engine, runtime, **kwargs):
            self.engine = engine

        def run_step(self, prompt, *, model, project, session_id=None):
            calls.append(session_id)
            if len(calls) == 1:
                retry = self.engine.retry("gate_close_continue:spawn_denied", details={
                    "gate_close_continue": True,
                    "recovery_agent": "verify-implement",
                })
                return SessionRun(SessionOutcome.SESSION_ROTATED, None, retry, retry.reason, 0)
            return SessionRun(SessionOutcome.COMMITTED, None, None, "done", 0)

    monkeypatch.setattr("loop.kernel.cli.SessionSupervisor", FakeSupervisor)
    assert main([
        "run", "--project", str(tmp_path), "--epic", "E1", "--model", "test",
        "--max-steps", "1", "--json",
    ]) == 0
    assert len(calls) == 2 and calls[0] == calls[1]
