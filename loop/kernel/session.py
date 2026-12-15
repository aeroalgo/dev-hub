from __future__ import annotations

import re
import time
from dataclasses import dataclass
from enum import StrEnum

from .engine import LoopEngine, TransitionError
from .index import bugfix_queue_needs_human_state
from .model import RuntimeResult, Transition
from .recovery import RecoveryAction, RecoveryEvent, recovery_rule
from .runtime import Runtime
from .thrash_guard import (
    MAX_NO_PROGRESS_REPEATS,
    failure_category,
    input_hash,
    no_progress_count,
    operation_fingerprint,
    project_fingerprint,
)
from .verdict import is_protocol_blocker_row

_RATE_LIMIT_RE = re.compile(
    r"(?i)(?:\b429\b|too many requests|rate[_ ]?limit(?:ed|ing)?|resource[_ ]?exhausted)"
)
MAX_GATE_RECOVERY_CYCLES = 3


class SessionOutcome(StrEnum):
    COMMITTED = "committed"
    STATE_CHANGED = "state_changed"
    PROGRESS_CONTINUE = "progress_continue"
    STEP_RESTARTED = "step_restarted"
    SESSION_ROTATED = "session_rotated"
    USER_INTERRUPT = "user_interrupt"
    TIMEOUT = "timeout"
    RUNTIME_FAILURE = "runtime_failure"
    FINISH_NOT_COMMITTED = "finish_not_committed"


@dataclass(frozen=True)
class SessionRun:
    outcome: SessionOutcome
    result: RuntimeResult | None
    transition: Transition | None
    reason: str
    return_code: int


class SessionSupervisor:
    """Owns session outcome classification and bounded retry policy.

    HARD: one runtime process per GATE_IDENTITY. Soft retries mint a new
    session_id and return SESSION_ROTATED so the outer cli rebuilds the prompt
    and starts a new process. Never re-enter work under the same session_id.

    Provider rate limits (429) are non-retryable: halt immediately. Retrying
    only multiplies provider load while the quota window is still hot.
    """

    def __init__(self, engine: LoopEngine, runtime: Runtime, *, timeout: int, max_attempts: int, backoff: float):
        self.engine = engine
        self.runtime = runtime
        self.timeout = max(1, timeout)
        self.max_attempts = max(1, max_attempts)
        self.backoff = max(0.0, backoff)

    @staticmethod
    def _details(result: RuntimeResult) -> dict[str, object]:
        return {
            "runtime": result.runtime,
            "exit_code": result.exit_code,
            "log_path": str(result.log_path),
            "timed_out": result.timed_out,
            "idle_timed_out": result.idle_timed_out,
            "hung": result.hung,
            "elapsed_sec": result.elapsed_sec,
            "heartbeat_count": result.heartbeat_count,
            "interrupted": result.interrupted,
            "message": result.message,
        }

    @staticmethod
    def _is_rate_limited(result: RuntimeResult) -> bool:
        message = result.message or ""
        if _RATE_LIMIT_RE.search(message):
            return True
        try:
            text = result.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        # Bound scan: rate-limit errors land at the end of short/failed sessions.
        return bool(_RATE_LIMIT_RE.search(text[-8000:]))

    def _sleep_before_retry(self, *, attempt: int, step_restart: bool = False) -> None:
        if self.backoff <= 0:
            return
        # Session rotate: attempt * backoff. Step restart: longer cool-down so we
        # do not immediately burn another max_attempts burst against a hot provider.
        multiplier = max(1, attempt)
        if step_restart:
            multiplier = max(multiplier, self.max_attempts) * 2
        time.sleep(self.backoff * multiplier)

    @staticmethod
    def _gate_recovery_class(event: dict[str, object]) -> str:
        blockers = [str(item).strip() for item in (event.get("blockers") or []) if str(item).strip()]
        if blockers and all(is_protocol_blocker_row(row) for row in blockers):
            return "protocol"
        if blockers and all(row.split("|", 1)[0].strip().lower().startswith("gate_repair:") for row in blockers):
            return "repair"
        return "product"

    def _gate_recovery_cycles(self, cursor) -> int:
        return sum(
            1
            for event in self.engine.store.events()
            if event.get("event") == "retry"
            and str(event.get("phase") or "") == cursor.phase
            and str(event.get("step_id") or "") == cursor.step_id
            and bool((event.get("details") or {}).get("gate_recovery_required"))
        )

    @staticmethod
    def _live_event(event: dict[str, object] | None, cursor, event_name: str) -> dict[str, object] | None:
        if not isinstance(event, dict) or str(event.get("event") or "") != event_name:
            return None
        for field in ("phase", "step_id", "epic_id", "session_id"):
            if str(event.get(field) or "") != str(getattr(cursor, field) or ""):
                return None
        return dict(event)

    @staticmethod
    def _state_changed(result: RuntimeResult | None, status: str, transition: Transition | None) -> SessionRun:
        return SessionRun(
            SessionOutcome.COMMITTED if status == "complete" else SessionOutcome.STATE_CHANGED,
            result,
            transition,
            "cursor advanced by another boundary",
            0 if status == "complete" else 1,
        )

    def _halt_for_terminal_bugfix_queue(
        self,
        cursor,
        *,
        result: RuntimeResult | None = None,
    ) -> SessionRun | None:
        if cursor.phase != "BUGFIX":
            return None
        needs_human, queue_reason = bugfix_queue_needs_human_state(
            self.engine.paths.project, cursor.role, cursor.epic_id
        )
        if not needs_human:
            return None
        rule = recovery_rule(RecoveryEvent.BUGFIX_NEEDS_HUMAN)
        if rule.action is not RecoveryAction.HALT_NEED_HUMAN:
            raise TransitionError("BUGFIX needs-human recovery route is not terminal")
        reason = f"NEED_HUMAN:{queue_reason}"
        details: dict[str, object] = {
            "code": RecoveryEvent.BUGFIX_NEEDS_HUMAN.value,
            "queue_reason": queue_reason,
            "action": rule.action.value,
        }
        if result is not None:
            details.update(self._details(result))
        transition = self.engine.halt(
            reason,
            expected_revision=cursor.revision,
            details=details,
            failure_category="runtime",
            failure_code=RecoveryEvent.BUGFIX_NEEDS_HUMAN.value,
        )
        if not transition.changed:
            return self._state_changed(result, transition.status.value, transition)
        return SessionRun(
            SessionOutcome.RUNTIME_FAILURE,
            result,
            transition,
            reason,
            1,
        )

    def run_step(self, prompt: str, *, model: str, project, session_id: str | None = None) -> SessionRun:
        cursor = self.engine.store.read()
        if cursor is None:
            raise TransitionError("cursor does not exist; run start first")
        if cursor.status.value == "complete":
            return SessionRun(SessionOutcome.COMMITTED, None, None, "already complete", 0)
        if cursor.status.value == "halted":
            return SessionRun(SessionOutcome.STATE_CHANGED, None, None, "cursor halted", 1)

        terminal_bugfix = self._halt_for_terminal_bugfix_queue(cursor)
        if terminal_bugfix is not None:
            return terminal_bugfix

        from .runtime_prune import prune_runtime

        prune_runtime(self.engine.paths)

        # Always bind the log to the live cursor session_id (never a frozen caller id).
        live_session = cursor.session_id
        if session_id and session_id != live_session:
            # Stale caller id is ignored; GATE_IDENTITY is cursor-owned.
            pass
        attempt_id = cursor.attempt + 1
        log_path = self.engine.store.session_log(
            f"{live_session}-{cursor.phase.lower()}-"
            f"{cursor.step_id.lower()}-attempt-{attempt_id}"
        )
        prompt_digest = input_hash(prompt)
        # Runtime state may live inside the project in tests, embedded runs,
        # or a local hub checkout.  It must not look like product progress.
        runtime_root = self.engine.paths.runtime
        filesystem_before = project_fingerprint(project, ignore_paths=(runtime_root,))
        result = self.runtime.run(prompt, model=model, project=project, log_path=log_path, timeout=self.timeout)
        filesystem_after = project_fingerprint(project, ignore_paths=(runtime_root,))
        updated = self.engine.store.read()
        if updated is None:
            raise TransitionError("cursor disappeared after session")
        if updated.revision != cursor.revision:
            # Mid-session boundary already rotated/restarted the step — outer cli
            # must rebuild prompt under the new GATE_IDENTITY.
            if updated.session_id != live_session:
                return SessionRun(
                    SessionOutcome.SESSION_ROTATED
                    if updated.status.value != "halted"
                    else SessionOutcome.STATE_CHANGED,
                    result,
                    None,
                    "session_rotated_by_boundary",
                    0 if updated.status.value != "halted" else 1,
                )
            return self._state_changed(result, updated.status.value, None)
        if result.interrupted or result.exit_code in (130, 143):
            transition = self.engine.halt(
                "user_interrupt",
                expected_revision=cursor.revision,
                details=self._details(result),
                failure_category="session",
                failure_code="user_interrupt",
            )
            if not transition.changed:
                return self._state_changed(result, transition.status.value, transition)
            return SessionRun(SessionOutcome.USER_INTERRUPT, result, transition, "user_interrupt", 130)

        latest_retry = self.engine.store.latest_event("retry")
        recovery_session = bool(
            latest_retry
            and str(latest_retry.get("session_id") or "") == cursor.session_id
            and str(latest_retry.get("previous_session_id") or "")
            and bool((latest_retry.get("details") or {}).get("gate_recovery_required"))
            and str(latest_retry.get("epic_id") or cursor.epic_id) == cursor.epic_id
            and str(latest_retry.get("step_id") or cursor.step_id) == cursor.step_id
        )

        if result.ok:
            # Machine close applies only to artifact-owned non-gate transitions.
            auto = self.engine.try_session_auto_finish(updated)
            if auto is not None and auto.changed:
                if auto.metadata.get("context_sync_required"):
                    return SessionRun(
                        SessionOutcome.STATE_CHANGED,
                        result,
                        auto,
                        "qa_pass_accepted_context_sync_required",
                        0,
                    )
                # QA→BUGFIX, BUGFIX→QA, CREATIVE→work must keep the outer run()
                # loop alive. COMMITTED is only for epic completion (DONE).
                if auto.status.value == "complete" or str(auto.phase or "") == "DONE":
                    return SessionRun(
                        SessionOutcome.COMMITTED,
                        result,
                        auto,
                        auto.reason or "session-auto-finish",
                        0,
                    )
                return SessionRun(
                    SessionOutcome.STATE_CHANGED,
                    result,
                    auto,
                    auto.reason or "session-auto-finish",
                    0,
                )

            # A worker can turn a queue into this terminal state during its own
            # session, so re-check after the runtime returns as well.
            terminal_bugfix = self._halt_for_terminal_bugfix_queue(updated, result=result)
            if terminal_bugfix is not None:
                return terminal_bugfix

            gate_failure = self.engine.latest_gate_failure(updated)
            managed_spawn_rejection = self._live_event(
                self.engine.store.latest_event("managed_child_spawn_rejected"),
                updated,
                "managed_child_spawn_rejected",
            )

            # Native collaboration calls can be denied after the runtime has
            # already entered a recovery session.  The child did not run and
            # therefore could not produce a verdict; this is a routing event,
            # not ``gate_recovery_incomplete``.  Carry the recovery handoff
            # into a fresh GATE_IDENTITY so the next prompt and child guard use
            # the required worker even though the rejection belongs to the
            # previous session.
            if recovery_session and managed_spawn_rejection is not None:
                recovery_cycles = self._gate_recovery_cycles(cursor)
                if recovery_cycles >= MAX_GATE_RECOVERY_CYCLES:
                    reason = "gate_recovery_exhausted:managed_child_spawn_rejected"
                    transition = self.engine.halt(
                        reason,
                        expected_revision=cursor.revision,
                        details={
                            "code": "gate_recovery_exhausted",
                            "trigger": "managed_child_spawn_rejected",
                            "managed_child_spawn_rejected": managed_spawn_rejection,
                            **self._details(result),
                        },
                        failure_category="gate",
                        failure_code="gate_recovery_exhausted",
                    )
                    return SessionRun(SessionOutcome.RUNTIME_FAILURE, result, transition, reason, 1)

                prior_details = dict((latest_retry or {}).get("details") or {})
                expected_agent = str(
                    managed_spawn_rejection.get("expected_agent_id")
                    or prior_details.get("recovery_agent")
                    or ""
                )
                prior_details.update(
                    {
                        "code": "managed_child_spawn_rejected",
                        "gate_recovery_required": True,
                        "trigger": "managed_child_spawn_rejected",
                        "recovery_agent": expected_agent,
                        "recovery_event": managed_spawn_rejection,
                        **self._details(result),
                    }
                )
                retry = self.engine.retry(
                    "gate_recovery_rearm:managed_child_spawn_rejected",
                    expected_revision=cursor.revision,
                    details=prior_details,
                )
                if not retry.changed:
                    return self._state_changed(result, retry.status.value, retry)
                self._sleep_before_retry(attempt=max(1, retry.attempt), step_restart=False)
                return SessionRun(
                    SessionOutcome.SESSION_ROTATED,
                    result,
                    retry,
                    "gate_recovery_rearm:managed_child_spawn_rejected",
                    0,
                )

            if gate_failure is None and recovery_session:
                recovered_failure = self.engine.latest_gate_recovery_failure(updated)
                if recovered_failure is not None and self._gate_recovery_class(recovered_failure) in {
                    "protocol",
                    "repair",
                }:
                    gate_failure = recovered_failure
            if gate_failure is not None:
                agent_id = str(gate_failure.get("agent_id") or "verifier")
                verdict = str(gate_failure.get("verdict") or "FAIL")
                recovery_class = self._gate_recovery_class(gate_failure)
                if recovery_session and recovery_class == "product":
                    reason = f"gate_recovery_exhausted:{agent_id}:{verdict}"
                    transition = self.engine.halt(
                        reason,
                        expected_revision=cursor.revision,
                        details={
                            "code": "gate_recovery_exhausted",
                            "trigger": "accepted_gate_failure_after_recovery",
                            "gate_failure": gate_failure,
                            **self._details(result),
                        },
                        failure_category="gate",
                        failure_code="gate_recovery_exhausted",
                    )
                    return SessionRun(
                        SessionOutcome.RUNTIME_FAILURE,
                        result,
                        transition,
                        reason,
                        1,
                    )
                recovery_cycles = self._gate_recovery_cycles(cursor)
                if recovery_session and recovery_class in {"protocol", "repair"} and recovery_cycles >= MAX_GATE_RECOVERY_CYCLES - 1:
                    restarted = self.engine.restart_step(
                        f"gate_recovery_cycles_exhausted:{recovery_class}:{agent_id}:{verdict}",
                        expected_revision=cursor.revision,
                        details={
                            "code": "gate_recovery_cycles_exhausted",
                            "trigger": "accepted_gate_failure_after_recovery",
                            "recovery_class": recovery_class,
                            "gate_failure": gate_failure,
                            **self._details(result),
                        },
                    )
                    if not restarted.changed:
                        return self._state_changed(result, restarted.status.value, restarted)
                    if restarted.status.value == "halted":
                        return SessionRun(SessionOutcome.RUNTIME_FAILURE, result, restarted, restarted.reason, 1)
                    self._sleep_before_retry(attempt=max(1, restarted.attempt), step_restart=True)
                    return SessionRun(
                        SessionOutcome.STEP_RESTARTED,
                        result,
                        restarted,
                        restarted.reason or "step_restarted",
                        0,
                    )
                recovery_reason = f"gate_recovery_required:{recovery_class}:{agent_id}:{verdict}"
                fingerprint = operation_fingerprint(
                    f"{cursor.phase}:{cursor.step_id}:gate_recovery",
                    prompt_digest,
                    "gate_recovery",
                )
                progress_count = no_progress_count(
                    self.engine.store.events(), fingerprint, filesystem_before
                ) + 1
                if progress_count >= MAX_NO_PROGRESS_REPEATS:
                    halt_reason = f"NEED_HUMAN:no_progress:{fingerprint}"
                    transition = self.engine.halt(
                        halt_reason,
                        expected_revision=cursor.revision,
                        details={
                            "code": "no_progress",
                            "failure_fingerprint": fingerprint,
                            "input_hash": prompt_digest,
                            "filesystem_before": filesystem_before,
                            "filesystem_after": filesystem_after,
                            "no_progress_count": progress_count,
                            "operation": "gate_recovery",
                        },
                        failure_category="workflow",
                        failure_code="no_progress",
                    )
                    return SessionRun(SessionOutcome.RUNTIME_FAILURE, result, transition, halt_reason, 1)
                retry = self.engine.retry(
                    recovery_reason,
                    expected_revision=cursor.revision,
                    details={
                        "code": "gate_recovery_required",
                        "gate_recovery_required": True,
                        "trigger": "accepted_gate_failure",
                        "recovery_class": recovery_class,
                        "recovery_agent": (
                            agent_id if recovery_class == "protocol" else "gate-repair"
                        ),
                        "recovery_event": gate_failure,
                        "gate_failure": gate_failure,
                        "failure_fingerprint": fingerprint,
                        "input_hash": prompt_digest,
                        "filesystem_before": filesystem_before,
                        "filesystem_after": filesystem_after,
                        "no_progress_count": progress_count,
                        "failure_category": "workflow",
                        **self._details(result),
                    },
                )
                if not retry.changed:
                    return self._state_changed(result, retry.status.value, retry)
                self._sleep_before_retry(attempt=max(1, retry.attempt), step_restart=False)
                return SessionRun(
                    SessionOutcome.SESSION_ROTATED,
                    result,
                    retry,
                    recovery_reason,
                    0,
                )

            if recovery_session:
                recovery_cycles = self._gate_recovery_cycles(cursor)
                details = dict((latest_retry or {}).get("details") or {})
                details.update(
                    {
                        "code": "gate_recovery_incomplete",
                        "gate_recovery_required": True,
                        "trigger": "recovery_session_exited_without_boundary",
                        **self._details(result),
                    }
                )
                if recovery_cycles >= MAX_GATE_RECOVERY_CYCLES:
                    transition = self.engine.restart_step(
                        "gate_recovery_cycles_exhausted:no_new_gate_verdict",
                        expected_revision=cursor.revision,
                        details=details,
                    )
                    if not transition.changed:
                        return self._state_changed(result, transition.status.value, transition)
                    if transition.status.value == "halted":
                        return SessionRun(
                            SessionOutcome.RUNTIME_FAILURE,
                            result,
                            transition,
                            transition.reason,
                            1,
                        )
                    self._sleep_before_retry(attempt=max(1, transition.attempt), step_restart=True)
                    return SessionRun(
                        SessionOutcome.STEP_RESTARTED,
                        result,
                        transition,
                        transition.reason or "step_restarted",
                        0,
                    )

                reason = "gate_recovery_rearm:no_new_gate_verdict"
                transition = self.engine.retry(
                    reason,
                    expected_revision=cursor.revision,
                    details=details,
                )
                if not transition.changed:
                    return self._state_changed(result, transition.status.value, transition)
                self._sleep_before_retry(attempt=max(1, transition.attempt), step_restart=False)
                return SessionRun(
                    SessionOutcome.SESSION_ROTATED,
                    result,
                    transition,
                    reason,
                    0,
                )
            # BUGFIX canon: one session must close the whole queue. Partial exit
            # with open items is finish_not_committed (retry same session), not
            # PROGRESS_CONTINUE / next-item re-arm.
            outcome = SessionOutcome.FINISH_NOT_COMMITTED
            reason = "finish_not_committed"
            code = "finish_not_committed"
            if updated.phase == "DECOMPOSE":
                from .index import decompose_yaml_problems

                problems = decompose_yaml_problems(
                    self.engine.paths.project, updated.role, updated.epic_id
                )
                if problems:
                    reason = "finish_not_committed: " + "; ".join(problems[:5])
                    code = "decompose_tree_invalid"
                else:
                    reason = (
                        "finish_not_committed: accepted gate outcome=pass from verify-decompose was NOT accepted. "
                        "Do NOT restart DECOMPOSE product work. Respawn ONLY agent_type=verify-decompose "
                        "with a clean loop-result/v1 fence (no reason/evidence/extra keys). "
                        "FORBIDDEN claim DECOMPOSE done"
                    )
            elif updated.phase == "QA":
                qa_product_failure = self.engine.store.latest_event(
                    "qa_product_failure_required"
                )
                if (
                    qa_product_failure is not None
                    and str(qa_product_failure.get("session_id") or "") == cursor.session_id
                    and str(qa_product_failure.get("epic_id") or "") == updated.epic_id
                    and str(qa_product_failure.get("step_id") or "") == updated.step_id
                ):
                    product_reason = str(
                        qa_product_failure.get("reason") or "QA evidence failed"
                    )
                    reason = (
                        "finish_not_committed: verify-qa PASS was NOT accepted "
                        f"because of a real QA/product failure ({product_reason}). "
                        "Write qa_result=fail, open the concrete bugfix queue item, then call "
                        "finish --step QA once. Do NOT gate-repair or re-run verify-qa."
                    )
                    code = "qa_product_failure_required"
                else:
                    qa_repair = self.engine.store.latest_event("qa_gate_repair_required")
                    if (
                        qa_repair is not None
                        and str(qa_repair.get("epic_id") or "") == updated.epic_id
                        and str(qa_repair.get("step_id") or "") == updated.step_id
                        and not self.engine.qa_context_sync_pending(updated)
                    ):
                        repair_reason = str(qa_repair.get("reason") or "qa_gate_repair_required")
                        if repair_reason == "qa_new_artifact_required":
                            reason = (
                                "finish_not_committed: accepted gate outcome=pass from verify-qa was NOT accepted "
                                "(qa_new_artifact_required). Do NOT restart QA suites from scratch and do NOT "
                                "spawn context-sync. Write a NEW qa-*.yaml (different path from BUGFIX baseline), "
                                "then respawn ONLY agent_type=verify-qa. FORBIDDEN claim QA done"
                            )
                            code = "qa_new_artifact_required"
                        else:
                            reason = (
                                f"finish_not_committed: accepted gate outcome=pass from verify-qa was NOT accepted "
                                f"({repair_reason}). Do NOT spawn context-sync. Spawn gate-repair then "
                                "respawn verify-qa. FORBIDDEN claim QA done"
                            )
                            code = "qa_gate_repair_required"
                    elif self.engine.qa_context_sync_pending(updated):
                        sync_reject = self.engine.store.latest_event("context_sync_rejected")
                        if (
                            sync_reject is not None
                            and str(sync_reject.get("session_id") or "") == updated.session_id
                            and str(sync_reject.get("step_id") or "") == updated.step_id
                        ):
                            reason = (
                                "finish_not_committed: context-sync handoff was REJECTED. "
                                "accepted gate outcome=pass from verify-qa is already accepted — do NOT restart QA. "
                                "Respawn ONLY agent_type=context-sync with a clean loop-result/v1 fence. "
                                "FORBIDDEN claim QA done; FORBIDDEN spawn verify-qa"
                            )
                            code = "context_sync_rejected"
        elif result.timed_out or result.hung:
            outcome = SessionOutcome.TIMEOUT
            if result.idle_timed_out:
                reason = "session_idle_timeout"
                code = "session_idle_timeout"
            else:
                reason = "session_timeout"
                code = "session_timeout"
        else:
            outcome = SessionOutcome.RUNTIME_FAILURE
            reason = f"runtime_exit_{result.exit_code}"
            code = "runtime_exit"
        if recovery_session:
            reason = f"gate_recovery_failed:{reason}"
            transition = self.engine.halt(
                reason,
                expected_revision=cursor.revision,
                details={
                    "code": "gate_recovery_failed",
                    "trigger": "recovery_session_runtime_failure",
                    **self._details(result),
                },
                failure_category="gate",
                failure_code="gate_recovery_failed",
            )
            return SessionRun(
                SessionOutcome.RUNTIME_FAILURE,
                result,
                transition,
                reason,
                1,
            )
        if result.message:
            reason = f"{reason}: {result.message}"

        # Provider quota is not fixed by minting new sessions — halt fail-closed.
        if outcome != SessionOutcome.FINISH_NOT_COMMITTED and self._is_rate_limited(result):
            halt_reason = f"provider_rate_limited:{code}:{reason}"
            transition = self.engine.halt(
                halt_reason,
                expected_revision=cursor.revision,
                details={"code": "provider_rate_limited", "trigger": "rate_limit", **self._details(result)},
                failure_category="session",
                failure_code="provider_rate_limited",
            )
            if not transition.changed:
                return self._state_changed(result, transition.status.value, transition)
            return SessionRun(
                SessionOutcome.RUNTIME_FAILURE,
                result,
                transition,
                halt_reason,
                1,
            )

        # Soft retry = new session_id + return to outer cli (new process + new prompt).
        # Never re-invoke runtime under the same GATE_IDENTITY in this call.
        fingerprint = operation_fingerprint(
            f"{cursor.phase}:{cursor.step_id}",
            prompt_digest,
            code,
        )
        # Rejected context-sync often writes sync-*.md. That changes the project
        # fingerprint and resets no_progress, so the same QA protocol spiral can
        # burn forever. For these codes, ignore filesystem noise.
        qa_protocol_spiral = updated.phase == "QA" and code in {
            "qa_new_artifact_required",
            "qa_gate_repair_required",
            "context_sync_rejected",
            "qa_product_failure_required",
        } and (
            code == "context_sync_rejected"
            or not self.engine.qa_context_sync_pending(updated)
        )
        fs_before = "qa_protocol_spiral" if qa_protocol_spiral else filesystem_before
        fs_after = "qa_protocol_spiral" if qa_protocol_spiral else filesystem_after
        progress_count = no_progress_count(
            self.engine.store.events(), fingerprint, fs_before
        ) + 1
        retry_details = {
            "code": code,
            "failure_category": failure_category(code),
            "failure_fingerprint": fingerprint,
            "input_hash": prompt_digest,
            "filesystem_before": fs_before,
            "filesystem_after": fs_after,
            "no_progress_count": progress_count,
            **self._details(result),
        }
        if qa_protocol_spiral:
            retry_details["gate_recovery_required"] = True
            retry_details["qa_protocol_spiral"] = True
            if code == "qa_product_failure_required":
                recovery_event = self.engine.store.latest_event("qa_product_failure_required")
            elif code == "context_sync_rejected":
                recovery_event = self.engine.store.latest_event("context_sync_rejected")
            else:
                recovery_event = self.engine.latest_qa_gate_repair(updated)
            if code == "qa_gate_repair_required":
                repair = self._live_event(
                    self.engine.store.latest_event("repair_recorded"),
                    updated,
                    "repair_recorded",
                )
                if repair and repair.get("agent_id") == "gate-repair" and repair.get("status") == "done":
                    recovery_event = repair
            if recovery_event is not None:
                retry_details["recovery_event"] = recovery_event
                if code == "context_sync_rejected":
                    retry_details["recovery_agent"] = "context-sync"
                elif code != "qa_product_failure_required":
                    retry_details["recovery_agent"] = (
                        "verify-qa"
                        if code == "qa_new_artifact_required" or recovery_event.get("event") == "repair_recorded"
                        else "gate-repair"
                    )
        if progress_count >= MAX_NO_PROGRESS_REPEATS:
            halt_reason = (
                f"NEED_HUMAN:qa_protocol_spiral:{code}"
                if qa_protocol_spiral
                else f"NEED_HUMAN:no_progress:{fingerprint}"
            )
            transition = self.engine.halt(
                halt_reason,
                expected_revision=cursor.revision,
                details=retry_details,
                failure_category=failure_category(code),
                failure_code="qa_protocol_spiral" if qa_protocol_spiral else "no_progress",
            )
            return SessionRun(SessionOutcome.RUNTIME_FAILURE, result, transition, halt_reason, 1)
        retry = self.engine.retry(
            reason,
            expected_revision=cursor.revision,
            details=retry_details,
        )
        if not retry.changed:
            return self._state_changed(result, retry.status.value, retry)
        if retry.attempt >= self.max_attempts:
            restarted = self.engine.restart_step(
                f"session_attempts_exhausted:{code}:{reason}",
                expected_revision=retry.revision,
                details={"code": code, "trigger": "session_attempts_exhausted", **self._details(result)},
            )
            if not restarted.changed:
                return self._state_changed(result, restarted.status.value, restarted)
            if restarted.status.value == "halted":
                return SessionRun(outcome, result, restarted, restarted.reason, 1)
            self._sleep_before_retry(attempt=max(1, retry.attempt), step_restart=True)
            return SessionRun(
                SessionOutcome.STEP_RESTARTED,
                result,
                restarted,
                restarted.reason or "step_restarted",
                0,
            )
        self._sleep_before_retry(attempt=max(1, retry.attempt), step_restart=False)
        return SessionRun(
            SessionOutcome.SESSION_ROTATED,
            result,
            retry,
            f"session_rotated:{reason}",
            0,
        )


__all__ = ["SessionOutcome", "SessionRun", "SessionSupervisor"]
