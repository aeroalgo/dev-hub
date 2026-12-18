from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .checklist import ChecklistError, checklist_prompt_block, checklist_reference
from .engine import MAX_VERIFY_REPAIR_CYCLES, LoopEngine, TransitionError
from .implement_schema import flush_implement_for_verify, validate_implement_artifact
from .index import (
    implement_path,
    load_queue,
    load_step_decompose,
    phase_artifacts,
    phase_payload,
    qa_pass_state,
)
from .inventory import (
    MANAGED_INVENTORY_AGENTS,
    inventory_schema_for_agent,
    write_inventory_sidecar,
)
from .preflight import (
    PreKernelValidation,
    classify_qa_gate_reason,
    preflight_gate_verdict,
    protocol_correction,
)
from .recovery import RecoveryAction, resolve_recovery_route
from .repair_policy import gate_repair_self_heal_protocol
from .store import LoopPaths
from .verdict import (
    LOOP_GATE_AGENTS,
    LOOP_RESULT_ALLOWED_KEYS,
    MANAGED_REPAIR_AGENTS,
    MANAGED_SYNC_AGENTS,
    SCHEMA_LOOP_RESULT,
    BoundaryIdentity,
    extract_json_fence,
    normalize_agent_id,
    validate_boundary,
    validate_gate_message,
    validate_inventory_message,
    validate_repair_message,
    validate_sync_message,
)

_AGENT_RE = re.compile(r"(?im)^\s*(?:agent_type|subagent_type)\s*[:=]\s*([a-z0-9_-]+)")
_ALLOW_READ_RE = re.compile(
    r"(?im)^\s*ALLOW\s+READ(?:\s+\([^\r\n)]*\))?\s*:?\s*$"
)
_ALLOW_BOUNDARY_RE = re.compile(r"(?im)^\s*ALLOW\s+(?:WRITE|OPS)\s*:?\s*$")
_PROMPT_SECTION_RE = re.compile(r"(?m)^\s*(?!-\s)[A-Z][A-Za-z _-]{2,}:\s*$")
_CHECKLIST_FIELD_RE = re.compile(r"(?im)(?:^|\s)(id|source|digest|evidence_class)\s*=\s*([^\s]+)")
_CHECKLIST_LINE_RE = re.compile(r"(?im)^\s*CHECKLIST_REF\b")
_GATE_PACK_HINT_RE = re.compile(r"(?is)\b(?:CHECKLIST_REF|GATE_IDENTITY)\b")


def _checklist_fields_from_prompt(prompt: str) -> dict[str, str]:
    """Parse checklist fields only from CHECKLIST_REF lines/blocks.

    Scraping ``id=`` from the whole prompt collides with GATE_IDENTITY / prose
    and produces false ``checklist_ref_mismatch`` (or silently wrong ids).
    """

    values: dict[str, str] = {}
    lines = str(prompt or "").splitlines()
    for index, line in enumerate(lines):
        if not _CHECKLIST_LINE_RE.search(line):
            continue
        for key, value in _CHECKLIST_FIELD_RE.findall(line):
            values[str(key)] = str(value)
        if {"id", "source", "digest", "evidence_class"} <= values.keys():
            return values
        for follow in lines[index + 1 : index + 8]:
            stripped = follow.strip()
            if not stripped:
                if values:
                    break
                continue
            if re.match(r"(?i)^(GATE_IDENTITY|ALLOW\s+READ|BLOCKERS|TASK)\b", stripped):
                break
            if _CHECKLIST_LINE_RE.search(follow) or _CHECKLIST_FIELD_RE.search(follow):
                for key, value in _CHECKLIST_FIELD_RE.findall(follow):
                    values[str(key)] = str(value)
            if {"id", "source", "digest", "evidence_class"} <= values.keys():
                return values
    return values


def _prompt_looks_like_gate_pack(prompt: str) -> bool:
    return bool(_GATE_PACK_HINT_RE.search(str(prompt or "")))


def _qa_gate_recovery_kind(message: str) -> tuple[str, str] | None:
    """Classify a rejected QA PASS without treating product failure as repair."""

    prefix = "qa_pass_gate_invalid:"
    if prefix in message:
        reason = message.split(prefix, 1)[1].split()[0].strip(";,. ")
    elif "qa_artifact_required_before_pass" in message:
        reason = "qa_artifact_missing"
    elif "qa_new_artifact_required" in message:
        reason = "qa_new_artifact_required"
    else:
        return None
    return classify_qa_gate_reason(reason)


@dataclass(frozen=True)
class HookAction:
    ok: bool
    continue_session: bool
    exit_code: int = 0
    reason: str = ""
    diagnostic_codes: tuple[str, ...] = ()
    transition: dict[str, Any] | None = None
    correction: dict[str, Any] | None = None

    def as_hook_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "continue": self.continue_session,
            "ok": self.ok,
        }
        if self.reason:
            payload["reason"] = self.reason
        if self.diagnostic_codes:
            payload["diagnostic_codes"] = list(self.diagnostic_codes)
        if self.transition is not None:
            payload["transition"] = self.transition
        if self.correction is not None:
            payload["pre_kernel"] = self.correction
        return payload


def _message(payload: dict[str, Any]) -> str:
    for source in (
        payload,
        payload.get("item"),
        payload.get("agent"),
        payload.get("subagent"),
    ):
        if not isinstance(source, dict):
            continue
        for key in (
            "last_assistant_message",
            "message",
            "output",
            "last_message",
            "result",
        ):
            value = source.get(key)
            if isinstance(value, dict):
                value = (
                    value.get("text") or value.get("message") or value.get("content")
                )
            if isinstance(value, str) and value.strip():
                return value
    return ""


def _prompt(payload: dict[str, Any]) -> str:
    for source in (
        payload,
        payload.get("item"),
        payload.get("agent"),
        payload.get("subagent"),
    ):
        if not isinstance(source, dict):
            continue
        for key in ("prompt", "input", "task"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def _is_managed_agent(agent_id: str) -> bool:
    return (
        agent_id in LOOP_GATE_AGENTS
        or agent_id in MANAGED_REPAIR_AGENTS
        or agent_id in MANAGED_SYNC_AGENTS
        or agent_id in MANAGED_INVENTORY_AGENTS
    )


def _agent_type(payload: dict[str, Any], message: str, prompt: str = "") -> str:
    for source in (
        payload,
        payload.get("item"),
        payload.get("agent"),
        payload.get("subagent"),
    ):
        if not isinstance(source, dict):
            continue
        for key in ("agent_type", "subagent_type", "agent_id", "type", "name"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                normalized = normalize_agent_id(value)
                if _is_managed_agent(normalized):
                    return normalized
    match = _AGENT_RE.search(f"{message}\n{prompt}")
    if match:
        normalized = normalize_agent_id(match.group(1))
        if _is_managed_agent(normalized):
            return normalized
    candidate, _ = extract_json_fence(message)
    if isinstance(candidate, dict):
        normalized = normalize_agent_id(str(candidate.get("agent_id") or ""))
        if _is_managed_agent(normalized):
            return normalized
    return ""


def _transition_dict(transition: Any) -> dict[str, Any]:
    return {
        "event": transition.event,
        "reason": transition.reason,
        "phase": transition.phase,
        "step_id": transition.step_id,
        "status": transition.status.value,
        "attempt": transition.attempt,
        "changed": transition.changed,
        "metadata": transition.metadata,
    }


def _allow_read_paths(prompt: str) -> set[str]:
    """Extract the bounded read paths from a parent-managed child prompt."""

    match = _ALLOW_READ_RE.search(prompt)
    if match is None:
        return set()
    body = prompt[match.end() :]
    boundary = _ALLOW_BOUNDARY_RE.search(body)
    if boundary is not None:
        body = body[: boundary.start()]
    section = _PROMPT_SECTION_RE.search(body)
    if section is not None:
        body = body[: section.start()]
    paths: set[str] = set()
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        value = stripped[2:].split(" —", 1)[0].strip().strip("`")
        if value:
            paths.add(value)
    return paths


def _gate_spawn_pack_error(paths: LoopPaths, cursor, agent_type: str, prompt: str) -> str | None:
    """Reject incomplete verifier input before a native child is created."""

    if agent_type not in LOOP_GATE_AGENTS:
        return None
    if not str(prompt or "").strip():
        return "prompt_empty"
    try:
        reference = checklist_reference(
            paths.project,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            agent_id=agent_type,
            kind=getattr(cursor, "kind", "feature") or "feature",
            validate_evidence=agent_type != "verify-implement",
        )
    except (ChecklistError, FileNotFoundError, OSError, ValueError) as exc:
        return f"checklist_unavailable:{exc}"

    values = _checklist_fields_from_prompt(prompt)
    expected = {
        "id": reference.checklist_id,
        "source": reference.source_path,
        "digest": reference.digest,
        "evidence_class": reference.evidence_class,
    }
    missing = [key for key, value in expected.items() if values.get(key) != value]
    if missing:
        return "checklist_ref_mismatch:" + ",".join(missing)

    allowed = _allow_read_paths(prompt)
    required = {reference.source_path}
    if agent_type == "verify-qa" and cursor.role == "app":
        required.add(".cursor/templates/qa/test-catalog.yaml")
    absent = sorted(required - allowed)
    if absent:
        return "allow_read_missing:" + ",".join(absent)
    return None


class SubagentLifecycle:
    def __init__(self, paths: LoopPaths):
        self.paths = paths
        self.engine = LoopEngine(paths)

    def _required_recovery_agent(self, cursor) -> tuple[str, str] | None:
        if cursor.phase == "QA" and self.engine.qa_context_sync_pending(cursor):
            return (
                "context-sync",
                "accepted accepted gate outcome=pass (verify-qa) is pending context-sync sync result",
            )
        route = resolve_recovery_route(self.engine, cursor)
        if route is None or not route.agent_id:
            return None
        return route.agent_id, route.reason

    def _qa_product_failure_pending(self, cursor) -> bool:
        if cursor.phase != "QA":
            return False
        route = resolve_recovery_route(self.engine, cursor)
        return route is not None and route.action in {
            RecoveryAction.ROUTE_BUGFIX,
            RecoveryAction.WRITE_QA_FAILURE_AND_ROUTE_BUGFIX,
        }

    def is_implement_worker(self, agent_type: str, prompt: str) -> bool:
        cursor = self.engine.store.read()
        if cursor is None or cursor.status.value != "active" or cursor.phase != "IMPLEMENT":
            return False
        route = self._required_recovery_agent(cursor)
        if route is not None and not route[0].startswith("verify-"):
            return False
        text = str(prompt or "")
        if not text.strip():
            return False
        return agent_type in {"worker", "default"} or (
            agent_type in {"", "unknown"}
            and not _prompt_looks_like_gate_pack(text)
            and bool(re.search(r"\bworker\b", text, re.I))
        )

    def _guard_child_spawn(self, agent_type: str, cursor) -> None:
        if self._qa_product_failure_pending(cursor):
            message = (
                "qa_product_failure_required: no managed child may run while a QA product "
                "failure is pending; write qa_result=fail, open the "
                "concrete bugfix queue, then finish QA to route BUGFIX"
            )
            self.engine.record_event(
                {
                    "event": "managed_child_spawn_rejected",
                    "agent_id": agent_type or "unknown",
                    "expected_agent_id": "qa-parent-route",
                    "phase": cursor.phase,
                    "phase_epoch": cursor.phase_epoch,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                    "diagnostic_codes": [
                        "managed_child_spawn_rejected",
                        "qa_product_failure_required",
                    ],
                    "errors": [message],
                }
            )
            raise TransitionError(message)
        required = self._required_recovery_agent(cursor)
        if required is None and agent_type == "context-sync" and cursor.phase == "QA":
            required = (
                "verify-qa",
                "QA has no accepted accepted gate outcome=pass from verify-qa for this session",
            )
        if (
            required is not None
            and required[0] == "verify-qa"
            and "qa_new_artifact_required" in required[1]
            and agent_type == "gate-repair"
        ):
            return
        if required is not None and required[0].startswith("verify-") and agent_type == "gate-repair":
            from .verdict import is_protocol_blocker_row

            failure = self.engine.latest_gate_failure(cursor)
            blockers = failure.get("blockers") if failure is not None else None
            if blockers and all(
                is_protocol_blocker_row(row)
                or str(row).split("|", 1)[0].strip().lower() == "yaml_parse_error"
                for row in blockers
            ):
                return
        if required is None or agent_type == required[0]:
            return
        expected, reason = required
        diagnostic = "managed_child_spawn_rejected"
        message = (
            f"managed child spawn denied: expected agent_type={expected}, "
            f"received={agent_type}; {reason}"
        )
        self.engine.record_event(
            {
                "event": diagnostic,
                "agent_id": agent_type,
                "expected_agent_id": expected,
                "phase": cursor.phase,
                "phase_epoch": cursor.phase_epoch,
                "step_id": cursor.step_id,
                "session_id": cursor.session_id,
                "epic_id": cursor.epic_id,
                "diagnostic_codes": [diagnostic],
                "errors": [message],
            }
        )
        raise TransitionError(message)

    def _reject_managed_spawn(
        self,
        *,
        cursor,
        agent_id: str,
        expected_agent_id: str | None,
        message: str,
        diagnostic_codes: list[str],
    ) -> None:
        self.engine.record_event(
            {
                "event": "managed_child_spawn_rejected",
                "agent_id": agent_id or "unknown",
                "expected_agent_id": expected_agent_id,
                "phase": cursor.phase,
                "phase_epoch": cursor.phase_epoch,
                "step_id": cursor.step_id,
                "session_id": cursor.session_id,
                "epic_id": cursor.epic_id,
                "diagnostic_codes": diagnostic_codes,
                "errors": [message],
            }
        )
        raise TransitionError(message)

    def guard_native_spawn(self, agent_type: str, prompt: str) -> None:
        """Apply machine spawn and verifier-pack checks before native Codex spawn."""

        cursor = self.engine.store.read()
        if cursor is None or cursor.status.value in {"halted", "complete"}:
            return
        if self.is_implement_worker(agent_type, prompt):
            return
        # A product-failure route is parent-owned. Check it before validating a
        # native tool label so a generic spawn cannot turn it into a verifier retry.
        if self._qa_product_failure_pending(cursor):
            self._guard_child_spawn(agent_type or "unknown", cursor)
        expected = self._required_recovery_agent(cursor)
        expected_agent = (
            expected[0]
            if expected is not None
            else LoopEngine._required_gate_agent(cursor.phase)
        )
        prompt_text = str(prompt or "")
        if not agent_type or agent_type == "unknown":
            if not expected_agent:
                self._reject_managed_spawn(
                    cursor=cursor,
                    agent_id="unknown",
                    expected_agent_id=expected_agent,
                    message=(
                        "managed child spawn denied: missing canonical agent_type; "
                        "expected agent_type=managed agent"
                    ),
                    diagnostic_codes=[
                        "managed_child_spawn_rejected",
                        "agent_type_missing",
                    ],
                )
            # Codex may omit agent_type on a real verify-* gate spawn. Bind only
            # when the prompt looks like a gate pack (or is empty → prompt_empty).
            # Non-verify managed workers (context-sync, gate-repair, …) still bind
            # from the live recovery route without a CHECKLIST_REF pack.
            if (
                expected_agent in LOOP_GATE_AGENTS
                and prompt_text.strip()
                and not _prompt_looks_like_gate_pack(prompt_text)
            ):
                self._reject_managed_spawn(
                    cursor=cursor,
                    agent_id="unknown",
                    expected_agent_id=expected_agent,
                    message=(
                        "managed child spawn denied: non_gate_collab_spawn; "
                        f"expected agent_type={expected_agent} with GATE_IDENTITY+"
                        "CHECKLIST_REF+ALLOW READ pack, or an explicitly identified "
                        "scoped IMPLEMENT worker."
                    ),
                    diagnostic_codes=[
                        "managed_child_spawn_rejected",
                        "non_gate_collab_spawn",
                        "verifier_pack_incomplete",
                    ],
                )
            agent_type = expected_agent
        self._guard_child_spawn(agent_type, cursor)
        if (
            agent_type in LOOP_GATE_AGENTS
            and prompt_text.strip()
            and not _prompt_looks_like_gate_pack(prompt_text)
        ):
            self._reject_managed_spawn(
                cursor=cursor,
                agent_id=agent_type,
                expected_agent_id=expected_agent or agent_type,
                message=(
                    "managed child spawn denied: non_gate_collab_spawn; "
                    f"agent_type={agent_type} requires GATE_IDENTITY+CHECKLIST_REF+"
                    "ALLOW READ pack. Use agent_type=worker for scoped IMPLEMENT work; "
                    "the independent verifier requires the gate pack."
                ),
                diagnostic_codes=[
                    "managed_child_spawn_rejected",
                    "non_gate_collab_spawn",
                    "verifier_pack_incomplete",
                ],
            )
        error = _gate_spawn_pack_error(self.paths, cursor, agent_type, prompt_text)
        if error is None:
            return
        diagnostic_codes = ["managed_child_spawn_rejected", "verifier_pack_incomplete"]
        if error == "prompt_empty" or error.startswith("prompt_empty:"):
            diagnostic_codes.append("prompt_empty")
        if error.startswith("non_gate_"):
            diagnostic_codes.append("non_gate_collab_spawn")
        self._reject_managed_spawn(
            cursor=cursor,
            agent_id=agent_type,
            expected_agent_id=agent_type,
            message=(
                f"managed child spawn denied: {error}; rebuild the canonical verifier pack"
            ),
            diagnostic_codes=diagnostic_codes,
        )

    def start_context(self, payload: dict[str, Any]) -> str | None:
        cursor = self.engine.store.read()
        if cursor is None or cursor.status.value in {"halted", "complete"}:
            return None
        raw_type = str(payload.get("agent_type") or payload.get("subagent_type") or "unknown")
        if self.is_implement_worker(raw_type, _prompt(payload)):
            return (
                "You are an IMPLEMENT worker, not a verifier. Work only within the current "
                "shard files and the parent's assigned scope; do not modify cursor, lifecycle "
                "state, or gate artifacts. Report changes and evidence to the parent. "
                "Only the required independent verifier can close the step."
            )
        agent_type = _agent_type(payload, _message(payload), _prompt(payload))
        if not agent_type:
            # Native Codex collaboration can omit the type from SubagentStart
            # even when the live recovery route allows exactly one worker.
            # Reuse that kernel-owned route so a repair/sync child receives its
            # contract instead of failing a valid recovery on transport shape.
            required = self._required_recovery_agent(cursor)
            if required is None:
                return None
            agent_type = required[0]
        self._guard_child_spawn(agent_type, cursor)
        identity = (
            f"GATE_IDENTITY session_id={cursor.session_id} "
            f"epic_id={cursor.epic_id} step_id={cursor.step_id}"
        )
        if agent_type == "runtime-bootstrap":
            return (
                f"agent_type={agent_type}\n{identity}\n"
                f"PARENT_EVIDENCE_ID={cursor.session_id}\n"
                "Copy GATE_IDENTITY into the loop-result/v1 envelope session_id, epic_id, and step_id. "
                "Copy PARENT_EVIDENCE_ID into payload.parent_evidence_id only. "
                "It is never a missing parent prompt section.\n"
                "Required parent sections: NEED, GOAL, ALLOW OPS, VERIFY. "
                "If absent, outcome=fail with prompt_incomplete:NEED|GOAL|ALLOW OPS|VERIFY.\n"
                "Provision missing runtime only (seed/login env/deps/services/fake-provider). "
                "Do not edit product code; do not require real payment-provider credentials when "
                "the plan uses an abstract/fake payment adapter; missing Learner login ≠ payment credentials.\n"
                "HARD done criteria for credential/login gaps: outcome=done ONLY when VERIFY exit 0 AND "
                "parent-visible activation is persisted (dotenv/env path or non-secret activation command "
                "the parent can run). Child-only shell env that leaves parent without ELMS_BROWSER_TEST_* "
                "(or equivalent) is FORBIDDEN as done — use outcome=fail with remaining_blockers including "
                "parent_activation_missing.\n"
                "The final response must contain one fenced json object with "
                f'schema: "{SCHEMA_LOOP_RESULT}", kind: "repair", lower-case outcome, '
                "transport identity, and payload. payload contains parent_evidence_id, "
                "fixed_blockers, remaining_blockers, and optional repair.\n"
                "The SubagentStop boundary validates this fence directly; do not call a validator.\n"
                "Never spawn another agent and never call finish."
            )
        if agent_type == "gate-repair":
            qa_artifact_requirement = ""
            if cursor.phase == "QA":
                qa_artifact_requirement = (
                    "\nQA ARTIFACT CHECK (HARD): before outcome=done, ensure the latest "
                    "memory-bank/<role>/qa/<epic>/qa-*.yaml exists and parses as a YAML mapping. "
                    "A file that only exists or matches rg is not valid evidence; parse it and "
                    "fix the concrete YAML error before reporting done.\n"
                )
            return (
                f"agent_type={agent_type}\n{identity}\n"
                f"PARENT_EVIDENCE_ID={cursor.session_id}\n"
                "Copy GATE_IDENTITY into the loop-result/v1 envelope session_id, epic_id, and step_id. "
                "Copy PARENT_EVIDENCE_ID into payload.parent_evidence_id only. "
                "It is never a missing parent prompt section.\n"
                "FORBIDDEN remaining_blockers: prompt_incomplete:parent_evidence_id and any "
                "prompt_incomplete for result-only fields (parent_evidence_id, recorded_at, agent_id, "
                "status, schema, fixed_blockers, remaining_blockers).\n"
                "Required parent sections already expected in the spawn prompt: BLOCKERS, ALLOW WRITE, VERIFY. "
                "If those product sections are absent, outcome=fail with "
                "prompt_incomplete:BLOCKERS|ALLOW WRITE|VERIFY and make no product edits.\n"
                "When BLOCKERS are present: apply ALLOW WRITE fixes using the contradiction self-heal "
                "menu below, then run a VERIFY command that is consistent with the updated SoT. "
                "If parent VERIFY still embeds rejected argv/schema, ignore that stale argv, recompute "
                "from the edited contract, and run the recomputed command. "
                "Do not stop with empty fixed_blockers and invented protocol blockers.\n"
                f"{qa_artifact_requirement}"
                f"{gate_repair_self_heal_protocol()}\n"
                "ANTI-THRASH (HARD): Read each BLOCKERS path first. If the requested token/selector/"
                "assert is already present, do NOT duplicate or 'strengthen' CSS. For computed-style / "
                "Playwright / 8px-vs-token mismatches when source is already correct: outcome=fail with "
                "remaining_blockers kept and reason runtime_not_source (sync/build/clear-cache) or "
                "focus_visible_mismatch — FORBIDDEN more cosmetic selectors or flipping "
                "--ds-radius-md <-> --ds-radius-sm. Contradictory BLOCKERS fix text -> "
                "outcome=fail prompt_incomplete:blocker_row, no product edits.\n"
                "The final response must contain one fenced json object with "
                f'schema: "{SCHEMA_LOOP_RESULT}", kind: "repair", lower-case outcome, '
                "transport identity, and payload. payload contains parent_evidence_id, "
                "fixed_blockers, remaining_blockers, and optional repair.\n"
                "The SubagentStop boundary validates this fence directly; do not call a validator.\n"
                "Never spawn another agent and never call finish."
            )
        if agent_type in MANAGED_INVENTORY_AGENTS:
            schema_id = (
                inventory_schema_for_agent(agent_type) or "loop-sunset-inventory/v1"
            )
            return (
                f"agent_type={agent_type}\n{identity}\n"
                "You are a READ-ONLY inventory extraction agent. Never implement, never edit, never design.\n"
                "Required parent prompt sections for this agent: ALLOW READ / sunset_scope.\n"
                "If ALLOW READ is absent, return ok=false with diagnostic_codes including "
                "prompt_incomplete:ALLOW READ and emit an empty items list.\n"
                "The final response must contain exactly one fenced `json` object with "
                f'`schema: "{schema_id}"`, boundary_id, new_sot, forbidden_for_parent, '
                "diagnostic_codes, ok, and items[]. Each item must use mark REPLACE and "
                "Kind A|B|C|I; excerpt ≤ 40 lines; no design/how-to fields.\n"
                "The SubagentStop boundary validates this fence directly; do not call a validator "
                "or copy a generated payload before emitting it.\n"
                "Never spawn another agent and never call finish."
            )
        if agent_type in MANAGED_SYNC_AGENTS:
            return (
                f"agent_type={agent_type}\n{identity}\n"
                "Run only after the parent has received accepted gate outcome=pass from verify-qa for this QA epoch. "
                "Read the QA artifact and bounded context-sync scope, update the allowed root canon "
                "(techContext/productContext/systemPatterns). "
                "ALLOW READ: the current QA artifact named by the parent plus "
                "memory-bank/techContext.md, memory-bank/productContext.md, and "
                "memory-bank/systemPatterns.md. "
                "ALLOW WRITE: memory-bank/techContext.md, memory-bank/productContext.md, and "
                "memory-bank/systemPatterns.md only. "
                "If the parent provides no durable delta or an allowed root-canon file is absent, "
                "treat it as a valid no-op and return outcome=done; do not return fail solely for that. "
                "FORBIDDEN create memory-bank/*/context-sync/ or sync-*.md. "
                "Never spawn another agent and never call finish.\n"
                "The final response must contain exactly one fenced `json` object with "
                f'`schema: "{SCHEMA_LOOP_RESULT}"`, `kind: "sync"`, lower-case outcome, '
                "the exact session_id, epic_id, and step_id copied verbatim from the GATE_IDENTITY line above, "
                "and `payload` as `{}`. Never derive session_id from the epic, agent, thread, or directory. "
                "The SubagentStop boundary validates this fence directly; do not call a validator "
                "or copy a generated payload before emitting it. "
                "A valid done result atomically completes QA; do not call finish afterward."
            )
        if agent_type == "verify-implement" and cursor.phase in {
            "IMPLEMENT",
            "TASK",
            "REFACTOR",
        }:
            # Machine-owned status write BEFORE verifier reads the artifact.
            # Agents must never invent status literals (passed/done/completed).
            queue = load_queue(self.paths.project, cursor.role, cursor.epic_id)
            step = next(
                (item for item in queue.steps if item.step_id == cursor.step_id),
                None,
            )
            if step is None:
                raise TransitionError(
                    f"implement-flush denied: step {cursor.step_id!r} missing from decompose index"
                )
            flush_implement_for_verify(
                implement_path(self.paths.project, queue.role, queue.epic_id, step),
                expected_step_id=cursor.step_id,
                expected_plan_id=queue.epic_id,
                role=queue.role,
                title=step.title,
                decompose=load_step_decompose(self.paths.project, queue, step),
            )
            self.engine.record_event(
                {
                    "event": "machine_status_flushed",
                    "agent_id": agent_type,
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                }
            )
        live_checklist = checklist_prompt_block(
            self.paths.project,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            agent_id=agent_type,
            kind=getattr(cursor, "kind", "feature") or "feature",
        ) if agent_type in LOOP_GATE_AGENTS else ""
        required_sections = {
            "verify-decompose": "ALLOW READ",
            "verify-implement": "ALLOW READ",
            "verify-bugfix": "ALLOW READ",
            "verify-qa": "Suite results / ALLOW READ / Frozen QA checklist + checklist_sha256",
        }.get(agent_type, "ALLOW READ")
        validation = (
            f"Required parent prompt sections for this agent: {required_sections}. "
            "If any required section is absent, return FAIL with prompt_incomplete:<section> "
            "and do not invent product blockers.\n"
            "The SubagentStop boundary validates the single final JSON fence directly and fills "
            "blank protocol metadata from the live GATE_IDENTITY. Do not call a validator before "
            "emitting the fence. "
            "Allowed keys only: schema,kind,outcome,agent_id,session_id,epic_id,step_id,recorded_at,payload. "
            "payload.evidence_sha256 is optional. outcome=pass → payload.blockers must be [] or omitted. "
            "outcome=fail/blocked → payload.blockers REQUIRED, ≥1 row, "
            "each exactly '<id> | <path> | <concrete_fix>' (full problem + fix for gate-repair). "
            "Bare FAIL without blockers is invalid. "
            "Unknown top-level and payload keys are rejected. "
            "After the fence: zero tool calls."
        )
        checklist_context = ""
        if live_checklist:
            checklist_context = (
                f"Machine-current {live_checklist}\n"
                "This reference is recomputed at child spawn and supersedes any earlier "
                "parent CHECKLIST_REF value or diagnostic.\n"
            )
        return (
            f"agent_type={agent_type}\n{identity}\n"
            f"{checklist_context}"
            "Machine SoT: exactly one fenced `json` object with "
            f'`schema: "{SCHEMA_LOOP_RESULT}"`, `kind: "gate"`, lower-case `outcome`, '
            "transport identity, and typed `payload`.\n"
            f"{validation}\n"
            "The boundary hook re-validates the fence and atomically advances the loop on PASS."
        )

    def _stop_repair(self, payload: dict[str, Any], cursor) -> HookAction:
        message = _message(payload)
        validation = validate_repair_message(
            message,
            identity=BoundaryIdentity(
                session_id=cursor.session_id,
                epic_id=cursor.epic_id,
                step_id=cursor.step_id,
                agent_id=_agent_type(payload, message, _prompt(payload))
                or "gate-repair",
            ),
        )
        if not validation.valid or validation.record is None:
            # Delayed gate-repair from a previous GATE_IDENTITY after session rotate /
            # step_restart must NOT exit-2 the live parent or ask to "re-emit" under the
            # new session_id (that launders stale repairs into the new identity).
            rejected_agent = (
                _agent_type(payload, message, _prompt(payload)) or "gate-repair"
            )
            if rejected_agent not in MANAGED_REPAIR_AGENTS:
                rejected_agent = "gate-repair"
            if "repair_wrong_parent_evidence_id" in validation.diagnostic_codes:
                self.engine.record_event(
                    {
                        "event": "stale_repair_ignored",
                        "agent_id": rejected_agent,
                        "phase": cursor.phase,
                        "step_id": cursor.step_id,
                        "session_id": cursor.session_id,
                        "diagnostic_codes": [
                            "stale_repair_ignored",
                            "repair_wrong_parent_evidence_id",
                        ],
                        "errors": list(validation.errors),
                    }
                )
                return HookAction(
                    True,
                    True,
                    reason="stale_repair_ignored:parent_evidence_id_mismatch",
                    diagnostic_codes=(
                        "stale_repair_ignored",
                        "repair_wrong_parent_evidence_id",
                    ),
                )
            self.engine.record_event(
                {
                    "event": "repair_result_rejected",
                    "agent_id": rejected_agent,
                    "phase": cursor.phase,
                    "phase_epoch": cursor.phase_epoch,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                    "diagnostic_codes": list(validation.diagnostic_codes),
                    "errors": list(validation.errors),
                }
            )
            reason = (
                f"re-emit valid {SCHEMA_LOOP_RESULT} JSON fence with schema,kind,outcome, "
                "agent_id, session_id, epic_id, step_id, recorded_at, and typed payload"
            )
            if "repair_invented_prompt_incomplete" in validation.diagnostic_codes:
                reason = (
                    f"re-emit {SCHEMA_LOOP_RESULT}: set payload.parent_evidence_id to the live "
                    "session_id and repair the concrete BLOCKERS; never use "
                    "prompt_incomplete:parent_evidence_id"
                )
            elif any(
                code.startswith("schema_") for code in validation.diagnostic_codes
            ):
                detail = " | ".join(str(err)[:120] for err in validation.errors[:3])
                reason = f"{reason}. last_errors={detail}"
            return HookAction(
                False,
                False,
                2,
                reason,
                validation.diagnostic_codes,
            )
        record = validation.record
        repair_agent = normalize_agent_id(record.agent_id)
        if repair_agent not in MANAGED_REPAIR_AGENTS:
            repair_agent = "gate-repair"
        if record.status == "done" and record.remaining_blockers:
            diagnostic = "repair_done_with_remaining_blockers"
            self.engine.record_event(
                {
                    "event": "repair_result_rejected",
                    "agent_id": repair_agent,
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                    "diagnostic_codes": [diagnostic],
                    "errors": [
                        "gate-repair status=done is invalid while remaining_blockers is non-empty"
                    ],
                }
            )
            return HookAction(
                False,
                False,
                2,
                "gate-repair result rejected: repair_done_with_remaining_blockers",
                (diagnostic,),
            )
        if (
            repair_agent == "gate-repair"
            and record.status == "done"
            and cursor.phase == "QA"
        ):
            qa_artifacts = phase_artifacts(
                self.paths.project, cursor.role, cursor.epic_id, "qa"
            )
            qa_payload = phase_payload(qa_artifacts[-1]) if qa_artifacts else None
            if qa_payload is None:
                diagnostic = (
                    "qa_artifact_missing_after_repair"
                    if not qa_artifacts
                    else "qa_artifact_invalid_after_repair"
                )
                self.engine.record_event(
                    {
                        "event": "repair_result_rejected",
                        "agent_id": repair_agent,
                        "phase": cursor.phase,
                        "step_id": cursor.step_id,
                        "session_id": cursor.session_id,
                        "epic_id": cursor.epic_id,
                        "diagnostic_codes": [diagnostic],
                        "errors": [
                            "gate-repair status=done requires a present, parseable latest QA YAML artifact"
                        ],
                    }
                )
                return HookAction(
                    False,
                    False,
                    2,
                    f"gate-repair result rejected: {diagnostic}",
                    (diagnostic,),
                )
            qa_ready, qa_reason = qa_pass_state(
                self.paths.project,
                cursor.role,
                cursor.epic_id,
            )
            if not qa_ready:
                diagnostic = "qa_repair_not_verified"
                self.engine.record_event(
                    {
                        "event": "repair_result_rejected",
                        "agent_id": repair_agent,
                        "phase": cursor.phase,
                        "step_id": cursor.step_id,
                        "session_id": cursor.session_id,
                        "epic_id": cursor.epic_id,
                        "diagnostic_codes": [diagnostic],
                        "errors": [
                            f"gate-repair status=done did not clear QA boundary: {qa_reason}"
                        ],
                    }
                )
                return HookAction(
                    False,
                    False,
                    2,
                    f"gate-repair result rejected: {diagnostic}:{qa_reason}",
                    (diagnostic,),
                )
        self.engine.record_event(
            {
                "event": "repair_recorded",
                "agent_id": repair_agent,
                "phase": cursor.phase,
                "phase_epoch": cursor.phase_epoch,
                "step_id": cursor.step_id,
                "session_id": cursor.session_id,
                "epic_id": cursor.epic_id,
                "parent_evidence_id": record.parent_evidence_id,
                "status": record.status,
                "fixed_blockers": list(record.fixed_blockers),
                "remaining_blockers": list(record.remaining_blockers),
                "recorded_at": record.recorded_at,
                "repair": record.repair.model_dump(mode="json")
                if record.repair is not None
                else None,
            }
        )
        return HookAction(
            True,
            False,
            reason=f"repair_recorded:{record.status}",
            transition={
                "event": "repair_recorded",
                "phase": cursor.phase,
                "step_id": cursor.step_id,
                "status": cursor.status.value,
                "changed": True,
                "metadata": {
                    "agent_id": repair_agent,
                    "repair_status": record.status,
                    "fixed_blockers": list(record.fixed_blockers),
                    "remaining_blockers": list(record.remaining_blockers),
                    "repair": record.repair.model_dump(mode="json")
                    if record.repair is not None
                    else None,
                },
            },
        )

    def _reject_verdict_action(
        self,
        *,
        agent_type: str,
        diagnostic_codes: tuple[str, ...] | list[str],
        errors: tuple[str, ...] | list[str],
        continue_reason: str | None = None,
    ) -> HookAction:
        retry_number = self.engine.reject_verdict(
            agent_id=agent_type,
            diagnostic_codes=diagnostic_codes,
            errors=errors,
        )
        codes = tuple(diagnostic_codes)
        reason = continue_reason or (
            f"GATE CLOSE CONTRACT: fix the fence and re-emit {agent_type} (attempt {retry_number})"
        )
        if "{retry}" in reason:
            reason = reason.format(retry=retry_number, max=MAX_VERIFY_REPAIR_CYCLES - 1)
        return HookAction(False, False, 2, reason, codes)

    def _preflight_reject_action(
        self,
        *,
        cursor,
        record,
        result: PreKernelValidation,
    ) -> HookAction:
        """Return a correction without invoking the kernel transition."""

        correction = result.correction(cursor=cursor)
        is_qa = record.agent_id == "verify-qa" and cursor.phase == "QA"
        if is_qa and result.recovery_class in {"gate_repair", "product_failure"}:
            event_name = (
                "qa_gate_repair_required"
                if result.recovery_class == "gate_repair"
                else "qa_product_failure_required"
            )
            self.engine.record_event(
                {
                    "event": event_name,
                    "key": (
                        f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:"
                        f"verify-qa:PASS:pre-kernel:{result.reason}"
                    ),
                    "source": "pre-kernel",
                    "agent_id": record.agent_id,
                    "phase": cursor.phase,
                    "phase_epoch": cursor.phase_epoch,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                    "verdict": record.verdict,
                    "reason": result.reason,
                    "diagnostic_codes": list(result.diagnostic_codes),
                    "errors": list(result.errors),
                    "kernel_called": False,
                    "pre_kernel": correction,
                }
            )
            if result.recovery_class == "gate_repair":
                reason = (
                    f"QA PASS rejected before kernel ({result.reason}); spawn gate-repair, "
                    "wait for repair_recorded, then re-run verify-qa only"
                )
            else:
                reason = (
                    f"QA PASS rejected before kernel because QA evidence is a product failure "
                    f"({result.reason}); write qa-*.yaml qa_result=fail plus an open bugfix-queue "
                    "and finish QA → BUGFIX; do not gate-repair or re-run QA"
                )
            return HookAction(
                False,
                True,
                2,
                reason,
                result.diagnostic_codes,
                correction=correction,
            )

        self.engine.record_event(
            {
                "event": "verdict_transition_rejected",
                "key": (
                    f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:"
                    f"{record.agent_id}:{record.verdict}:pre-kernel:{result.reason}"
                ),
                "source": "pre-kernel",
                "agent_id": record.agent_id,
                "phase": cursor.phase,
                "phase_epoch": cursor.phase_epoch,
                "step_id": cursor.step_id,
                "session_id": cursor.session_id,
                "epic_id": cursor.epic_id,
                "verdict": record.verdict,
                "reason": result.reason,
                "diagnostic_codes": list(result.diagnostic_codes),
                "errors": list(result.errors),
                "kernel_called": False,
                "pre_kernel": correction,
            }
        )
        return HookAction(
            False,
            False,
            2,
            f"verdict rejected before kernel: {result.reason}",
            result.diagnostic_codes,
            correction=correction,
        )

    def _stop_inventory(
        self, payload: dict[str, Any], cursor, agent_type: str
    ) -> HookAction:
        message = _message(payload)
        schema_id = inventory_schema_for_agent(agent_type) or "loop-sunset-inventory/v1"
        validation = validate_inventory_message(message, agent_id=agent_type)
        if not validation.valid or validation.record is None:
            return self._reject_verdict_action(
                agent_type=agent_type,
                diagnostic_codes=validation.diagnostic_codes,
                errors=validation.errors,
                continue_reason=f"re-emit valid {schema_id} JSON fence (retry {{retry}}/{{max}})",
            )
        try:
            report = write_inventory_sidecar(
                self.paths,
                agent_id=agent_type,
                session_id=cursor.session_id,
                payload=validation.record,
                step_id=cursor.step_id,
            )
        except Exception as exc:
            self.engine.record_event(
                {
                    "event": "inventory_sidecar_persist_failed",
                    "agent_id": agent_type,
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "report_schema": schema_id,
                    "diagnostic_codes": ["inventory_sidecar_persist_failed"],
                    "errors": [str(exc)],
                }
            )
            return HookAction(
                False,
                False,
                2,
                f"inventory_sidecar_persist_failed:{exc}",
                ("inventory_sidecar_persist_failed",),
            )
        item_count = len(getattr(report, "items", []) or [])
        ok = bool(getattr(report, "ok", True))
        self.engine.record_event(
            {
                "event": "inventory_recorded",
                "agent_id": agent_type,
                "phase": cursor.phase,
                "step_id": cursor.step_id,
                "report_schema": schema_id,
                "ok": ok,
                "item_count": item_count,
                "boundary_id": getattr(report, "boundary_id", None),
                "new_sot": getattr(report, "new_sot", None),
            }
        )
        return HookAction(
            True,
            False,
            reason=f"inventory_recorded:{agent_type}",
            transition={
                "event": "inventory_recorded",
                "phase": cursor.phase,
                "step_id": cursor.step_id,
                "status": cursor.status.value,
                "changed": True,
                "metadata": {
                    "agent_id": agent_type,
                    "report_schema": schema_id,
                    "ok": ok,
                    "item_count": item_count,
                },
            },
        )

    def _stop_context_sync(self, payload: dict[str, Any], cursor) -> HookAction:
        message = _message(payload)
        validation = validate_sync_message(
            message,
            identity=BoundaryIdentity(
                session_id=cursor.session_id,
                epic_id=cursor.epic_id,
                step_id=cursor.step_id,
                agent_id="context-sync",
            ),
        )
        if not validation.valid or validation.record is None:
            fence_payload, _ = extract_json_fence(message)
            correction = protocol_correction(
                cursor=cursor,
                agent_id="context-sync",
                schema=SCHEMA_LOOP_RESULT,
                validation=validation,
                allowed_keys=LOOP_RESULT_ALLOWED_KEYS,
                required_keys=LOOP_RESULT_ALLOWED_KEYS,
                payload=fence_payload,
            )
            self.engine.record_event(
                {
                    "event": "context_sync_rejected",
                    "agent_id": "context-sync",
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                    "diagnostic_codes": list(validation.diagnostic_codes),
                    "errors": list(validation.errors),
                    "source": "pre-kernel",
                    "kernel_called": False,
                    "pre_kernel": correction,
                }
            )
            return HookAction(
                False,
                True,
                2,
                (
                    f"re-emit valid {SCHEMA_LOOP_RESULT} JSON fence with kind=sync, lower-case outcome, "
                    "transport identity, and payload={}. If this child already stopped: parent MUST "
                    "respawn agent_type=context-sync — NOT verify-qa, NOT gate-repair, NOT QA restart"
                ),
                validation.diagnostic_codes,
                correction=correction,
            )
        record = validation.record
        if record.session_id != cursor.session_id or record.epic_id != cursor.epic_id:
            return HookAction(
                True,
                True,
                reason="stale_context_sync_ignored:session_or_epic_mismatch",
                diagnostic_codes=("stale_context_sync_ignored",),
            )
        try:
            transition = self.engine.complete_context_sync(record)
        except TransitionError as exc:
            self.engine.record_event(
                {
                    "event": "context_sync_rejected",
                    "agent_id": "context-sync",
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                    "diagnostic_codes": ["context_sync_transition_rejected"],
                    "errors": [str(exc)],
                }
            )
            return HookAction(
                False,
                False,
                2,
                str(exc),
                ("context_sync_transition_rejected",),
            )
        return HookAction(
            True,
            False,
            reason=transition.reason,
            transition=_transition_dict(transition),
        )

    def stop(self, payload: dict[str, Any]) -> HookAction:
        for source in (payload, payload.get("item"), payload.get("agent"), payload.get("subagent")):
            if isinstance(source, dict) and any(
                str(source.get(key) or "").lower() in {"worker", "default"}
                for key in ("agent_type", "subagent_type")
            ):
                return HookAction(True, True, reason="non_gate_subagent")
        message = _message(payload)
        agent_type = _agent_type(payload, message, _prompt(payload))
        if not agent_type:
            return HookAction(True, True, reason="non_gate_subagent")

        cursor = self.engine.store.read()
        if cursor is None:
            return HookAction(False, False, 2, "cursor_missing", ("cursor_missing",))
        if agent_type in MANAGED_REPAIR_AGENTS:
            return self._stop_repair(payload, cursor)
        if agent_type in MANAGED_SYNC_AGENTS:
            return self._stop_context_sync(payload, cursor)
        if agent_type in MANAGED_INVENTORY_AGENTS:
            return self._stop_inventory(payload, cursor, agent_type)
        # Parse the wire contract first. Boundary stamps fields the live cursor
        # owns when they are blank; explicit wrong values still fail closed.
        identity = BoundaryIdentity(
            session_id=cursor.session_id,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            agent_id=agent_type,
        )
        validation = validate_gate_message(message, identity=identity)
        fence_payload, _ = extract_json_fence(message)
        if (
            not validation.valid
            and isinstance(fence_payload, dict)
            and str(fence_payload.get("session_id") or "").strip() == cursor.session_id
            and str(fence_payload.get("epic_id") or "").strip() == cursor.epic_id
            and str(fence_payload.get("step_id") or "").strip()
            and str(fence_payload.get("step_id") or "").strip() != cursor.step_id
            and normalize_agent_id(str(fence_payload.get("agent_id") or ""))
            == agent_type
        ):
            # A delayed response from an earlier step in this session is not a
            # fresh schema failure. Validate its wire shape without the live
            # step binding and let accept_verdict's transaction lock classify
            # it as an idempotent duplicate (or a stale transition).
            validation = validate_boundary(SCHEMA_LOOP_RESULT, fence_payload)

        def _stale_gate_ignored(
            reason: str, *, errors: list[str] | tuple[str, ...] = ()
        ) -> HookAction:
            self.engine.record_event(
                {
                    "event": "stale_verdict_ignored",
                    "key": (
                        f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:"
                        f"{agent_type}:stale"
                    ),
                    "source": "subagent-stop",
                    "agent_id": agent_type,
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "diagnostic_codes": ["stale_verdict_ignored"],
                    "errors": [reason, *list(errors)],
                }
            )
            return HookAction(
                True,
                True,
                reason=f"stale_verdict_ignored:{reason}",
                diagnostic_codes=("stale_verdict_ignored",),
            )

        if not validation.valid or validation.record is None:
            # Foreign/old GATE_IDENTITY fence after rotate — do not burn schema-reject budget.
            if isinstance(fence_payload, dict):
                fence_session = str(fence_payload.get("session_id") or "").strip()
                if fence_session and fence_session != cursor.session_id:
                    return _stale_gate_ignored(
                        "session_mismatch_in_invalid_fence",
                        errors=validation.errors,
                    )
            correction = protocol_correction(
                cursor=cursor,
                agent_id=agent_type,
                schema=SCHEMA_LOOP_RESULT,
                validation=validation,
                allowed_keys=LOOP_RESULT_ALLOWED_KEYS,
                required_keys=(
                    "schema",
                    "kind",
                    "outcome",
                    "agent_id",
                    "step_id",
                    "session_id",
                    "epic_id",
                    "recorded_at",
                    "payload",
                ),
                payload=fence_payload if isinstance(fence_payload, dict) else None,
            )
            self.engine.record_event(
                {
                    "event": "verdict_transition_rejected",
                    "key": (
                        f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:"
                        f"{agent_type}:pre-kernel:wire"
                    ),
                    "source": "pre-kernel",
                    "agent_id": agent_type,
                    "phase": cursor.phase,
                    "phase_epoch": cursor.phase_epoch,
                    "step_id": cursor.step_id,
                    "session_id": cursor.session_id,
                    "epic_id": cursor.epic_id,
                    "diagnostic_codes": list(validation.diagnostic_codes),
                    "errors": list(validation.errors),
                    "kernel_called": False,
                    "pre_kernel": correction,
                }
            )
            reason = (
                f"gate verdict rejected before kernel ({'; '.join(validation.errors[:2])}); "
                "repair the JSON fence and re-emit once with the exact canonical keys"
            )
            return HookAction(
                False,
                True,
                2,
                reason,
                validation.diagnostic_codes,
                correction=correction,
            )

        assert isinstance(fence_payload, dict)
        record = validation.record
        # Only session rotate makes a fence foreign. Step advance still goes through
        # accept_verdict so same-session duplicates stay idempotent (verdict_duplicate).
        if record.session_id != cursor.session_id:
            return _stale_gate_ignored(
                f"session_mismatch:cursor={cursor.session_id},received={record.session_id}"
            )

        # Coerce implement enum aliases (passed→done) BEFORE PASS/FAIL handling so
        # checkpoints_pending from synonym typos never becomes a gate-repair cycle.
        if agent_type == "verify-implement" and cursor.phase in {
            "IMPLEMENT",
            "TASK",
            "REFACTOR",
        }:
            try:
                queue = load_queue(self.paths.project, cursor.role, cursor.epic_id)
                step = next(
                    (item for item in queue.steps if item.step_id == cursor.step_id),
                    None,
                )
                if step is not None:
                    validate_implement_artifact(
                        implement_path(
                            self.paths.project, queue.role, queue.epic_id, step
                        ),
                        expected_step_id=cursor.step_id,
                        expected_plan_id=queue.epic_id,
                        rewrite=True,
                        require_wire_evidence=bool(
                            load_step_decompose(self.paths.project, queue, step).get("wire_complete_required") is True
                        ),
                    )
            except (ValueError, FileNotFoundError, OSError) as exc:
                # Unrecoverable schema (not an alias) — reject any verdict; do not repair prose.
                reject_reason = (
                    "cannot accept verify-implement verdict: invalid implement artifact — "
                    f"{exc}"
                )
                self.engine.record_event(
                    {
                        "event": "verdict_transition_rejected",
                        "key": (
                            f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:"
                            f"{agent_type}:implement_schema"
                        ),
                        "source": "subagent-stop",
                        "agent_id": agent_type,
                        "phase": cursor.phase,
                        "step_id": cursor.step_id,
                        "diagnostic_codes": ["implement_schema_invalid"],
                        "errors": [str(exc)],
                    }
                )
                return HookAction(
                    False,
                    False,
                    2,
                    reject_reason,
                    ("implement_schema_invalid",),
                )

        # This is the mandatory pre-kernel seam.  A failed semantic check gets
        # a correction payload and cannot consume kernel transition state.
        # Delayed previous-step fences remain idempotent duplicates and are
        # intentionally classified by the transactional engine below.
        if record.step_id == cursor.step_id:
            expected_gate = self.engine._required_gate_agent(cursor.phase) or agent_type
            preflight = preflight_gate_verdict(
                self.engine,
                cursor,
                record,
                expected_agent_id=expected_gate,
            )
            if not preflight.valid:
                return self._preflight_reject_action(
                    cursor=cursor,
                    record=record,
                    result=preflight,
                )

        try:
            transition = self.engine.accept_verdict(
                validation.record,
                expected_agent_id=agent_type,
            )
        except TransitionError as exc:
            message_text = str(exc)
            qa_recovery = (
                _qa_gate_recovery_kind(message_text)
                if agent_type == "verify-qa" and record.verdict == "PASS"
                else None
            )
            if qa_recovery is not None:
                recovery_kind, recovery_reason = qa_recovery
                event_name = (
                    "qa_gate_repair_required"
                    if recovery_kind == "gate_repair"
                    else "qa_product_failure_required"
                )
                diagnostic = (
                    "qa_gate_repair_required"
                    if recovery_kind == "gate_repair"
                    else "qa_product_failure_required"
                )
                self.engine.record_event(
                    {
                        "event": event_name,
                        "key": (
                            f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:"
                            f"verify-qa:PASS:{recovery_reason}"
                        ),
                        "source": "subagent-stop",
                        "agent_id": "verify-qa",
                        "phase": cursor.phase,
                        "step_id": cursor.step_id,
                        "session_id": cursor.session_id,
                        "epic_id": cursor.epic_id,
                        "verdict": "PASS",
                        "reason": recovery_reason,
                        "diagnostic_codes": [diagnostic],
                        "errors": [message_text],
                    }
                )
                if recovery_kind == "gate_repair":
                    return HookAction(
                        False,
                        True,
                        2,
                        (
                            f"QA PASS rejected as handoff/metadata error ({recovery_reason}); "
                            "spawn gate-repair, wait for repair_recorded, then re-run verify-qa only"
                        ),
                        (diagnostic,),
                    )
                return HookAction(
                    False,
                    True,
                    2,
                    (
                        f"QA PASS rejected because QA evidence is a product failure ({recovery_reason}); "
                        "write qa-*.yaml qa_result=fail plus an open bugfix-queue and finish QA → BUGFIX; "
                        "do not gate-repair or re-run QA"
                    ),
                    (diagnostic,),
                )
            stale = (
                "session mismatch" in message_text
                or "step mismatch" in message_text
                or "epic mismatch" in message_text
            )
            if stale:
                # Child completed after session rotate / step advance — discard.
                # FORBIDDEN: exit-2 the live parent (triggers repair thrash on new identity).
                self.engine.record_event(
                    {
                        "event": "stale_verdict_ignored",
                        "key": (
                            f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:"
                            f"{agent_type}:stale"
                        ),
                        "source": "subagent-stop",
                        "agent_id": agent_type,
                        "phase": cursor.phase,
                        "step_id": cursor.step_id,
                        "session_id": cursor.session_id,
                        "diagnostic_codes": ["stale_verdict_ignored"],
                        "errors": [message_text],
                    }
                )
                return HookAction(
                    True,
                    True,
                    reason=f"stale_verdict_ignored:{message_text}",
                    diagnostic_codes=("stale_verdict_ignored",),
                )
            self.engine.record_event(
                {
                    "event": "verdict_transition_rejected",
                    "key": f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:{agent_type}:finish",
                    "source": "subagent-stop",
                    "agent_id": agent_type,
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "diagnostic_codes": ["verdict_transition_rejected"],
                    "errors": [message_text],
                }
            )
            return HookAction(
                False, False, 2, message_text, ("verdict_transition_rejected",)
            )
        except Exception as exc:
            self.engine.record_event(
                {
                    "event": "verdict_transition_rejected",
                    "key": f"{cursor.session_id}:{cursor.epic_id}:{cursor.step_id}:{agent_type}:finish",
                    "source": "subagent-stop",
                    "agent_id": agent_type,
                    "phase": cursor.phase,
                    "step_id": cursor.step_id,
                    "diagnostic_codes": ["verdict_transition_rejected"],
                    "errors": [str(exc)],
                }
            )
            return HookAction(
                False,
                False,
                2,
                f"cannot accept {agent_type} PASS: {exc}",
                ("verdict_transition_rejected",),
            )
        if transition.event == "halt" or transition.status.value == "halted":
            return HookAction(
                False,
                False,
                2,
                f"NEED_HUMAN:{agent_type}",
                ("need_human",),
                transition=_transition_dict(transition),
            )
        # Managed gate finished: end the child session so Codex closes the
        # thread and the parent wait can complete (no keep-alive hang).
        return HookAction(
            True,
            False,
            reason=transition.reason,
            transition=_transition_dict(transition),
        )


def load_payload() -> dict[str, Any]:
    import sys

    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def paths_from_payload(payload: dict[str, Any]) -> LoopPaths:
    project = payload.get("cwd") or payload.get("project")
    return LoopPaths.for_project(project)


__all__ = ["HookAction", "SubagentLifecycle", "load_payload", "paths_from_payload"]
