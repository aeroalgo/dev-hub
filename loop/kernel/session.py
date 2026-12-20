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

    GATE CLOSE continues under the same identity until a kernel transition.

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

    @staticmethod
    def _live_event(event: dict[str, object] | None, cursor, event_name: str) -> dict[str, object] | None:
        if not isinstance(event, dict) or str(event.get("event") or "") != event_name:
            return None
        for field in ("phase", "step_id", "epic_id", "session_id"):
            if str(event.get(field) or "") != str(getattr(cursor, field) or ""):
                return None
        return dict(event)


    def _qa_gate_close_run(
        self,
        cursor,
        updated,
        *,
        result: RuntimeResult,
        prompt_digest: str,
        filesystem_before: str,
        filesystem_after: str,
    ) -> SessionRun | None:
        """Continue QA handoff in the same step life.

        Product QA lanes must not restart when verify-qa PASS was rejected for a
        handoff/evidence mismatch, or when context-sync was rejected after PASS.
        """
        if updated.phase != "QA":
            return None
        if self.engine.qa_context_sync_pending(updated):
            sync_reject = self._live_event(
                self.engine.store.latest_event("context_sync_rejected"),
                updated,
                "context_sync_rejected",
            )
            if sync_reject is not None:
                return self._continue_qa_gate_close(
                    cursor,
                    updated,
                    result=result,
                    prompt_digest=prompt_digest,
                    filesystem_before=filesystem_before,
                    filesystem_after=filesystem_after,
                    code="context_sync_rejected",
                    reason=(
                        "gate_close_continue:context_sync_rejected — "
                        "accepted verify-qa PASS stands; respawn ONLY "
                        "agent_type=context-sync. Do NOT restart QA lanes."
                    ),
                    recovery_agent="context-sync",
                    recovery_event=sync_reject,
                )
            return None

        qa_repair = self.engine.latest_qa_gate_repair(updated)
        if qa_repair is None:
            return None
        event_name = str(qa_repair.get("event") or "")
        if event_name == "qa_product_failure_required":
            return None
        if event_name != "qa_gate_repair_required":
            return None

        repair_reason = str(qa_repair.get("reason") or "qa_gate_repair_required")
        done_repair = self._live_event(
            self.engine.store.latest_event("repair_recorded"),
            updated,
            "repair_recorded",
        )
        if (
            done_repair is not None
            and str(done_repair.get("agent_id") or "") == "gate-repair"
            and str(done_repair.get("status") or "").lower() == "done"
            and repair_reason != "qa_new_artifact_required"
        ):
            return self._continue_qa_gate_close(
                cursor,
                updated,
                result=result,
                prompt_digest=prompt_digest,
                filesystem_before=filesystem_before,
                filesystem_after=filesystem_after,
                code="qa_gate_repair_required",
                reason=(
                    f"gate_close_continue:qa_repaired_reverify ({repair_reason}) — "
                    "repair_recorded=done; respawn ONLY agent_type=verify-qa. "
                    "Do NOT restart QA product lanes."
                ),
                recovery_agent="verify-qa",
                recovery_event=done_repair,
            )

        if repair_reason == "qa_new_artifact_required":
            return self._continue_qa_gate_close(
                cursor,
                updated,
                result=result,
                prompt_digest=prompt_digest,
                filesystem_before=filesystem_before,
                filesystem_after=filesystem_after,
                code="qa_new_artifact_required",
                reason=(
                    "gate_close_continue:qa_new_artifact_required — write a NEW "
                    "qa-*.yaml (not the BUGFIX baseline path), then respawn ONLY "
                    "agent_type=verify-qa. Do NOT restart suites from scratch; "
                    "FORBIDDEN spawn context-sync."
                ),
                recovery_agent="verify-qa",
                recovery_event=qa_repair,
            )

        return self._continue_qa_gate_close(
            cursor,
            updated,
            result=result,
            prompt_digest=prompt_digest,
            filesystem_before=filesystem_before,
            filesystem_after=filesystem_after,
            code="qa_gate_repair_required",
            reason=(
                f"gate_close_continue:qa_gate_repair_required ({repair_reason}) — "
                "spawn ONLY agent_type=gate-repair, then respawn verify-qa. "
                "Do NOT restart QA product lanes; FORBIDDEN claim QA done."
            ),
            recovery_agent="gate-repair",
            recovery_event=qa_repair,
        )

    def _continue_qa_gate_close(
        self,
        cursor,
        updated,
        *,
        result: RuntimeResult,
        prompt_digest: str,
        filesystem_before: str,
        filesystem_after: str,
        code: str,
        reason: str,
        recovery_agent: str,
        recovery_event: dict[str, object],
    ) -> SessionRun:
        fingerprint = operation_fingerprint(
            f"{cursor.phase}:{cursor.step_id}",
            prompt_digest,
            code,
        )
        progress_count = no_progress_count(
            self.engine.store.events(), fingerprint, filesystem_before
        ) + 1 if filesystem_before == filesystem_after else 0
        retry_details = {
            "code": code,
            "failure_category": failure_category(code),
            "failure_fingerprint": fingerprint,
            "input_hash": prompt_digest,
            "filesystem_before": filesystem_before,
            "filesystem_after": filesystem_after,
            "no_progress_count": progress_count,
            "gate_close_continue": True,
            "qa_protocol_spiral": True,
            "recovery_agent": recovery_agent,
            "recovery_event": recovery_event,
            **self._details(result),
        }
        if progress_count >= MAX_NO_PROGRESS_REPEATS:
            halt_reason = f"NEED_HUMAN:qa_protocol_spiral:{code}"
            transition = self.engine.halt(
                halt_reason,
                expected_revision=cursor.revision,
                details=retry_details,
                failure_category=failure_category(code),
                failure_code="qa_protocol_spiral",
            )
            return SessionRun(
                SessionOutcome.RUNTIME_FAILURE,
                result,
                transition,
                halt_reason,
                1,
            )
        retry = self.engine.retry(
            reason,
            expected_revision=cursor.revision,
            details=retry_details,
        )
        if not retry.changed:
            return self._state_changed(result, retry.status.value, retry)
        self._sleep_before_retry(attempt=max(1, retry.attempt), step_restart=False)
        return SessionRun(
            SessionOutcome.SESSION_ROTATED,
            result,
            retry,
            reason,
            0,
        )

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
            and bool((latest_retry.get("details") or {}).get("gate_close_continue"))
            and str(latest_retry.get("epic_id") or cursor.epic_id) == cursor.epic_id
            and str(latest_retry.get("step_id") or cursor.step_id) == cursor.step_id
        )

        # One GATE CLOSE life: verify → PASS | FAIL | DENY.
        # Outstanding FAIL owns the route. Spawn DENY continues only when no FAIL.
        gate_failure_now = self.engine.latest_gate_failure(updated)
        if recovery_session and gate_failure_now == (latest_retry.get("details") or {}).get("gate_failure"):
            gate_failure_now = None
        managed_spawn_rejection = None
        if gate_failure_now is None:
            managed_spawn_rejection = self._live_event(
                self.engine.store.latest_event("managed_child_spawn_rejected"),
                updated,
                "managed_child_spawn_rejected",
            )
            if recovery_session and managed_spawn_rejection is not None:
                events = self.engine.store.events()
                if next(
                    (event == latest_retry for event in reversed(events)
                     if event == latest_retry or event == managed_spawn_rejection),
                    False,
                ):
                    managed_spawn_rejection = None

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

            gate_failure = gate_failure_now

            if gate_failure is None and managed_spawn_rejection is not None:
                expected_agent = str(
                    managed_spawn_rejection.get("expected_agent_id")
                    or self.engine._required_gate_agent(updated.phase)
                    or ""
                )
                prior = dict((latest_retry or {}).get("details") or {})
                reason = "gate_close_continue:spawn_denied"
                carried_failure = prior.get("gate_failure")
                retry = self.engine.retry(
                    reason,
                    expected_revision=cursor.revision,
                    details={
                        "code": "spawn_denied",
                        "gate_close_continue": True,
                        "trigger": "managed_child_spawn_rejected",
                        "recovery_agent": expected_agent,
                        "recovery_event": managed_spawn_rejection,
                        **(
                            {"gate_failure": carried_failure}
                            if isinstance(carried_failure, dict)
                            else {}
                        ),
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
                    reason,
                    0,
                )

            repair_rejected = self._live_event(
                self.engine.store.latest_event("repair_result_rejected"),
                updated,
                "repair_result_rejected",
            )
            if recovery_session and repair_rejected is not None:
                prior_details = dict((latest_retry or {}).get("details") or {})
                recovery_details = {
                    **prior_details,
                    "code": "gate_close_continue",
                    "gate_close_continue": True,
                    "trigger": "repair_result_rejected",
                    "recovery_class": "repair",
                    "recovery_agent": "gate-repair",
                    "recovery_event": repair_rejected,
                    **self._details(result),
                }
                retry = self.engine.retry(
                    "gate_close_continue:repair_result_rejected",
                    expected_revision=cursor.revision,
                    details=recovery_details,
                )
                if not retry.changed:
                    return self._state_changed(result, retry.status.value, retry)
                self._sleep_before_retry(
                    attempt=max(1, retry.attempt), step_restart=False
                )
                return SessionRun(
                    SessionOutcome.SESSION_ROTATED,
                    result,
                    retry,
                    "gate_close_continue:repair_result_rejected",
                    0,
                )

            live_repair = self._live_event(
                self.engine.store.latest_event("repair_recorded"),
                updated,
                "repair_recorded",
            )
            if live_repair is not None and str(live_repair.get("agent_id") or "") == "gate-repair":
                from .recovery import resolve_recovery_route

                repair_route = resolve_recovery_route(self.engine, updated)
                expected_verifier = self.engine._required_gate_agent(updated.phase)
                repair_status = str(live_repair.get("status") or "").lower()
                repair_remaining = [
                    str(item).strip()
                    for item in (live_repair.get("remaining_blockers") or [])
                    if str(item).strip()
                ]
                if (
                    repair_route is not None
                    and repair_route.event_name == "repair_recorded"
                    and repair_route.agent_id == expected_verifier
                    and repair_status in {"done", "partial"}
                    and not repair_remaining
                ):
                    prior_details = dict((latest_retry or {}).get("details") or {})
                    gate_failure = gate_failure or prior_details.get("gate_failure")
                    recovery_details = {
                        **prior_details,
                        "code": "gate_close_continue",
                        "gate_close_continue": True,
                        "trigger": "repair_recorded_reverify",
                        "recovery_class": "repair",
                        "recovery_agent": expected_verifier,
                        "recovery_event": live_repair,
                        **({"gate_failure": gate_failure} if isinstance(gate_failure, dict) else {}),
                        **self._details(result),
                    }
                    reason = "gate_close_continue:repair_completed_reverify"
                    retry = self.engine.retry(
                        reason,
                        expected_revision=cursor.revision,
                        details=recovery_details,
                    )
                    if not retry.changed:
                        return self._state_changed(result, retry.status.value, retry)
                    self._sleep_before_retry(attempt=max(1, retry.attempt), step_restart=False)
                    return SessionRun(
                        SessionOutcome.SESSION_ROTATED,
                        result,
                        retry,
                        reason,
                        0,
                    )

            if gate_failure is not None:
                from .step_blockers import (
                    collect_open_step_blockers,
                    step_open_blockers_event,
                )

                agent_id = str(gate_failure.get("agent_id") or "verifier")
                verdict = str(gate_failure.get("verdict") or "FAIL")
                recovery_class = self._gate_recovery_class(gate_failure)
                recovery_reason = f"gate_close_continue:{recovery_class}:{agent_id}:{verdict}"
                fingerprint = operation_fingerprint(
                    f"{cursor.phase}:{cursor.step_id}:gate_recovery",
                    input_hash(f"{prompt_digest}:{gate_failure.get('blockers')!r}"),
                    "gate_recovery",
                )
                progress_count = no_progress_count(
                    self.engine.store.events(), fingerprint, filesystem_before
                ) + 1 if filesystem_before == filesystem_after else 0
                open_blockers = collect_open_step_blockers(
                    project=self.engine.paths.project,
                    role=updated.role,
                    epic_id=updated.epic_id,
                    step_id=updated.step_id,
                    phase=updated.phase,
                    events=self.engine.store.events(),
                    kind=str(getattr(updated, "kind", None) or "feature"),
                    extra=[
                        str(row).strip()
                        for row in (gate_failure.get("blockers") or [])
                        if str(row).strip()
                    ],
                )
                if open_blockers:
                    self.engine.record_event(
                        step_open_blockers_event(
                            epic_id=updated.epic_id,
                            step_id=updated.step_id,
                            phase=updated.phase,
                            session_id=updated.session_id,
                            blockers=open_blockers,
                            source="accepted_gate_failure",
                        )
                    )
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
                            "open_blockers": open_blockers,
                        },
                        failure_category="workflow",
                        failure_code="no_progress",
                    )
                    return SessionRun(SessionOutcome.RUNTIME_FAILURE, result, transition, halt_reason, 1)
                retry = self.engine.retry(
                    recovery_reason,
                    expected_revision=cursor.revision,
                    details={
                        "code": "gate_close_continue",
                        "gate_close_continue": True,
                        "trigger": "accepted_gate_failure",
                        "recovery_class": recovery_class,
                        "recovery_agent": agent_id,
                        "recovery_event": gate_failure,
                        "gate_failure": gate_failure,
                        "open_blockers": open_blockers,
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
                details = dict((latest_retry or {}).get("details") or {})
                fingerprint = operation_fingerprint(
                    f"{cursor.phase}:{cursor.step_id}:gate_close",
                    prompt_digest,
                    "no_new_gate_verdict",
                )
                progress_count = no_progress_count(
                    self.engine.store.events(), fingerprint, filesystem_before
                ) + 1 if filesystem_before == filesystem_after else 0
                details.update(
                    {
                        "code": "gate_recovery_incomplete",
                        "gate_close_continue": True,
                        "trigger": "recovery_session_exited_without_boundary",
                        "failure_fingerprint": fingerprint,
                        "filesystem_before": filesystem_before,
                        "filesystem_after": filesystem_after,
                        "no_progress_count": progress_count,
                        **self._details(result),
                    }
                )
                if progress_count >= MAX_NO_PROGRESS_REPEATS:
                    reason = f"NEED_HUMAN:no_progress:{fingerprint}"
                    transition = self.engine.halt(
                        reason,
                        expected_revision=cursor.revision,
                        details=details,
                        failure_category="workflow",
                        failure_code="no_progress",
                    )
                    return SessionRun(SessionOutcome.RUNTIME_FAILURE, result, transition, reason, 1)
                reason = "gate_close_continue:no_new_gate_verdict"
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

            # Incomplete repair is still an open recovery route. Parent exit must
            # continue that route — never fall through to finish_not_committed and
            # restart product QA/IMPLEMENT work (loop-boundary-model §6).
            incomplete_repair = self._live_event(
                self.engine.store.latest_event("repair_recorded"),
                updated,
                "repair_recorded",
            )
            repair_rejected = self._live_event(
                self.engine.store.latest_event("repair_result_rejected"),
                updated,
                "repair_result_rejected",
            )
            if (
                incomplete_repair is not None
                and str(incomplete_repair.get("agent_id") or "") == "gate-repair"
            ):
                from .recovery import route_for_repair_recorded

                repair_route = route_for_repair_recorded(
                    self.engine, updated, incomplete_repair
                )
                status = str(incomplete_repair.get("status") or "").lower()
                remaining = [
                    str(item).strip()
                    for item in (incomplete_repair.get("remaining_blockers") or [])
                    if str(item).strip()
                ]
                prompt_incomplete = any(
                    item.lower().startswith("prompt_incomplete") for item in remaining
                )
                if repair_route is not None and (
                    status in {"fail", "partial"} or prompt_incomplete or remaining
                ):
                    continue_reason = (
                        "gate_close_continue:repair_prompt_incomplete"
                        if prompt_incomplete
                        else "gate_close_continue:repair_remaining_blockers"
                    )
                    retry = self.engine.retry(
                        continue_reason,
                        expected_revision=cursor.revision,
                        details={
                            "code": "gate_close_continue",
                            "gate_close_continue": True,
                            "trigger": "incomplete_repair_recorded",
                            "recovery_class": "repair",
                            "recovery_agent": repair_route.agent_id,
                            "recovery_event": incomplete_repair,
                            **self._details(result),
                        },
                    )
                    if not retry.changed:
                        return self._state_changed(result, retry.status.value, retry)
                    self._sleep_before_retry(
                        attempt=max(1, retry.attempt), step_restart=False
                    )
                    return SessionRun(
                        SessionOutcome.SESSION_ROTATED,
                        result,
                        retry,
                        continue_reason,
                        0,
                    )
            if repair_rejected is not None:
                continue_reason = "gate_close_continue:repair_result_rejected"
                retry = self.engine.retry(
                    continue_reason,
                    expected_revision=cursor.revision,
                    details={
                        "code": "gate_close_continue",
                        "gate_close_continue": True,
                        "trigger": "repair_result_rejected",
                        "recovery_class": "repair",
                        "recovery_agent": "gate-repair",
                        "recovery_event": repair_rejected,
                        **self._details(result),
                    },
                )
                if not retry.changed:
                    return self._state_changed(result, retry.status.value, retry)
                self._sleep_before_retry(
                    attempt=max(1, retry.attempt), step_restart=False
                )
                return SessionRun(
                    SessionOutcome.SESSION_ROTATED,
                    result,
                    retry,
                    continue_reason,
                    0,
                )

            # QA handoff/repair routes must continue — never fall through to
            # a generic finish_not_committed that looks like a product QA restart.
            if updated.phase == "QA":
                qa_continue = self._qa_gate_close_run(
                    cursor,
                    updated,
                    result=result,
                    prompt_digest=prompt_digest,
                    filesystem_before=filesystem_before,
                    filesystem_after=filesystem_after,
                )
                if qa_continue is not None:
                    return qa_continue

            # GATE CLOSE work phases: parent exit without an accepted transition is
            # still the same step life. Fix concrete blockers (product + env
            # bootstrap), then spawn the required verifier. Diary blockers /
            # prose-only exit must NOT become finish_not_committed → exhaust →
            # STEP_RESTART (loop-boundary-model §6 GATE CLOSE CONTRACT).
            required_gate = self.engine._required_gate_agent(updated.phase)
            if required_gate and updated.phase != "BUGFIX":
                from .step_blockers import (
                    collect_open_step_blockers,
                    render_open_blockers_block,
                    step_open_blockers_event,
                )

                fingerprint = operation_fingerprint(
                    f"{cursor.phase}:{cursor.step_id}:gate_close",
                    prompt_digest,
                    "phase_incomplete_without_gate",
                )
                progress_count = (
                    no_progress_count(
                        self.engine.store.events(), fingerprint, filesystem_before
                    )
                    + 1
                    if filesystem_before == filesystem_after
                    else 0
                )
                open_blockers = collect_open_step_blockers(
                    project=self.engine.paths.project,
                    role=updated.role,
                    epic_id=updated.epic_id,
                    step_id=updated.step_id,
                    phase=updated.phase,
                    events=self.engine.store.events(),
                    kind=str(getattr(updated, "kind", None) or "feature"),
                )
                if open_blockers:
                    self.engine.record_event(
                        step_open_blockers_event(
                            epic_id=updated.epic_id,
                            step_id=updated.step_id,
                            phase=updated.phase,
                            session_id=updated.session_id,
                            blockers=open_blockers,
                            source="phase_incomplete_without_gate",
                        )
                    )
                detail = ""
                if updated.phase == "DECOMPOSE":
                    from .index import decompose_yaml_problems

                    problems = decompose_yaml_problems(
                        self.engine.paths.project, updated.role, updated.epic_id
                    )
                    if problems:
                        detail = " Tree problems: " + "; ".join(problems[:5]) + "."
                        open_blockers = collect_open_step_blockers(
                            project=self.engine.paths.project,
                            role=updated.role,
                            epic_id=updated.epic_id,
                            step_id=updated.step_id,
                            phase=updated.phase,
                            events=self.engine.store.events(),
                            kind=str(getattr(updated, "kind", None) or "feature"),
                            extra=[f"decompose_tree:{item}" for item in problems[:8]],
                        )
                        self.engine.record_event(
                            step_open_blockers_event(
                                epic_id=updated.epic_id,
                                step_id=updated.step_id,
                                phase=updated.phase,
                                session_id=updated.session_id,
                                blockers=open_blockers,
                                source="decompose_tree_invalid",
                            )
                        )
                    else:
                        detail = (
                            " Accepted verify-decompose PASS was NOT accepted — "
                            "respawn only agent_type=verify-decompose with a clean "
                            "loop-result/v1 fence."
                        )
                elif updated.phase == "QA":
                    qa_product_failure = self.engine.store.latest_event(
                        "qa_product_failure_required"
                    )
                    if (
                        qa_product_failure is not None
                        and str(qa_product_failure.get("session_id") or "")
                        == cursor.session_id
                        and str(qa_product_failure.get("epic_id") or "")
                        == updated.epic_id
                        and str(qa_product_failure.get("step_id") or "")
                        == updated.step_id
                    ):
                        product_reason = str(
                            qa_product_failure.get("reason") or "QA evidence failed"
                        )
                        reason = (
                            "gate_close_continue:qa_product_failure_required — "
                            f"verify-qa PASS was NOT accepted ({product_reason}). "
                            "Write qa_result=fail, open the concrete bugfix queue, "
                            "then finish --step QA once. Do NOT gate-repair or re-run "
                            "verify-qa."
                        )
                        details = {
                            "code": "qa_product_failure_required",
                            "gate_close_continue": True,
                            "trigger": "qa_product_failure_required",
                            "qa_protocol_spiral": True,
                            "failure_fingerprint": fingerprint,
                            "filesystem_before": filesystem_before,
                            "filesystem_after": filesystem_after,
                            "no_progress_count": progress_count,
                            "recovery_event": qa_product_failure,
                            **self._details(result),
                        }
                        if progress_count >= MAX_NO_PROGRESS_REPEATS:
                            halt_reason = (
                                f"NEED_HUMAN:qa_protocol_spiral:qa_product_failure_required"
                            )
                            transition = self.engine.halt(
                                halt_reason,
                                expected_revision=cursor.revision,
                                details=details,
                                failure_category="workflow",
                                failure_code="qa_protocol_spiral",
                            )
                            return SessionRun(
                                SessionOutcome.RUNTIME_FAILURE,
                                result,
                                transition,
                                halt_reason,
                                1,
                            )
                        retry = self.engine.retry(
                            reason,
                            expected_revision=cursor.revision,
                            details=details,
                        )
                        if not retry.changed:
                            return self._state_changed(
                                result, retry.status.value, retry
                            )
                        self._sleep_before_retry(
                            attempt=max(1, retry.attempt), step_restart=False
                        )
                        return SessionRun(
                            SessionOutcome.SESSION_ROTATED,
                            result,
                            retry,
                            reason,
                            0,
                        )
                blockers_block = render_open_blockers_block(
                    open_blockers, gate_agent=required_gate
                )
                reason = (
                    f"gate_close_continue:phase_incomplete:{required_gate} — "
                    "GATE CLOSE CONTRACT same step life: WRITE concrete blockers into "
                    "the phase artifact AND fix them in this same session "
                    "(Environment bootstrap when deps/runtime missing). Restore green "
                    f"targeted evidence, then spawn agent_type={required_gate}. On "
                    f"accepted FAIL fix blockers and spawn {required_gate} again until "
                    "accepted PASS. FORBIDDEN diary-exit exhaust spiral / STEP_RESTART "
                    f"as a substitute.{detail} {blockers_block}"
                )
                details = {
                    "code": "gate_close_continue",
                    "gate_close_continue": True,
                    "trigger": "phase_incomplete_without_gate",
                    "required_gate": required_gate,
                    "open_blockers": open_blockers,
                    "failure_fingerprint": fingerprint,
                    "filesystem_before": filesystem_before,
                    "filesystem_after": filesystem_after,
                    "no_progress_count": progress_count,
                    **self._details(result),
                }
                if progress_count >= MAX_NO_PROGRESS_REPEATS:
                    halt_reason = f"NEED_HUMAN:no_progress:{fingerprint}"
                    transition = self.engine.halt(
                        halt_reason,
                        expected_revision=cursor.revision,
                        details=details,
                        failure_category="workflow",
                        failure_code="no_progress",
                    )
                    return SessionRun(
                        SessionOutcome.RUNTIME_FAILURE,
                        result,
                        transition,
                        halt_reason,
                        1,
                    )
                retry = self.engine.retry(
                    reason,
                    expected_revision=cursor.revision,
                    details=details,
                )
                if not retry.changed:
                    return self._state_changed(result, retry.status.value, retry)
                self._sleep_before_retry(
                    attempt=max(1, retry.attempt), step_restart=False
                )
                return SessionRun(
                    SessionOutcome.SESSION_ROTATED,
                    result,
                    retry,
                    reason,
                    0,
                )

            # BUGFIX canon: one session must close the whole queue. Partial exit
            # with open items is finish_not_committed (retry same session), not
            # PROGRESS_CONTINUE / next-item re-arm.
            outcome = SessionOutcome.FINISH_NOT_COMMITTED
            reason = "finish_not_committed"
            code = "finish_not_committed"
        elif result.timed_out or result.hung:
            outcome = SessionOutcome.TIMEOUT
            if result.idle_timed_out:
                reason = "session_idle_timeout"
                code = "session_idle_timeout"
            else:
                reason = "session_timeout"
                code = "session_timeout"
        else:
            # Parent exit≠0 after qa_gate_repair_required used to be classified as
            # runtime_exit_1 and boot a full QA attempt. Continue the handoff.
            if updated.phase == "QA":
                qa_continue = self._qa_gate_close_run(
                    cursor,
                    updated,
                    result=result,
                    prompt_digest=prompt_digest,
                    filesystem_before=filesystem_before,
                    filesystem_after=filesystem_after,
                )
                if qa_continue is not None:
                    return qa_continue
            outcome = SessionOutcome.RUNTIME_FAILURE
            reason = f"runtime_exit_{result.exit_code}"
            code = "runtime_exit"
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

        fingerprint = operation_fingerprint(
            f"{cursor.phase}:{cursor.step_id}",
            prompt_digest,
            code,
        )
        qa_protocol_spiral = updated.phase == "QA" and code in {
            "qa_new_artifact_required",
            "qa_gate_repair_required",
            "context_sync_rejected",
            "qa_product_failure_required",
        } and (
            code == "context_sync_rejected"
            or not self.engine.qa_context_sync_pending(updated)
        )
        fs_before = filesystem_before
        fs_after = filesystem_after
        progress_count = no_progress_count(
            self.engine.store.events(), fingerprint, fs_before
        ) + 1 if fs_before == fs_after else 0
        retry_details = {
            **(dict((latest_retry or {}).get("details") or {}) if recovery_session else {}),
            "code": code,
            "failure_category": failure_category(code),
            "failure_fingerprint": fingerprint,
            "input_hash": prompt_digest,
            "filesystem_before": fs_before,
            "filesystem_after": fs_after,
            "no_progress_count": progress_count,
            **self._details(result),
        }
        if code in {"session_timeout", "session_idle_timeout", "runtime_exit"} and cursor.phase not in {
            "QA",
            "BUGFIX",
        }:
            gate_failure = self.engine.latest_gate_failure(cursor)
            if gate_failure is not None:
                from .recovery import resolve_recovery_route

                route = resolve_recovery_route(self.engine, cursor)
                if route is not None:
                    reason = f"gate_close_continue:{code}"
                    retry_details.update(
                        {
                            "gate_close_continue": True,
                            "trigger": "runtime_exit_during_gate_recovery",
                            "recovery_class": "product",
                            "recovery_agent": route.agent_id,
                            "recovery_event": gate_failure,
                            "gate_failure": gate_failure,
                        }
                    )
            elif self.engine._required_gate_agent(cursor.phase):
                # Pre-gate runtime death on a gate-required phase: keep same step
                # life (fix env/product, then verify). Do not exhaust → STEP_RESTART.
                required_gate = self.engine._required_gate_agent(cursor.phase)
                reason = f"gate_close_continue:{code}:{required_gate}"
                retry_details.update(
                    {
                        "gate_close_continue": True,
                        "trigger": "runtime_exit_phase_incomplete",
                        "required_gate": required_gate,
                    }
                )
        if qa_protocol_spiral:
            retry_details["gate_close_continue"] = True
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
        if retry.attempt >= self.max_attempts and not retry_details.get("gate_close_continue"):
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
