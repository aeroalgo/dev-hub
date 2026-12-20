from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from ..config import LoopSettings
from ..config import activate_loop_process
from ..diagnostics import capture_exception
from .checklist import checklist_prompt_block
from .engine import LoopEngine, TransitionError
from .boundary import BoundaryService
from .evidence import evidence_file_ref
from .index import (
    bugfix_queue_path,
    bugfix_queue_state,
    sync_bugfix_queue_evidence,
    bugfix_report_paths,
    decompose_yaml_problems,
    execute_path,
    implement_path,
    index_path,
    load_queue,
    load_step_decompose,
    phase_artifacts,
    phase_payload,
    plan_path,
    qa_pass_state,
    resolve_epic_kind,
    resolve_epic_role,
    role_rules_dir,
    validate_app_preflight,
)
from .qa_bootstrap import (
    RUNTIME_BOOTSTRAP_MAX_CYCLES,
    qa_runtime_bootstrap_handoff_prompt,
    qa_runtime_bootstrap_handoff_required,
    runtime_bootstrap_cycle_count,
)
from .repair_policy import (
    BlockerHandoff,
    normalize_blocker_handoff,
    parent_repair_spawn_protocol,
    repair_recorded_followup_protocol,
    gate_spawn_ritual_block,
)
from .reference_integrity import inspect_reference_integrity
from .runtime import runtime_for
from .recovery import RecoveryAction, RecoveryRoute, resolve_recovery_route
from .session import SessionOutcome, SessionSupervisor
from .store import LoopPaths, harness_reference
from .verdict import (
    SCHEMA_LOOP_RESULT,
    BoundaryIdentity,
    validate_boundary,
)
from ..board_projection.docs_publish import publish_board_docs
from ..board_projection.project_docs import publish_project_docs
from ..board_projection.service import project_after_transition, project_epic_phase
from ..board_projection.reconcile import reconcile_board


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="single-cursor loop")
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=(
            "run",
            "start",
            "finish",
            "halt",
            "rewind",
            "reopen",
            "status",
            "doctor",
            "reconcile-board",
            "check-references",
            "scope",
            "checklist-ref",
            "preflight",
            "check-bugfix-queue",
            "sync-bugfix-queue",
            "validate",
            "implement-seed",
            "implement-validate",
            "implement-flush",
            "board-sync",
            "board-docs",
            "project-docs",
        ),
    )
    parser.add_argument("--project", "--cwd", dest="project")
    parser.add_argument("--epic")
    parser.add_argument("--role", default="auto", help="app|auto (discover under memory-bank/app/{,refactor/,security/}plan/<epic>)")
    parser.add_argument(
        "--kind",
        choices=("feature", "refactor", "security"),
        default=None,
        help="feature|refactor|security (layout under memory-bank/<role>/{,refactor/,security/}plan/<epic>)",
    )
    parser.add_argument("--runtime", choices=("claude", "codex"), default=None)
    parser.add_argument("--model")
    parser.add_argument(
        "--effort",
        "--model-reasoning-effort",
        dest="effort",
        choices=("low", "medium", "high", "xhigh"),
        default=None,
        help="Codex model_reasoning_effort override (omit = use ~/.codex/config.toml)",
    )
    parser.add_argument("--step")
    parser.add_argument(
        "--phase",
        choices=("DECOMPOSE", "CREATIVE", "QA", "BUGFIX", "SECURITY", "DONE", "PLAN", "IMPLEMENT", "HALT"),
        help="rewind target phase; board-sync may pass DONE/BUGFIX to force column",
    )
    parser.add_argument("--reason", default="manual halt")
    parser.add_argument("--payload")
    parser.add_argument("--schema")
    parser.add_argument("--timeout", type=int)
    parser.add_argument("--max-attempts", type=int)
    parser.add_argument("--max-steps", type=int)
    parser.add_argument("--backoff", type=float)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument(
        "--no-plan",
        action="store_true",
        help="board-docs: attach only prompt.md (skip plan.md)",
    )
    parser.add_argument(
        "--no-prompt",
        action="store_true",
        help="board-docs: attach only plan.md (skip prompt.md)",
    )
    parser.add_argument(
        "--file",
        action="append",
        dest="docs_files",
        default=[],
        help="project-docs: extra repo-relative file to publish (repeatable)",
    )
    parser.add_argument(
        "--folder",
        default=None,
        help="project-docs: Disk/pages folder name (default from config project_docs.folder_name)",
    )
    parser.add_argument(
        "--title",
        default="",
        help="board-sync: card title (skip prompt.md ## Board when set with --summary)",
    )
    parser.add_argument(
        "--summary",
        default="",
        help="board-sync: card description/summary (in-memory; no prompt.md required)",
    )
    return parser


def _print(value: object, as_json: bool = True) -> None:
    if as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(value)


def _project_transition(
    *,
    project_root: Path,
    epic_id: str,
    phase: str,
    role: str,
    kind: str | None = None,
    status: object | None = None,
    metadata: dict[str, object] | None = None,
    source: str = "transition",
):
    """Mirror every committed cursor transition to the external board."""
    if not epic_id:
        return None
    status_value = getattr(status, "value", status)
    phase_to_project = (
        "DONE"
        if phase == "DONE" or status_value == "complete"
        else phase
    )
    try:
        return project_after_transition(
            project_root=project_root,
            epic_id=epic_id,
            phase=phase_to_project,
            role=role,
            kind=kind,
        )
    except Exception as exc:
        # The local cursor is the source of truth; board projection is a
        # recoverable mirror and must not undo a committed transition.
        report = capture_exception(
            exc,
            operation="board_projection.transition",
            project_root=project_root,
            context={
                "epic_id": epic_id,
                "phase": phase_to_project,
                "role": role,
                "source": source,
            },
        )
        sys.stderr.write(
            f"Board projection error after {source}: {exc} "
            f"[diagnostic {report['error_id']}]\n"
        )
        return None


def _projection_fields(result) -> dict[str, object]:
    if result is None:
        return {}
    fields = {
        "projection_status": result.status,
        "projection_disabled_reason": result.disabled_reason,
    }
    if result.diagnostic_id:
        fields["projection_diagnostic_id"] = result.diagnostic_id
    if result.diagnostic_path:
        fields["projection_diagnostic_path"] = result.diagnostic_path
    if result.error:
        fields["projection_error"] = result.error
    return fields


def _project_cursor_transition(*, project_root: Path, cursor_before, cursor_after, transition=None, source: str):
    """Project a committed cursor change, including implicit boundary changes.

    At a roadmap boundary the old epic becomes DONE while the new cursor phase
    belongs to the next epic. Boundary hooks can commit that change before the
    session supervisor returns, so ``transition`` may be unavailable; the
    before/after cursors remain the source of truth in that case.
    """
    if (
        cursor_before is not None
        and cursor_after is not None
        and cursor_before.epic_id
        and cursor_after.epic_id
        and cursor_before.epic_id != cursor_after.epic_id
    ):
        from .runtime_prune import prune_dev_caches

        prune_dev_caches()
        completed_projection = _project_transition(
            project_root=project_root,
            epic_id=cursor_before.epic_id,
            phase="DONE",
            role=cursor_before.role,
            kind=cursor_before.kind,
            source=f"{source}:completed-epic",
        )
        active_projection = _project_transition(
            project_root=project_root,
            epic_id=cursor_after.epic_id,
            phase=cursor_after.phase,
            role=cursor_after.role,
            kind=cursor_after.kind,
            status=cursor_after.status,
            source=f"{source}:next-epic",
        )
        return active_projection, completed_projection

    if cursor_before is None or not cursor_before.epic_id:
        return None, None

    phase = transition.phase if transition is not None else cursor_after.phase
    status = transition.status if transition is not None else cursor_after.status
    metadata = transition.metadata if transition is not None else None
    projection = _project_transition(
        project_root=project_root,
        epic_id=cursor_before.epic_id,
        phase=phase,
        role=cursor_before.role,
        kind=cursor_before.kind,
        status=status,
        metadata=metadata,
        source=source,
    )
    return projection, None


def _project_finish_transition(*, project_root: Path, cursor_before, cursor_after, transition):
    """Project both sides when an explicit finish advances the roadmap."""
    return _project_cursor_transition(
        project_root=project_root,
        cursor_before=cursor_before,
        cursor_after=cursor_after,
        transition=transition,
        source="finish",
    )


def _print_step_banner(
    *,
    runtime: str,
    model: str,
    model_source: str,
    cursor,
    settings: LoopSettings,
    effort: str | None = None,
) -> None:
    print("\n┌─ loop session ─────────────────────────────────────────────")
    effort_label = effort if effort else "config"
    print(f"│ runtime: {runtime} | model: {model} | effort: {effort_label} | source: {model_source}")
    print(f"│ epic: {cursor.epic_id} | role: {cursor.role} | phase: {cursor.phase} | step: {cursor.step_id}")
    print(f"│ attempt: {cursor.attempt + 1} | session: {cursor.session_id}")
    heartbeat = f"{settings.status_heartbeat}s" if settings.status_heartbeat is not None else "off"
    idle = f"{settings.stream_idle_timeout}s" if settings.stream_idle_timeout is not None else "off"
    print(
        f"│ limits: timeout={settings.session_timeout}s | heartbeat={heartbeat} | "
        f"idle_timeout={idle} | "
        f"kill_grace={settings.session_kill_grace}s"
    )
    print("└────────────────────────────────────────────────────────────")


def _role_rules_dir(role: str) -> str:
    return role_rules_dir(role)


def _autonomy_contract(cursor) -> str:
    phase = str(getattr(cursor, "phase", "") or "").strip()
    return (
        "Working model (see .cursor/rules/shared/agent-autonomy.mdc):\n"
        "- HARD: preserve gate identity, declared write scope, canonical evidence/schema, "
        "and safe state transitions.\n"
        "- DEFAULT: the suggested Read order, commands, delegation and test order are starting "
        "points, not an algorithm. Choose a safer/effective alternative when needed.\n"
        "- AUTONOMY: diagnose the root cause and choose direct fix, targeted search, verify or "
        "delegation yourself; if you deviate, record `decision`, `why`, `verify`.\n"
        "- HARNESS FALLBACK: if a required repo-relative `.cursor/...` path is an unavailable "
        "Windows reparse link, read the equivalent canonical `$DEV_HUB/harness/cursor/...` file; "
        "do not replace or materialize the project link during phase work.\n"
        f"- ESCALATE only for a boundary reject, unsafe/out-of-scope action, or repeated "
        f"no-progress attempt in {phase}.\n\n"
    )


def _code_phase_bootstrap(cursor, project: Path) -> str:
    """Render a compact code-phase starting context."""
    role_rules = _role_rules_dir(cursor.role)
    mode = str(cursor.phase or "IMPLEMENT").strip().lower()
    bootstrap = ".cursor/rules/shared/_lean/implement-bootstrap.mdc"
    lean = f".cursor/rules/{role_rules}/isolation_rules/_lean/{mode}.mdc"
    workflow = f".cursor/rules/{role_rules}/workflow-{mode}.mdc"
    scope_lock = ".cursor/rules/shared/workflow-implement-scope-lock.mdc"
    active = project / "memory-bank" / "activeContext.md"
    epic = cursor.epic_id
    step = cursor.step_id
    role_mb = cursor.role
    recovery_cadence = (
        "RECOVERY CADENCE: if the current step already has partial, uncommitted work, preserve it. "
        "After the required bootstrap and first exact targeted test, use its concrete output as the "
        "next-action source: inspect only the immediate failing function, caller, or test when needed, "
        "then make the smallest patch and rerun that same test. Do not restart architecture discovery, "
        "redesign unrelated APIs, or broaden into later checkpoints while the current checkpoint is red. "
        "If a minimal patch cannot be made safely, report the exact boundary instead of emitting more "
        "design reasoning. "
    )
    recovery_directive = ""
    if int(getattr(cursor, "attempt", 0) or 0) > 0:
        recovery_directive = (
            "RECOVERY DIRECTIVE: a prior worker already exercised the shard commands. Preserve its partial work. "
            "Do not repeat broad architecture discovery or design a replacement system. Inspect at most the targeted "
            "test and its direct production call site, then patch a real production API and its contract test; rerun that "
            "same command. If the production file is absent, create only the smallest declared module/API needed by the "
            "current shard instead of searching unrelated domains. While that command is red, do not invoke "
            "implement-seed or inspect architecture, domain, or other-artifact files: compiler diagnostics name the next "
            "source to repair. A third diagnostic read or reasoning item without a file patch is no progress; make the "
            "smallest patch or report the exact boundary. For compilation failures from partial work, repair the named "
            "errors in source order before retrying the contract; never add or retain todo!/panic!/placeholder stubs as "
            "a substitute for the declared production behavior. "
        )
    return (
        f"Recommended starting context for code work (canonical reference: {bootstrap}; "
        "adapt the order when the current shard requires it): "
        f"1) Read {bootstrap}. "
        f"2) Read {active} and ONLY its load_now paths. "
        f"3) Read {lean} (Gates). "
        f"4) Read {scope_lock}. "
        f"5) Read the ## Hot path section of {workflow} "
        "(role delta only; do not load the full workflow file unless Hot path is missing/FAIL). "
        f"6) Read the current step shard for {step} under "
        f"memory-bank/{role_mb}/plan/{epic}/yaml/steps/ (or the exact load_now shard path); "
        "follow its plan_jumps (bounded), files:, verify:, checkpoints, tdd:, skills.impl. "
        "IMPLEMENT PROGRESS RULE: run the first exact targeted red test before any broad design work. "
        "A selected verify command that executes zero tests is red contract evidence, not a pass: "
        "add or repair that targeted contract test in the declared test scope before expanding design. "
        "A replacement test must exercise the declared production behavior and fail when that behavior is removed; "
        "fixture existence, string-content, or compile-only assertions are not contract evidence. "
        "Immediately after bootstrap, execute the shard `verify:` commands in listed order with no source "
        "or architecture read between green commands; stop at the first command that is red or executes zero tests. "
        "If every listed command is green but the shard still lacks declared behavior, the next mutation must be a "
        "targeted test that calls a real production API; allow at most one diagnostic read before that mutation. "
        "Once every listed command is green, do not re-plan the whole API: inspect the targeted test and its direct "
        "production call site, then make the smallest test or production patch in that same turn. More than two "
        "consecutive reasoning items without a patch or an exact boundary is no-progress and must be avoided. "
        "When every shard command is green, write the required implement artifact and spawn the mandatory verifier; "
        "do not invent extra architecture to pre-empt the verifier. The verifier is the next independent challenge to "
        "weak evidence and must route any remaining concrete repair through the kernel. "
        "Do not infer or add serialization/parsing merely from a fixture extension unless the failing contract calls it. "
        "After any green checkpoint, execute the next unverified command from the current shard before "
        "speculative API or architecture exploration; work only the first command that is red or executes zero tests. "
        "`skills.impl` is an allowlist, not a batch-read requirement: read one listed skill only when "
        "the current failing test/compiler diagnostic needs it, then apply one minimal patch in the declared "
        "files scope and rerun that test. Do not read multiple skills, design the whole solution, or emit a "
        "second consecutive reasoning item after the first red test before a patch. "
        "Start scoped, but expand search or verification when the diagnosis requires it; "
        "record the reason in the handoff. Prefer targeted tests before a full suite, "
        "and use the current step verify/checkpoints as the acceptance source. "
        f"{recovery_cadence}"
        f"{recovery_directive}"
        f"Browser scope is a machine-checked boundary: any full scripts/run_browser_qa.py command must include "
        f"--epic {epic} and exactly the journey registered for this epic; never run the shared "
        "A11/A12/A13/A14 suite and never copy a journey from another epic. "
        f"Full suite is normally QA-owned, unless the shard explicitly requires it. "
        "After bootstrap: make the requested changes. "
        f"The implement artifact belongs under memory-bank/{role_mb}/implement/{epic}/ "
        "without an implement- prefix on the epic directory. "
    )


def _security_phase_bootstrap(cursor, project: Path) -> str:
    """Render a compact SECURITY starting context."""
    role_rules = _role_rules_dir(cursor.role)
    role = str(cursor.role or "app").strip().upper()
    workflow = f".cursor/rules/{role_rules}/workflow-security.mdc"
    lean_shared = ".cursor/rules/shared/_lean/security.mdc"
    lean_role = f".cursor/rules/{role_rules}/isolation_rules/_lean/security.mdc"
    epic_paths = ".cursor/rules/shared/workflow-security-epic.mdc"
    active = project / "memory-bank" / "activeContext.md"
    epic = cursor.epic_id
    step = cursor.step_id
    role_mb = cursor.role
    return (
        f"Recommended SECURITY starting context (use {workflow} as the phase source; "
        "do not use implement-bootstrap for this audit): "
        f"1) Read {workflow} — section C SECURITY execute is SoT. "
        f"2) Read {lean_shared} and {lean_role} (Gates). "
        f"3) Read {epic_paths} (path rule: epic → only security/implement/…/aNN-*.yaml). "
        f"4) Read {active} and ONLY its load_now paths. "
        f"5) Read the current decompose step shard for {step} under "
        f"memory-bank/{role_mb}/security/plan/{epic}/yaml/steps/ "
        "(or the exact load_now shard path); follow audit_surface, scope, threats, checkpoints, "
        "and Audit skills listed on the step — Read those SKILL.md paths before auditing. "
        f"6) Write/update findings only in memory-bank/{role_mb}/security/implement/{epic}/"
        f"{step}-*.yaml (schema: epic-security/v1). "
        f"Run {role} SECURITY for {epic} step {step}: audit only; code_changed: no. "
        "Start with the listed scope. Expand evidence reads when the threat model requires it and "
        "record the decision. Do not edit production code from SECURITY; keep findings in the "
        "epic YAML tree rather than dual-writing a root audit. "
        "Before completion: spawn verify-security. An accepted gate outcome=pass "
        "atomically completes this security step; do not call loop.py finish afterward. "
    )


def _qa_phase_bootstrap(cursor, project: Path) -> str:
    """Render a compact QA starting context and acceptance contract."""
    role_rules = _role_rules_dir(cursor.role)
    role = str(cursor.role or "app").strip().upper()
    lean = harness_reference(
        project, f".cursor/rules/{role_rules}/isolation_rules/_lean/qa.mdc"
    )
    workflow = harness_reference(project, f".cursor/rules/{role_rules}/workflow-qa.mdc")
    role_core = harness_reference(project, ".cursor/rules/shared/role-core-contract.mdc")
    catalog = harness_reference(project, ".cursor/templates/qa/test-catalog.yaml")
    active = project / "memory-bank" / "activeContext.md"
    epic = cursor.epic_id
    bootstrap = (
        f"Recommended QA starting context (phase boundary: {lean}; do not use "
        "implement-bootstrap for QA): "
        f"1) Read {lean} (Gates). "
        f"2) Read {active} and ONLY its load_now paths. "
        f"3) Read the ## Hot path section of {workflow} "
        "(role delta only; full workflow only on FAIL / missing Hot path). "
        f"4) Read {role_core} §§Environment bootstrap and Runtime self-sufficiency. "
        f"5) Read {catalog}. "
        "Read these paths independently and use their exact `.mdc` names; a missing optional path must not abort the remaining bootstrap reads. "
        "Start with the listed context and expand it when the lane diagnosis requires more evidence. "
        "Do not use a missing credential/seed as a green result; solve it directly or delegate "
        "to runtime-bootstrap when that is the safer route. "
    )
    appetite = (
        "APPETITE CUT (HARD): if decompose-index appetite.cut_list defers live peer "
        "wire / wire_journey, charter and lanes must mark wire_journey "
        "not_applicable|skipped — FORBIDDEN required+blocked wire on closing QA; "
        "kernel rejects qa_wire_blocked_conflicts_appetite_cut. "
        "MERGE BLOCKERS (HARD): after accepted verify-qa FAIL/BLOCKED, open "
        "bugfix-queue must have one active item per gate blocker before finish --step QA "
        "(bugfix_queue_blockers_incomplete); do not route BUGFIX one defect at a time. "
    )
    reqa = (
        "RE-QA AFTER BUGFIX (HARD): read closed/open bugfix-queue.yaml first "
        "(status + verification/evidence = what is already fixed). "
        "Ignore existing qa-*.yaml qa_result/blockers as SoT — do not copy or edit the "
        "pre-BUGFIX file to finish. Re-run the charter once, then write a NEW qa-*.yaml "
        "(new filename) only from this run. Kernel rejects PASS and fail→BUGFIX while "
        "latest qa path/digest still matches the BUGFIX baseline. "
        "FORBIDDEN invent qa_live_smoke_not_pass / 'boundary rejected PASS' from prior "
        "qa-*.yaml — that path is allowed ONLY when THIS session has a real "
        "qa_product_failure_required / boundary reject event. "
        "If wire absorbs live_smoke in diff_aware/quick → live_smoke.status must be "
        "n/a|skipped|not_applicable (NOT fail). If live_smoke is claimed pass → use "
        "current typed evidence_file, never copy an old fail status. "
    )
    return (
        bootstrap
        + appetite
        + f"Run APP QA for {epic}. Acceptance contract: "
        + reqa
        + "1) Freeze the mixed charter: backend, frontend_build, and either wire_journey "
            "(feature journey) or browser+live_smoke — do not require login-browser and wire together "
            "in diff_aware/quick; absorb live_smoke into wire preflight when wire is required. "
            "1b) Set suite_scope: app_lanes in the app-qa/v1 artifact; APP QA never uses "
            "suite_scope: full. "
            "1c) If a runtime lane rewrites an evidence_file already referenced by BUGFIX, "
            "the BUGFIX preflight/gate automatically refreshes its typed anchors before finish QA. "
            f"1a) Build test_plan from {catalog} and the current "
            "implement shard/contract/diff; account for every catalog item as selected, "
            "not_applicable with a reason, or not_run with a next action. Keep concrete "
            "commands and runtime details in shards, stack profiles, and lanes. For every "
            "changed production module, include its dedicated regression test module in the "
            "backend command, even when that test file itself is unchanged. Before the backend "
            "lane inspect git diff --name-only and git status --short: each scoped changed "
            "tests/test_*.py must be explicitly named in that command. A foreign-scope exclusion "
            "requires a recorded reason and cannot be claimed as PASS coverage. "
            "2) Run every required lane as separate parent-owned evidence; suite_wrong_stack "
            "does not reject the backend+frontend mix inside APP. "
            "3) Write ONE NEW app-qa/v1 qa-*.yaml with qa_result=pass|fail|blocked before verify-qa; "
            "the verifier emits its separate loop-result/v1 envelope. "
            "3b) Runtime gap on a required lane (login seed/credentials/deps/service/"
            "fake-provider): solve it in scope or use agent_type=runtime-bootstrap (≤2), then "
            "re-run that lane before verify-qa. "
            "After ≤2 bootstrap cycles, if lane still red or parent-visible activation still missing "
            "(false done counts): FORBIDDEN more bootstrap/verify-qa chase; "
            "bugfix-queue runtime_bootstrap_failed + finish QA → APP BUGFIX. "
            "3c) Anti-duplication: wire_journey must be authenticated feature journey "
            "(FORBIDDEN --smoke-only as wire). When wire is required, skip separate login-browser "
            "and (diff_aware/quick) live_smoke acceptance with absorbed_* reasons "
            "(live_smoke/browser status n/a|skipped|not_applicable is valid on PASS — not a product fail). "
            "test_plan.selected = lane-mapped only; absorbed catalog ids → not_applicable. "
            "4) product fail|blocked after bootstrap → open app bugfix-queue + write fail|blocked qa, then run the initial verify-qa gate once. "
            "After an accepted FAIL/BLOCKED, a route-ready queue moves QA to BUGFIX atomically. "
            "A route-ready queue is routed to BUGFIX atomically; do not respawn verify-qa for the same accepted result. "
            "If the queue is not route-ready, "
            "fix it and call finish --step QA once. If THIS session's boundary already rejected a claimed PASS as product failure "
            "(qa_product_failure_required event — NOT a prior qa-*.yaml story), "
            "FORBIDDEN re-run verify-qa/gate-repair — call finish --step QA once → APP BUGFIX "
            "(bugfix-fix×≤3). FORBIDDEN claim PASS/готово after PASS was NOT accepted. "
            "FORBIDDEN open a new BF item for a blocker already done/cancelled in bugfix-queue "
            "when this-run lanes + evidence are green. "
            "5) qa_result=pass → spawn verify-qa for accepted outcome=pass, then spawn agent_type=context-sync for sync outcome=done "
            "(update techContext/productContext/systemPatterns only; FORBIDDEN create context-sync/ or sync-*.md); "
            "context-sync done atomically finishes APP QA → DONE/next epic, so the parent must not call finish afterward. "
        "No separate integration phase. FORBIDDEN: finish APP QA before context-sync result. "
    )


def _bugfix_phase_bootstrap(cursor, project: Path) -> str:
    """Render a compact BUGFIX starting context and queue contract."""
    role_rules = _role_rules_dir(cursor.role)
    role = str(cursor.role or "app").strip().upper()
    lean = f".cursor/rules/{role_rules}/isolation_rules/_lean/bugfix.mdc"
    workflow = f".cursor/rules/{role_rules}/workflow-bugfix.mdc"
    scope_lock = ".cursor/rules/shared/workflow-implement-scope-lock.mdc"
    active = project / "memory-bank" / "activeContext.md"
    epic = cursor.epic_id
    return (
        f"Recommended BUGFIX starting context (phase boundary: {lean}; adapt the order "
        "when root-cause diagnosis needs it): "
        f"1) Read {lean} (Gates). "
        f"2) Read {active} and ONLY its load_now paths. "
        f"3) Read {scope_lock}. "
        f"4) Read the ## Hot path section of {workflow} "
        "(role delta only; full workflow only on FAIL / missing Hot path). "
        "5) Read the open bugfix-queue.yaml + source QA artifact from load_now. "
        "Start with the queue and source QA artifact. Expand diagnosis when needed, but keep writes "
        "inside the current queue item scope and record any scope decision. "
        f"Run {role} BUGFIX for {epic}. "
        + _bugfix_swarm_protocol(cursor, project)
    )


def _decompose_phase_bootstrap(cursor, project: Path) -> str:
    """Render a compact DECOMPOSE starting context and promotion contract."""
    role_rules = _role_rules_dir(cursor.role)
    role = str(cursor.role or "app").strip().upper()
    lean = f".cursor/rules/{role_rules}/isolation_rules/_lean/decompose.mdc"
    workflow = f".cursor/rules/{role_rules}/workflow-decompose.mdc"
    skills_load = ".cursor/rules/shared/_lean/decompose-skills-load.mdc"
    active = project / "memory-bank" / "activeContext.md"
    epic = cursor.epic_id
    plan = project / "memory-bank" / cursor.role / "plan" / epic / "md" / "plan.md"
    return (
        f"Recommended DECOMPOSE starting context (phase boundary: {lean}; Policy lazy "
        "bodies stay on-trigger only): "
        f"1) Read {lean} (Gates). "
        f"2) Read {active} and ONLY its load_now paths. "
        f"3) Read the ## Hot path section of {workflow} "
        "(role delta only; full workflow only on FAIL / missing Hot path). "
        f"4) Read {skills_load} (copy skill paths into steps; do not Read SKILL bodies now). "
        f"5) Read the plan at {plan}. "
        "Start with the plan and current shard. Expand exploration when coverage requires it, "
        "but do not write production code in DECOMPOSE. "
        f"Run {role} DECOMPOSE for plan {epic}. "
        "Create yaml/decompose-index.yaml + yaml/steps/sNN-*.yaml (L1→1 / L2→2 / L3→3 sNN_cap). "
        "Prefer single-quoted or block scalars for rg patterns. One index step ↔ one steps file. "
        "For APP, first run `python3 $DEV_HUB/bin/loop.py preflight --project \"$PROJECT_ROOT\" "
        f"--epic {epic} --role app --json`; fix every failed check before spawning the gate. "
        "Before promotion, use verify-decompose with ALLOW READ: plan + index + shards. "
        "The agent performs both structural and semantic/traceability checks; its PASS "
        "atomically promotes DECOMPOSE → IMPLEMENT/CREATIVE and ends this parent session; "
        "do not call loop.py finish after the gate. "
        "No separate user review phase. Do not write production code. "
    )


def _creative_phase_bootstrap(cursor, project: Path) -> str:
    """Render a compact CREATIVE starting context and design contract."""
    role_rules = _role_rules_dir(cursor.role)
    role = str(cursor.role or "app").strip().upper()
    lean = f".cursor/rules/{role_rules}/isolation_rules/_lean/creative.mdc"
    workflow = f".cursor/rules/{role_rules}/workflow-creative.mdc"
    active = project / "memory-bank" / "activeContext.md"
    epic = cursor.epic_id
    step = cursor.step_id
    return (
        f"Recommended CREATIVE starting context (phase boundary: {lean}; adapt the order "
        "when the design problem needs it): "
        f"1) Read {lean} (Gates). "
        f"2) Read {active} and ONLY its load_now paths. "
        f"3) Read the ## Hot path section of {workflow} "
        "(role delta only; full workflow only on FAIL / missing Hot path). "
        f"4) Read the current work shard for {step} from load_now "
        "(needs_creative CR text + plan_contract / bounded jumps only). "
        "Start with the current design shard. Expand exploration when needed; do not write "
        "production code or spawn a verification gate from CREATIVE. "
        f"Run {role} CREATIVE for plan {epic} step {step}. "
        "Resolve the open design CR (needs_creative) for this work shard: write "
        f"memory-bank/{cursor.role}/creative/{epic}/creative-*.md, then rewire the shard to "
        "`needs_creative: yes (CR-…) — **closed**` (index `yes (CR-…) ✅`) and keep the same "
        "step pending — do not mark it completed and do not write production code. "
        "FORBIDDEN: spawn verify agents for CREATIVE. Finish only after the gate is closed. "
    )


def _recovery_phase_context(cursor, project: Path) -> str:
    """Render phase source references without restoring the normal phase route.

    GATE CLOSE continues the phase route in the same step life. Domain context
    stays: a gate-repair worker still needs the QA evidence contract, but must
    not receive the normal instruction to spawn verify-qa. Keep these references
    read-only and limited to the phase gate, workflow hot path, and active context.
    """
    role_rules = _role_rules_dir(cursor.role)
    phase = str(cursor.phase or "").strip().upper()
    phase_names = {
        "DECOMPOSE": "decompose",
        "CREATIVE": "creative",
        "IMPLEMENT": "implement",
        "TASK": "task",
        "REFACTOR": "refactor",
        "SECURITY": "security",
        "BUGFIX": "bugfix",
        "QA": "qa",
    }
    phase_name = phase_names.get(phase)
    if phase_name is None:
        return ""

    lean = f".cursor/rules/{role_rules}/isolation_rules/_lean/{phase_name}.mdc"
    workflow = f".cursor/rules/{role_rules}/workflow-{phase_name}.mdc"
    active = project / "memory-bank" / "activeContext.md"
    return (
        "MANDATORY PHASE CONTEXT (read-only; GATE CLOSE CONTRACT remains authoritative):\n"
        f"1) Read {lean} (phase Gates).\n"
        f"2) Read only the ## Hot path section of {workflow}.\n"
        f"3) Read {active} and only its load_now paths.\n"
        "These files provide domain, evidence, and scope context only. The next "
        "worker below follows GATE CLOSE CONTRACT in the same step life.\n"
    )


def _recovery_phase_bootstrap(cursor, project: Path, route: RecoveryRoute) -> str:
    """Same GATE CLOSE CONTRACT: one required worker for the live step event."""
    action = (
        "Fix the concrete accepted blockers in parent or scoped IMPLEMENT workers, then spawn"
        if route.event_name == "verdict_recorded"
        else "Write a new QA artifact, then spawn"
        if route.event_name == "qa_gate_repair_required" and route.agent_id == "verify-qa"
        else "Spawn"
    )
    return _autonomy_contract(cursor) + _recovery_phase_context(cursor, project) + (
        "GATE CLOSE CONTRACT (continue this step — one life):\n"
        f"1) Stay on {cursor.phase}/{cursor.step_id}. Do not restart the phase, call finish, "
        "or invent a parallel route.\n"
        f"2) Current gate event: {route.reason}.\n"
        f"3) {action} exactly one agent_type={route.agent_id} with fork_context=false and the live "
        f"GATE_IDENTITY session_id={cursor.session_id} epic_id={cursor.epic_id} "
        f"step_id={cursor.step_id}.\n"
        "4) Wait for the boundary-accepted result. Kernel picks the next GATE CLOSE step "
        "(fix blockers → verify, or PASS advances).\n"
        "5) If the child fence is rejected, re-emit the same required worker with the correction; "
        "continue in the same step life.\n"
    )


def _phase_instruction(cursor, project: Path, engine: LoopEngine | None = None) -> str:
    epic = cursor.epic_id
    if engine is not None and not (
        cursor.phase == "QA" and engine.qa_context_sync_pending(cursor)
    ):
        recovery_route = resolve_recovery_route(engine, cursor)
        if recovery_route is not None:
            if recovery_route.action in {
                RecoveryAction.ROUTE_BUGFIX,
                RecoveryAction.WRITE_QA_FAILURE_AND_ROUTE_BUGFIX,
            }:
                return _autonomy_contract(cursor) + _gate_recovery_prompt(cursor, engine)
            return _recovery_phase_bootstrap(cursor, project, recovery_route)
    if cursor.phase == "DECOMPOSE":
        return _autonomy_contract(cursor) + _decompose_phase_bootstrap(cursor, project)
    if cursor.phase == "CREATIVE":
        return _autonomy_contract(cursor) + _creative_phase_bootstrap(cursor, project)
    if cursor.phase in {"IMPLEMENT", "TASK", "REFACTOR"}:
        return _autonomy_contract(cursor) + _code_phase_bootstrap(cursor, project)
    if cursor.phase == "SECURITY":
        return _autonomy_contract(cursor) + _security_phase_bootstrap(cursor, project)
    if cursor.phase == "BUGFIX":
        return _autonomy_contract(cursor) + _bugfix_phase_bootstrap(cursor, project)
    if cursor.phase == "QA":
        if engine is not None and engine.qa_context_sync_pending(cursor):
            return _autonomy_contract(cursor) + (
                f"verify-qa outcome=pass is already accepted for {epic}. Do not spawn verify-qa again.\n"
                + _context_sync_parent_pack(project, cursor)
                + "Before spawning, replace the DELTA/ALLOW WRITE placeholders with the actual bounded pack. "
                "Spawn exactly one agent_type=context-sync with fork_context=false, let it update "
                "root canon only, and do not call finish; "
                "a valid done result atomically completes QA and ends this parent session. "
                "FORBIDDEN create memory-bank/*/context-sync/ or sync-*.md. "
                "The final response MUST contain exactly one fenced JSON object: opening fence "
                "```json, schema loop-result/v1, and closing fence ```; emit no bare JSON "
                "and no prose outside the fence. Emit loop-result/v1 kind=sync with outcome done|fail "
                "and payload={}. "
            )
        return _autonomy_contract(cursor) + _qa_phase_bootstrap(cursor, project)
    return _autonomy_contract(cursor) + "Read the canonical YAML queue and current phase artifact. Complete the phase contract. "



def _bugfix_open_item_ids(project: Path, role: str, epic_id: str) -> list[str]:
    path = bugfix_queue_path(project, role, epic_id)
    payload = phase_payload(path)
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    open_ids: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip().lower()
        if status not in {"open", "in_progress"}:
            continue
        item_id = str(item.get("id") or "").strip()
        if item_id:
            open_ids.append(item_id)
    return open_ids


def _bugfix_swarm_protocol(cursor, project: Path) -> str:
    queue = bugfix_queue_path(project, cursor.role, cursor.epic_id)
    try:
        queue_rel = str(queue.relative_to(project))
    except ValueError:
        queue_rel = str(queue)
    open_ids = _bugfix_open_item_ids(project, cursor.role, cursor.epic_id)
    open_line = ", ".join(open_ids) if open_ids else "(read queue)"
    return (
        f"BUGFIX acceptance: close all open/in_progress items in {queue_rel}; current items: {open_line}. "
        "Queue items are the status SoT and the accepted verify-bugfix PASS atomically advances "
        "BUGFIX to re-QA.\n"
        "ROOT-CAUSE OUTCOME: diagnose the real blocker. Choose a direct fix or delegate; "
        "delegation is optional. Keep ALLOW WRITE to concrete root-cause paths (≤10) and one "
        "queue item per child.\n"
        "Runtime gap: solve it directly when safe or use runtime-bootstrap (≤2). Evidence reclassify: "
        "fresh evidence wins over item.class; reclassify product/harness/probe/host_resource_collision "
        "instead of repeating a runtime route. Host resource collision: preferred localhost host-port "
        "held by a foreign process → remap published 127.0.0.1 port + sync compose/contract/smoke/tests "
        "in ALLOW WRITE; FORBIDDEN NEED_HUMAN only to free that port or stop an unrelated container. "
        "Signals scope_expand_required:, runtime_bootstrap_required: and "
        "harness_probe_required: require a new diagnosis or scope decision before retry.\n"
        "Budget exhausted: reclassify once; if the root is in scope, fix directly or use "
        "bugfix-fix. If it is outside scope, mark the item blocked + NEED_HUMAN.\n"
        "Queue coherence (KERNEL): update items[] first, keep verification/report mirrors aligned, "
        "and use evidence timestamps for done_at/last_run_at. Run check-bugfix-queue before the gate.\n"
        "VERIFY ladder (DEFAULT): prefer targeted verification; run full browser/live checks when "
        "acceptance requires them. Anti-thrash (KERNEL): do not repeat the same diagnosis/cage "
        "without progress.\n"
        "Optional child template:\n"
        "  agent_type=bugfix-fix | QUEUE_ITEM=<id> | ALLOW WRITE=<root-cause paths> | VERIFY=<command>\n"
        "When all items are terminal and the queue check is green, use verify-bugfix. "
        "Accepted verify-bugfix outcome=pass atomically advances BUGFIX to re-QA; do not call finish again for BUGFIX."
    )


def _phase_gate_agent(phase: str) -> str | None:
    return LoopEngine._required_gate_agent(phase)


def _relative_paths(project: Path, paths: list[Path]) -> str:
    values: list[str] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            # Preserve the project-visible path for symlinked harness files
            # (for example, product/.cursor/templates -> dev-hub/harness).
            value = path.absolute().relative_to(project.absolute()).as_posix()
        except ValueError:
            try:
                value = path.resolve().relative_to(project.resolve()).as_posix()
            except ValueError:
                value = str(path.resolve())
        if value not in values:
            values.append(value)
    return "\n".join(f"- {value}" for value in values)


def _qa_prompt_items(payload: dict[str, object], key: str) -> list[str]:
    value = payload.get(key)
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if isinstance(item, (str, int, float)) and str(item).strip()]


def _qa_prompt_value(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if value is None:
        return "missing: parent must provide this QA section"
    if isinstance(value, (dict, list)):
        rendered = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    else:
        rendered = str(value).strip()
    return rendered[:12000] or "missing: parent must provide this QA section"


def _qa_lane_prompt_lines(payload: dict[str, object]) -> list[str]:
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        return []

    def lane_value(value: object) -> str:
        if value is None:
            return "<missing>"
        if isinstance(value, (dict, list)):
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        else:
            rendered = str(value).strip()
        return rendered[:4000] or "<empty>"

    rendered: list[str] = []
    for lane in lanes:
        if not isinstance(lane, dict):
            continue
        lane_id = str(lane.get("id") or "<missing>").strip()
        required = str(lane.get("required") if lane.get("required") is not None else "<missing>").strip()
        status = str(lane.get("status") or "<missing>").strip()
        command = lane_value(lane.get("command"))
        evidence = lane_value(lane.get("evidence"))
        notes = lane_value(lane.get("notes"))
        rendered.append(
            f"- lane={lane_id} required={required} status={status} "
            f"command={command} evidence={evidence} notes={notes}"
        )
    return rendered


def _qa_evidence_refs(payload: dict[str, object]) -> list[str]:
    references: list[str] = []

    def add(value: object) -> None:
        reference = evidence_file_ref(value)
        if reference and reference not in references:
            references.append(reference)

    for section_name in ("live_smoke", "browser"):
        add(payload.get(section_name))

    lanes = payload.get("lanes")
    if isinstance(lanes, list):
        for lane in lanes:
            if not isinstance(lane, dict):
                continue
            add(lane)
            add(lane.get("evidence"))

    coverage_map = payload.get("coverage_map")
    if isinstance(coverage_map, list):
        for row in coverage_map:
            add(row)

    test_plan = payload.get("test_plan")
    if isinstance(test_plan, dict):
        for group_name in ("selected", "not_run"):
            entries = test_plan.get(group_name)
            if not isinstance(entries, list):
                continue
            for row in entries:
                add(row)
    return references


def _project_path_label(project: Path, path: Path) -> str:
    try:
        return path.absolute().relative_to(project.absolute()).as_posix()
    except ValueError:
        try:
            return path.resolve().relative_to(project.resolve()).as_posix()
        except ValueError:
            return str(path.resolve())


def _context_sync_parent_pack(project: Path, cursor) -> str:
    qa_artifacts = phase_artifacts(project, cursor.role, cursor.epic_id, "qa")
    qa_path = qa_artifacts[-1] if qa_artifacts else None
    qa_payload = phase_payload(qa_path) if qa_path is not None else None
    evidence_lines = (
        [f"- {_project_path_label(project, qa_path)}"] if qa_path is not None else ["- <missing accepted qa-*.yaml>"]
    )
    if isinstance(qa_payload, dict):
        for reference in _qa_evidence_refs(qa_payload):
            candidate = Path(reference)
            evidence_lines.append(f"- {_project_path_label(project, candidate if candidate.is_absolute() else project / candidate)}")
    return (
        "Context-sync parent pack (required before spawning the worker):\n"
        "agent_type=context-sync\n"
        f"GATE_IDENTITY session_id={cursor.session_id} epic_id={cursor.epic_id} step_id={cursor.step_id}\n"
        "Copy these exact GATE_IDENTITY values into the result envelope; never derive or reuse session_id.\n"
        f"EPIC_ID: {cursor.epic_id}\n"
        f"ROLE: {cursor.role}\n"
        f"QA:\n{evidence_lines[0]}\n"
        "DELTA:\n"
        "- parent must provide ≤8 bullets of durable canon delta only "
        "(stack/topology/product wedge/pattern). NOT QA PASS prose, AC/lanes, "
        "pytest counts, journey IDs, evidence paths, BF lists\n"
        "- if nothing durable changed → DELTA: none → worker must no-op all root canon\n"
        "EVIDENCE:\n"
        + "\n".join(evidence_lines)
        + "\nALLOW WRITE:\n"
        "- include techContext.md / productContext.md / systemPatterns.md "
        "ONLY when DELTA names a durable change for that file; otherwise omit "
        "(worker no-ops missing files)\n"
        "- FORBIDDEN: create memory-bank/*/context-sync/ or sync-*.md\n"
        "- FORBIDDEN: append QA chronicle into techContext.md or productContext.md; "
        "evidence SoT stays in qa-*.yaml\n"
        "- no product code, plan, QA rerun, or roadmap paths\n"
    )


def _normalize_recovery_handoff(cursor, engine: LoopEngine, blockers: list[str]) -> BlockerHandoff:
    """Resolve verifier rows before exposing them to the parent repair prompt."""

    try:
        return normalize_blocker_handoff(
            blockers,
            project=engine.paths.project,
            role=cursor.role,
            epic_id=cursor.epic_id,
            kind=getattr(cursor, "kind", "feature") or "feature",
        )
    except (FileNotFoundError, ValueError, OSError):
        # GATE CLOSE blocker text must remain available even while the plan tree
        # itself is missing. The verifier's exact rows are still safer than a
        # guessed product target in that case.
        return BlockerHandoff(repair_rows=tuple(blockers))


def _machine_handoff_prompt(handoff: BlockerHandoff) -> str:
    if not handoff.protocol_rows:
        return ""
    lines = [
        "\nMACHINE HANDOFF DIAGNOSTIC (do not pass these rows to gate-repair):",
        *[f"- {row}" for row in handoff.protocol_rows],
        "These rows describe a malformed parent prompt (directory/legacy SoT path), not a product edit.",
        "The parent must rebuild ALLOW READ from the concrete current-epic paths below.",
    ]
    if handoff.canonical_paths:
        lines.append("MACHINE-CANONICAL PATHS (one concrete file per line):")
        lines.extend(f"- {path}" for path in handoff.canonical_paths)
    return "\n".join(lines) + "\n"


def _qa_gate_context(
    project: Path,
    cursor,
    *,
    ignore_prior_artifact: bool = False,
) -> tuple[list[str], list[Path]]:
    role = str(getattr(cursor, "role", "") or "").strip().lower()
    default_suite_scope = "app_lanes" if role == "app" else "full"
    qa_artifacts = phase_artifacts(project, cursor.role, cursor.epic_id, "qa")
    qa_path = qa_artifacts[-1] if qa_artifacts else None
    # After BUGFIX→QA the on-disk latest qa-*.yaml is the frozen baseline, not this-run SoT.
    # FORBIDDEN inject its verdict/blockers/browser into the parent/verify-qa prompt.
    if ignore_prior_artifact:
        return [
            f"suite_scope: {default_suite_scope}",
            *(["QA role: app", "APP QA contract: suite_scope must be app_lanes; explicit full is invalid."] if role == "app" else []),
            "Prior qa-*.yaml is BUGFIX baseline — NOT SoT for this run; write ONE NEW qa-*.yaml before verify-qa.",
            "Suite results:",
            "- missing: parent must provide the exact suite command and observed result",
            "CHECKLIST_REF invalid: write a new phase-owned QA artifact before PASS.",
        ], []
    payload = phase_payload(qa_path) if qa_path is not None else None
    if qa_path is None or payload is None:
        return [
            f"suite_scope: {default_suite_scope}",
            *(["QA role: app", "APP QA contract: suite_scope must be app_lanes; explicit full is invalid."] if role == "app" else []),
            "Suite results:",
            "- missing: parent must provide the exact suite command and observed result",
            "CHECKLIST_REF invalid: write a parseable phase-owned QA artifact before PASS.",
        ], [qa_path] if qa_path is not None else []

    verify_scope = str(payload.get("verify_scope") or "full").strip().lower()
    suite_scope = str(
        payload.get("suite_scope")
        or ("app_lanes" if role == "app" else ("targeted" if verify_scope == "prior_only" else "full"))
    ).strip().lower()
    lines = [f"suite_scope: {suite_scope}"]
    if role == "app":
        lines.extend(
            [
                "QA role: app",
                "APP QA contract: suite_scope must be app_lanes; explicit full is invalid.",
            ]
        )
    lines.append("Suite results:")
    if suite_scope == "app_lanes":
        lanes = _qa_lane_prompt_lines(payload)
        lines.extend(lanes or ["- missing: parent must provide every required lane with status, command, and evidence"])
    else:
        suite = _qa_prompt_items(payload, "suite")
        lines.extend(f"- {item}" for item in suite or ["missing: parent must provide the suite command(s) and observed result"])
    lines.append(
        checklist_prompt_block(
            project,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=getattr(cursor, "step_id", "QA"),
            agent_id="verify-qa",
            kind=getattr(cursor, "kind", "feature") or "feature",
        )
    )
    evidence_paths: list[Path] = [qa_path]
    catalog_path = project / ".cursor/templates/qa/test-catalog.yaml"
    if not catalog_path.is_file():
        catalog_path = Path(__file__).resolve().parents[2] / "harness/cursor/templates/qa/test-catalog.yaml"
    if catalog_path.is_file():
        evidence_paths.append(catalog_path)
    for reference in _qa_evidence_refs(payload):
        candidate = Path(reference)
        evidence_paths.append(candidate if candidate.is_absolute() else project / candidate)
    return lines, evidence_paths


def _bugfix_gate_paths(project: Path, role: str, epic_id: str) -> tuple[list[Path], bool]:
    """Pack the bounded evidence set required by verify-bugfix.

    The verifier needs the queue, its report, the source QA artifact, and the
    concrete files named by the queue. Plan/index shards are not part of this
    gate contract and can make ALLOW READ exceed the protocol limit.
    """
    queue_path = bugfix_queue_path(project, role, epic_id)
    paths: list[Path] = []
    seen: set[str] = set()

    def add(path: Path | None) -> None:
        if path is None or len(paths) >= 10:
            return
        resolved = path.resolve()
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            paths.append(path)

    add(queue_path)
    payload = phase_payload(queue_path)
    if isinstance(payload, dict):
        verification = payload.get("verification")
        evidence_path = evidence_file_ref(verification)
        if evidence_path:
            candidate = Path(evidence_path)
            add(candidate if candidate.is_absolute() else project / candidate)
        items = payload.get("items")
        if isinstance(items, list):
            for item in items:
                evidence_path = evidence_file_ref(item)
                if evidence_path:
                    candidate = Path(evidence_path)
                    add(candidate if candidate.is_absolute() else project / candidate)
    reports = bugfix_report_paths(project, role, epic_id)
    for report in reports:
        add(report)

    if isinstance(payload, dict):
        source_qa = payload.get("source_qa")
        if isinstance(source_qa, str) and source_qa.strip():
            source_path = Path(source_qa.strip())
            add(source_path if source_path.is_absolute() else project / source_path)

    for report in reports:
        try:
            report_lines = report.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        in_target_section = False
        for line in report_lines:
            normalized = line.strip().lower()
            if "target files" in normalized or normalized in {"## changed files", "### changed files"}:
                in_target_section = True
                continue
            if in_target_section and normalized.startswith("#"):
                in_target_section = False
            if not in_target_section or not line.lstrip().startswith("-"):
                continue
            for target in re.findall(r"`([^`]+)`", line):
                if "/" not in target or target.startswith(("http://", "https://")):
                    continue
                target_path = Path(target.strip())
                add(target_path if target_path.is_absolute() else project / target_path)

    if isinstance(payload, dict):
        items = payload.get("items")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                targets = item.get("targets")
                if not isinstance(targets, list):
                    continue
                for target in targets:
                    if isinstance(target, str) and target.strip():
                        target_path = Path(target.strip())
                        add(target_path if target_path.is_absolute() else project / target_path)

    return paths, bool(reports)


def _gate_protocol(
    cursor,
    project: Path,
    gate_agent: str | None,
    *,
    engine: LoopEngine | None = None,
) -> str:
    if not gate_agent:
        raise ValueError(
            "gate_agent is required for managed gate protocol; "
            "legacy/CREATIVE paths must not invent a parent-driven gate"
        )
    kind = getattr(cursor, "kind", "feature") or "feature"
    plan = plan_path(project, cursor.role, cursor.epic_id, kind=kind)
    index = index_path(project, cursor.role, cursor.epic_id, kind=kind)
    paths: list[Path] = [index, plan]
    try:
        queue = load_queue(project, cursor.role, cursor.epic_id, kind=kind)
    except (FileNotFoundError, ValueError):
        queue = None
    if queue is not None:
        for step in queue.steps:
            if step.shard:
                paths.append(queue.path.parent / "steps" / Path(step.shard).name)
    lines = [
        "",
        "Managed gate protocol (mandatory):",
        f"agent_type={gate_agent}",
        f"GATE_IDENTITY session_id={cursor.session_id} epic_id={cursor.epic_id} step_id={cursor.step_id}",
        "Copy GATE_IDENTITY into session_id/epic_id/step_id for every loop-result/v1 envelope. "
        "A kind=repair result additionally copies session_id into payload.parent_evidence_id. "
        "Never derive session_id from epic_id, agent id, thread id, or directory name.",
        "",
        "Parent handoff contract:",
        f"- Spawn {gate_agent} with agent_type/subagent_type={gate_agent} and fork_context=false.",
        "- Pass live GATE_IDENTITY, the machine-current CHECKLIST_REF and bounded concrete ALLOW READ. "
        "Do not call a validator or mutate lifecycle state around the child result.",
        "- Immediately before a verifier spawn, run `python3 $DEV_HUB/bin/loop.py checklist-ref "
        "--project \"$PROJECT_ROOT\" --json`; if it fails, repair the phase artifact instead of spawning. "
        "Copy its checklist_ref value verbatim and keep every ALLOW READ path repo-relative.",
        "- The boundary validates one fence. On any boundary event, continue the same GATE CLOSE CONTRACT; "
        "kernel owns retry, repair, routing and all state transitions.",
        "- GATE CLOSE CONTRACT (HARD, one life): verify → PASS (done) | FAIL → fix blockers in parent or scoped IMPLEMENT workers → verify again | "
        "DENY → rebuild pack → verify. "
        "Pack: checklist-ref + GATE_IDENTITY + CHECKLIST_REF + ALLOW READ; empty prompt = prompt_empty DENY; "
        "stay in the same step life; do not wait/idle or invent FAIL.",
        "- The verifier's terminal response is exactly one ```json fence and nothing else. It MUST use the "
        "closed gate wire: {\"schema\":\"loop-result/v1\",\"kind\":\"gate\",\"outcome\":\"pass|fail\","
        "\"agent_id\":\"<gate agent>\",\"session_id\":\"<GATE_IDENTITY.session_id>\","
        "\"epic_id\":\"<GATE_IDENTITY.epic_id>\",\"step_id\":\"<GATE_IDENTITY.step_id>\","
        "\"recorded_at\":\"<ISO-8601>\",\"payload\":{\"blockers\":[]}}. "
        "`status`, `verdict`, `checks`, and any extra top-level keys are forbidden. For fail, use outcome=fail "
        "and populate payload.blockers; do not invent another result schema.",
    ]
    if gate_agent == "verify-decompose":
        lines.extend(
            [
                "Required sections in the verify-decompose spawn prompt:",
                "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
                "ALLOW READ:",
                _relative_paths(project, paths),
                "Return one fenced `loop-result/v1` JSON object; SubagentStop validates it.",
                "Read yaml/decompose-index.yaml first, then the plan and every indexed shard.",
                "Check structural and semantic closure: requirements, stages, "
                "outcomes, replacement cleanup, plan_contract/layout, skills, traceability, "
                "dilution, optional-SoT, ambiguity, and unresolved critical gaps.",
                "Run APP preflight before this spawn. An accepted pass outcome is the complete DECOMPOSE gate and atomically promotes to IMPLEMENT/CREATIVE; "
                "do not request or expect a separate analysis artifact, parent-packed FINDINGS, or a second gate.",
                "Before PASS: every indexed shard must parse with yaml.safe_load. Loop auto-repairs "
                "invalid double-quoted escapes and purges orphan steps/*.yaml not listed in the index; "
                "re-load after repair if a shard was rewritten.",
            ]
        )
    elif gate_agent == "verify-implement":
        current_step = None
        if queue is not None:
            current_step = next((step for step in queue.steps if step.step_id == cursor.step_id), None)
        if current_step is not None:
            paths.extend(
                [
                    execute_path(project, queue.role, queue.epic_id, current_step, kind=kind),
                    queue.path.parent / "steps" / Path(current_step.shard or f"{current_step.step_id}.yaml").name,
                ]
            )
        lines.extend(
            [
                f"Required sections in the {gate_agent} spawn prompt:",
                "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
                "ALLOW READ:",
                _relative_paths(project, paths),
                "Add each concrete touched code or test file; never use a directory or glob. "
                "Checklist VERIFY comes only from the decompose shard `verify:` list; implement.tests is evidence, not a command source.",
                "Return one fenced `loop-result/v1` JSON object; SubagentStop validates it.",
            ]
        )
    elif gate_agent == "verify-security":
        current_step = None
        if queue is not None:
            current_step = next((step for step in queue.steps if step.step_id == cursor.step_id), None)
        security_paths: list[Path] = []
        if current_step is not None:
            security_paths = [
                execute_path(project, queue.role, queue.epic_id, current_step, kind="security"),
                queue.path.parent / "steps" / Path(current_step.shard or f"{current_step.step_id}.yaml").name,
            ]
        paths = security_paths
        lines.extend(
            [
                "Required sections in the verify-security spawn prompt:",
                "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
                "ALLOW READ:",
                _relative_paths(project, paths),
                "The security execute artifact is the evidence SoT; the matching decompose step is the checklist SoT. "
                "Add only concrete audited files (at most 8) after those two files; never add the whole plan, index, or other security steps.",
                "Return one fenced `loop-result/v1` JSON object; SubagentStop validates it.",
            ]
        )
    elif gate_agent == "verify-bugfix":
        paths, report_ready = _bugfix_gate_paths(project, cursor.role, cursor.epic_id)
        lines.extend(
            [
                (
                    "BUGFIX gate precondition: create or update bugfix-queue.yaml and one bugfix-*.md "
                    "report before spawning verify-bugfix."
                    if not report_ready
                    else "BUGFIX gate evidence is packed below; do not add plan/index/step paths to ALLOW READ."
                ),
                "Required sections in the verify-bugfix spawn prompt:",
                "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
                "ALLOW READ:",
                _relative_paths(project, paths),
                "Return one fenced `loop-result/v1` JSON object; SubagentStop validates it.",
            ]
        )
    elif gate_agent == "verify-qa":
        queue_path = bugfix_queue_path(project, cursor.role, cursor.epic_id)
        reqa_baseline = bool(
            cursor.phase == "QA"
            and (
                queue_path.is_file()
                or (engine is not None and engine.qa_prior_artifact_is_stale_baseline(cursor))
            )
        )
        if reqa_baseline:
            paths = [queue_path, *paths]
            lines.extend(
                [
                    "Required sections in the future verify-qa spawn prompt:",
                    "RE-QA bootstrap only: an existing qa-*.yaml is the BUGFIX baseline/history, never verifier input. "
                    "Do not copy its CHECKLIST_REF, digest, evidence paths, lane results, or filename.",
                    "First run the fresh lanes and write ONE new qa-*.yaml. Only then build the child prompt "
                    "from that new artifact.",
                    "CHECKLIST_REF: PENDING until the new artifact exists. Its id/source/digest must name that "
                    "new qa-*.yaml and its current sha256; do not use a placeholder or any prior qa artifact.",
                    "ALLOW READ: PENDING until the new artifact exists. Include the new qa artifact, its current "
                    "evidence files, bugfix-queue.yaml, .cursor/templates/qa/test-catalog.yaml, and the "
                    "bounded current plan shards only.",
                    "Current parent-only paths (not a verifier checklist):",
                    _relative_paths(project, paths),
                ]
            )
        else:
            qa_context, qa_paths = _qa_gate_context(project, cursor)
            paths = [*qa_paths, queue_path, *paths]
            lines.extend(
                [
                    "Required sections in the verify-qa spawn prompt:",
                    "CHECKLIST_REF: obtain immediately before spawn with `loop.py checklist-ref`; do not reuse this parent prompt.",
                    *qa_context,
                    "APP verify-qa child ALLOW READ must include .cursor/templates/qa/test-catalog.yaml; "
                    "a verifier may not infer it outside its bounded scope.",
                    "ALLOW READ:",
                    _relative_paths(project, paths),
                ]
            )
        lines.extend(
            [
                "Any passing live_smoke/browser/wire claim must include an evidence_file "
                "with typed runtime capture; unit tests and static/mock traces do not close a live claim. "
                "If this QA run rewrites an evidence_file already referenced by BUGFIX, the "
                "queue preflight/gate refreshes anchors to the new typed timestamp before finish.",
                "Return one fenced `loop-result/v1` JSON object; SubagentStop validates it.",
            ]
        )
    lines.extend(
        [
            "",
            "Kernel owns transitions, retry budgets, and GATE CLOSE CONTRACT routing.",
            "Do not copy parent orchestration into a managed child. After a boundary event, continue the "
            "same GATE CLOSE CONTRACT from the kernel event; do not infer "
            "finish/context-sync from verifier prose.",
            "For every verifier spawn, pass the live GATE_IDENTITY, CHECKLIST_REF, and bounded ALLOW READ. "
            "The child returns one exact loop-result/v1 envelope; protocol DENY/reject → rebuild pack + "
            "respawn the same child; accepted FAIL → fix blockers → verify again.",
        ]
    )
    return "\n".join(lines) + "\n"


def _phase_incomplete_continue_prompt(cursor, engine: LoopEngine) -> str:
    """Same-step continue when parent exited without an accepted gate transition."""

    retry = engine.store.latest_event("retry")
    if retry is None:
        return ""
    if str(retry.get("session_id") or "") != cursor.session_id:
        return ""
    if str(retry.get("epic_id") or cursor.epic_id) != cursor.epic_id:
        return ""
    if str(retry.get("step_id") or cursor.step_id) != cursor.step_id:
        return ""
    details = retry.get("details") or {}
    if not bool(details.get("gate_close_continue")):
        return ""
    trigger = str(details.get("trigger") or "")
    if trigger not in {
        "phase_incomplete_without_gate",
        "runtime_exit_phase_incomplete",
        "recovery_session_exited_without_boundary",
    }:
        return ""
    required = str(
        details.get("required_gate")
        or LoopEngine._required_gate_agent(cursor.phase)
        or ""
    ).strip()
    if not required:
        return ""
    from .step_blockers import collect_open_step_blockers, render_open_blockers_block

    ritual = gate_spawn_ritual_block(agent_id=required)
    open_blockers = [
        str(row).strip()
        for row in (details.get("open_blockers") or [])
        if str(row).strip()
    ]
    if not open_blockers:
        open_blockers = collect_open_step_blockers(
            project=engine.paths.project,
            role=cursor.role,
            epic_id=cursor.epic_id,
            step_id=cursor.step_id,
            phase=cursor.phase,
            events=engine.store.events(),
            kind=str(getattr(cursor, "kind", None) or "feature"),
        )
    blockers_block = render_open_blockers_block(open_blockers, gate_agent=required)
    return (
        "\nGATE CLOSE CONTRACT (continue this step — one life): parent exited without an "
        f"accepted {required} transition. WRITE concrete blockers into the phase artifact "
        "AND fix them in this same session. Do NOT diary-exit / restart the step.\n"
        "1) Fix OPEN BLOCKERS and Environment bootstrap gaps "
        "(project tool deps / local runtime services) until targeted evidence is green.\n"
        f"2) Spawn agent_type={required} with fork_context=false and the live GATE_IDENTITY.\n"
        f"3) On accepted FAIL: write+fix those blockers, then spawn {required} again. "
        "Repeat until accepted PASS advances the step.\n"
        f"{blockers_block}\n"
        f"{ritual}\n"
    )


def _gate_recovery_prompt(cursor, engine: LoopEngine) -> str:
    sync_pending = cursor.phase == "QA" and engine.qa_context_sync_pending(cursor)
    route = None if sync_pending else resolve_recovery_route(engine, cursor)
    live_repair = engine.store.latest_event("repair_recorded")
    qa_repair = engine.latest_qa_gate_repair(cursor) if not sync_pending else None
    if (
        route is not None
        and route.event_name == "repair_recorded"
        and live_repair is not None
        and all(
            str(live_repair.get(field) or "") == str(getattr(cursor, field) or "")
            for field in ("phase", "step_id", "epic_id", "session_id")
        )
    ):
        event = live_repair
    elif route is not None and route.event_name == "verdict_recorded":
        event = engine.latest_gate_failure(cursor)
    elif route is None and cursor.phase == "QA" and engine.latest_gate_failure(cursor) is not None:
        event = engine.latest_gate_failure(cursor)
    elif route is not None:
        event = engine.store.latest_event(route.event_name)
    elif qa_repair is not None:
        event = qa_repair
    else:
        event = engine.store.latest_event_any(
            {
                "managed_child_spawn_rejected",
                "verdict_transition_rejected",
                "verdict_rejected",
                "context_sync_rejected",
                "qa_gate_repair_required",
                "qa_product_failure_required",
                "repair_result_rejected",
                "repair_recorded",
                "verdict_recorded",
            }
        )
    if event is None:
        return ""
    event_phase = str(event.get("phase") or event.get("source_phase") or "")
    if event_phase and event_phase != cursor.phase:
        return ""
    if str(event.get("step_id") or "") != cursor.step_id:
        return ""
    if str(event.get("epic_id") or "") and str(event.get("epic_id") or "") != cursor.epic_id:
        return ""
    event_session = str(event.get("session_id") or event.get("parent_evidence_id") or "")
    if event_session != cursor.session_id:
        return ""
    event_epoch = event.get("phase_epoch", event.get("verdict_phase_epoch"))
    if event_epoch not in (None, "") and str(event_epoch) != str(cursor.phase_epoch):
        return ""
    event_name = str(event.get("event") or "")
    if not event_name:
        return ""
    pre_kernel = event.get("pre_kernel")
    pre_kernel_detail = ""
    if isinstance(pre_kernel, dict):
        correction_errors = pre_kernel.get("errors") or []
        if not isinstance(correction_errors, list):
            correction_errors = [correction_errors]
        rendered_errors = " | ".join(str(item)[:200] for item in correction_errors[:3])
        required_agent = str(pre_kernel.get("required_agent") or "")
        pre_kernel_detail = (
            " Pre-kernel correction: kernel_called=false; "
            f"required_agent={required_agent or 'none'}; errors={rendered_errors or 'none'}."
        )
    if (
        event_name == "qa_gate_repair_required"
        and engine.latest_qa_gate_repair(cursor) is None
    ):
        return ""
    if event_name == "context_sync_rejected" and not sync_pending:
        qa_repair = engine.latest_qa_gate_repair(cursor)
        if qa_repair is not None:
            event = qa_repair
            event_name = "qa_gate_repair_required"
        else:
            return (
                "\nGATE CLOSE CONTRACT: context-sync was REJECTED because accepted gate outcome=pass from verify-qa "
                "is NOT accepted for this QA step. Do NOT respawn context-sync and do NOT claim Готово. "
                "Write a NEW qa-*.yaml if qa_new_artifact_required is outstanding, then spawn "
                "agent_type=verify-qa with the live GATE_IDENTITY.\n"
            )
    if event_name == "managed_child_spawn_rejected":
        expected = str(event.get("expected_agent_id") or "").strip()
        if not expected:
            return "\nPRE_KERNEL_CORRECTION: denied spawn has no kernel-selected agent_type.\n"
        received = str(event.get("agent_id") or "the requested worker")
        errors = event.get("errors") or []
        first_error = errors[0] if isinstance(errors, list) and errors else errors
        detail = f" Last kernel reason: {str(first_error)[:240]}." if first_error else ""
        ritual = gate_spawn_ritual_block(agent_id=expected)
        return (
            "\nGATE CLOSE CONTRACT (DENY — same step life): managed child spawn denied before "
            f"the child could run (requested={received}, required={expected}).{detail} "
            f"Rebuild the pack and spawn only agent_type={expected}; do not continue "
            "open-ended product/porting work and do not substitute context-sync.\n"
            f"next_action: spawn {expected} now; FORBIDDEN wait for user/idle; "
            "FORBIDDEN invent verify FAIL without child fence; parent coding only after "
            "accepted FAIL with concrete blockers.\n"
            f"{ritual}\n"
        )
    if event_name == "repair_result_rejected":
        codes = event.get("diagnostic_codes") or []
        errors = event.get("errors") or []
        detail = ""
        if codes or errors:
            detail = (
                " Last reject diagnostic_codes="
                + ",".join(str(code) for code in codes)
                + "; errors="
                + " | ".join(str(error)[:160] for error in errors[:3])
                + "."
            )
        return (
            "\nGATE CLOSE CONTRACT (repair fence reject — same step life): gate-repair fence was "
            "rejected by the boundary (repair_result_rejected). Protocol/schema error — not a product "
            "blocker and not grounds to finish_not_committed / restart the step. "
            "Respawn gate-repair (ONLY agent_type=gate-repair) with the same BLOCKERS / ALLOW WRITE / VERIFY and live GATE_IDENTITY. "
            "The child must emit exactly one loop-result/v1 JSON fence with kind=repair and outcome=done|partial|fail "
            "(partial IS valid), copying session_id/epic_id/step_id exactly from GATE_IDENTITY. "
            'Use payload keys parent_evidence_id, fixed_blockers, remaining_blockers; for example: '
            '{"parent_evidence_id":"<live session_id>","fixed_blockers":[],"remaining_blockers":["<blocker_id>"]}. '
            "Prefer OMITTING optional payload.repair entirely; if included, it must contain operation, "
            "classification (schema|product|runtime|board|workflow), input_hash, error, and optional "
            "changed_paths/verification arrays of non-empty strings. Do not invent payload keys such as "
            "blockers_resolved, files_changed, or verify. A rejected fence is NOT accepted state: "
            "do not infer completion from child prose or stop before the kernel-selected GATE CLOSE action. "
            f"The SubagentStop boundary validates this fence directly; do not call a validator.{detail} "
            "FORBIDDEN legacy repair keys (top-level): status,blockers,changed_paths,verification,repair_status,evidence,evidence_sha256. "
            "Do not finish before repair_recorded + verifier PASS.\n"
        )
    if event_name == "context_sync_rejected":
        codes = event.get("diagnostic_codes") or []
        errors = event.get("errors") or []
        detail = ""
        if codes or errors:
            detail = (
                " Last reject diagnostic_codes="
                + ",".join(str(code) for code in codes)
                + "; errors="
                + " | ".join(str(error)[:160] for error in errors[:3])
                + "."
            )
        return (
            "\nGATE CLOSE CONTRACT: context-sync handoff was REJECTED (sync result fence invalid or missing). "
            "accepted gate outcome=pass from verify-qa is already accepted — do NOT re-run verify-qa and do NOT "
            "restart QA product work. This is NOT gate-repair territory. "
            "Respawn ONLY agent_type=context-sync with fork_context=false and the live GATE_IDENTITY. "
            "Child final response MUST be exactly one ```json fence schema loop-result/v1 "
            "kind=sync with payload={} "
            "(sync result=done|fail). Prose-only / markdown-only replies are REJECTED; "
            f"root-canon edits alone do not close QA without the fence.{detail} "
            "FORBIDDEN: create context-sync/ or sync-*.md; "
            "FORBIDDEN: claim Готово/PASS/фаза завершена; FORBIDDEN finish; FORBIDDEN spawn verify-qa.\n"
        )
    if event_name == "qa_gate_repair_required":
        reason = str(event.get("reason") or "QA handoff mismatch")
        if reason == "qa_new_artifact_required":
            return (
                "\nGATE CLOSE CONTRACT: verify-qa accepted gate outcome=pass was REJECTED "
                "(qa_new_artifact_required after BUGFIX→QA). The PASS is NOT accepted. "
                "Prior qa-*.yaml is the BUGFIX baseline — NOT acceptance SoT. "
                "Do NOT restart the whole QA charter from zero if lanes already ran in this epic: "
                "write a NEW dated memory-bank/.../qa/qa-YYYYMMDD-*.yaml (different path from the "
                "baseline), then spawn agent_type=verify-qa with the live GATE_IDENTITY. "
                "FORBIDDEN spawn context-sync; FORBIDDEN claim Готово/PASS/фаза завершена; "
                "FORBIDDEN finish until verify-qa PASS is boundary-accepted.\n"
            )
        return (
            "\nGATE CLOSE CONTRACT: verify-qa produced accepted gate outcome=pass, but the boundary rejected it as a "
            f"QA handoff/metadata error ({reason}). The PASS is NOT accepted."
            f"{pre_kernel_detail} "
            "qa_artifact_required_before_pass is a QA handoff boundary event: spawn gate-repair "
            "when the boundary classifies it as a metadata repair. "
            "GATE CLOSE CONTRACT: Spawn only agent_type=gate-repair "
            "(spawn agent_type=gate-repair only) "
            "with concrete BLOCKERS for the QA artifact/evidence mapping, ALLOW WRITE limited "
            "to those paths, and an exact VERIFY command. Wait for one accepted "
            "loop-result/v1 repair_recorded result, then re-run verify-qa with "
            "the same GATE_IDENTITY. Do not start a full QA run, do not create BUGFIX for "
            "this protocol error, and do not call finish between repair and re-verify. "
            "FORBIDDEN spawn context-sync while this repair is outstanding. "
            "Continue in the same step life; NEED_HUMAN is reserved for real no-progress or a human-needed blocker.\n"
        )
    if event_name == "qa_product_failure_required":
        reason = str(event.get("reason") or "QA evidence failed")
        return (
            "\nGATE CLOSE CONTRACT: verify-qa claimed accepted gate outcome=pass, but the boundary found a real QA/product "
            f"failure ({reason}). The PASS is NOT accepted.{pre_kernel_detail} Do not gate-repair and do not "
            "re-run verify-qa to chase the same result: write/update the canonical qa-*.yaml "
            "with qa_result: fail, add the concrete blocker to an open bugfix-queue.yaml, then "
            "call finish --step QA once. This routes directly to BUGFIX; after BUGFIX closes, "
            "the next QA ignores prior qa-*.yaml, re-runs the charter, and writes a NEW qa file.\n"
        )
    if event_name in {"verdict_transition_rejected", "verdict_rejected"}:
        codes = event.get("diagnostic_codes") or []
        errors = event.get("errors") or []
        detail = ""
        if codes or errors:
            detail = (
                " Last reject diagnostic_codes="
                + ",".join(str(code) for code in codes)
                + "; errors="
                + " | ".join(str(error)[:160] for error in errors[:3])
                + "."
            )
        return (
            "\nGATE CLOSE CONTRACT (protocol reject — same step life): GATE handoff REJECTED "
            "(protocol/schema). NOT a product failure. "
            "The kernel keeps the same phase, step, and GATE_IDENTITY; do NOT restart product work. "
            "Respawn ONLY the required verify-* agent with that identity and emit exactly one clean "
            "loop-result/v1 fence. Use the strict `schema`, `kind`, `outcome`, and `payload` envelope. "
            "Do not add aliases or a second fence. "
            "Copy the live GATE_IDENTITY exactly; still FORBIDDEN wrong identity, aliases, and a second fence. "
            f"Use the allowed lowercase outcome for the emitted kind.{detail} "
            "FORBIDDEN claim Готово/PASS/фаза завершена; FORBIDDEN gate-repair for schema errors; "
            "FORBIDDEN finish.\n"
        )
    if event_name == "repair_recorded":
        remaining = event.get("remaining_blockers") or []
        remaining_text = ", ".join(str(item) for item in remaining) if remaining else "(none)"
        repair_agent = str(event.get("agent_id") or "gate-repair")
        if repair_agent == "gate-repair" and any(
            str(item).strip().lower() == "prompt_incomplete:blocker_row"
            for item in remaining
        ):
            prior_failure = engine.latest_gate_failure(cursor)
            prior_rows = (
                [str(item).strip() for item in (prior_failure or {}).get("blockers") or [] if str(item).strip()]
            )
            prior_handoff = _normalize_recovery_handoff(cursor, engine, prior_rows)
            prior_machine = _machine_handoff_prompt(prior_handoff)
            return (
                "\nGATE CLOSE CONTRACT (malformed repair handoff — same step life): gate-repair "
                "rejected its input with prompt_incomplete:blocker_row. Parent handoff was malformed; "
                "not a product fix and not evidence that repair succeeded."
                f"{prior_machine}"
                "FORBIDDEN: respawn gate-repair with the identical BLOCKERS/ALLOW WRITE. "
                "Rebuild the handoff using concrete files only. If the machine diagnostics "
                "above are present, exclude them from gate-repair and re-run the same verifier "
                "with canonical ALLOW READ paths first. The next repair may start only from a "
                "fresh verifier blocker set; do not claim PASS or finish.\n"
            )
        if repair_agent == "runtime-bootstrap" and cursor.phase == "BUGFIX":
            cycles = runtime_bootstrap_cycle_count(engine.store, cursor)
            status = str(event.get("status") or "").lower()
            if cycles >= RUNTIME_BOOTSTRAP_MAX_CYCLES:
                return (
                    f"\nGATE CLOSE CONTRACT: runtime-bootstrap reported {status} "
                    f"(cycle {cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES}; remaining_blockers: {remaining_text}). "
                    "HARD: bootstrap budget exhausted. Capability done only — keys/service present without "
                    "green item VERIFY is not success. Re-run the exact item VERIFY once with typed evidence. "
                    "Then evidence-reclassify: if target state already reached / UI alive while probe/harness "
                    "is red (TimeoutError, response race, brittle waiter) OR runtime gap remains → "
                    "FORBIDDEN another runtime-bootstrap; MUST spawn bugfix-fix on verify/script/probe "
                    "(and any root-cause paths ≤10) for the same QUEUE_ITEM. "
                    "If product behavior is still red with green runtime+probe → product bugfix-fix. "
                    "If the new root is outside phase agents/allowlist → mark item blocked + NEED_HUMAN. "
                    "FORBIDDEN open-queue prose exit ('external runtime') → finish_not_committed spiral.\n"
                )
            if status in {"fail", "partial"}:
                return (
                    f"\nGATE CLOSE CONTRACT: runtime-bootstrap reported {status} "
                    f"(cycle {cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES}; remaining_blockers: {remaining_text}). "
                    "If cycles remain, spawn runtime-bootstrap once more with a tighter NEED/VERIFY that "
                    "proves capability success (not keys-only). "
                    "If evidence already shows harness/probe failure (TimeoutError / target path reached / "
                    "brittle waiter): FORBIDDEN more bootstrap; MUST spawn bugfix-fix on verify/script/probe. "
                    "FORBIDDEN open-queue prose exit → finish_not_committed spiral.\n"
                )
            return (
                f"\nGATE CLOSE CONTRACT: runtime-bootstrap reported {status} "
                f"(cycle {cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES}; remaining_blockers: {remaining_text}). "
                "HARD: re-run the exact item VERIFY with typed evidence. "
                "Treat outcome=done as success only when VERIFY proves capability (auth/session/lane green). "
                "If VERIFY still red: count the cycle as spent; reclassify to harness/product bugfix-fix "
                "when evidence shows probe/harness failure rather than missing runtime. "
                "FORBIDDEN another bootstrap before the parent VERIFY re-run.\n"
            )
        if cursor.phase == "QA" and repair_agent == "runtime-bootstrap":
            cycles = runtime_bootstrap_cycle_count(engine.store, cursor)
            status = str(event.get("status") or "").lower()
            if qa_runtime_bootstrap_handoff_required(engine.store, cursor, latest_event=event):
                return qa_runtime_bootstrap_handoff_prompt(cycles=cycles)
            if status in {"fail", "partial"}:
                return (
                    f"\nGATE CLOSE CONTRACT: runtime-bootstrap reported {status} "
                    f"(cycle {cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES}; remaining_blockers: {remaining_text}). "
                    "If cycles remain, you may spawn runtime-bootstrap once more with a tighter NEED/VERIFY "
                    "that proves parent-visible activation AND capability success. "
                    "If the gap stays outside ALLOW OPS or parent activation cannot be exposed: write qa "
                    "blocked|fail + open bugfix-queue item runtime_bootstrap_failed + finish QA → BUGFIX. "
                    "FORBIDDEN verify-qa chase while runtime is still missing.\n"
                )
            if cycles >= RUNTIME_BOOTSTRAP_MAX_CYCLES:
                return (
                    f"\nGATE CLOSE CONTRACT: runtime-bootstrap reported {status} "
                    f"(cycle {cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES}; remaining_blockers: {remaining_text}). "
                    "HARD: this was the final bootstrap cycle. Re-run the exact blocked lane/wire once in the "
                    "parent process with typed evidence (parent must load documented activation; "
                    "child-only env does not count). "
                    "If the lane is green: update qa-*.yaml and respawn verify-qa once for PASS/context-sync. "
                    "If the lane is still red or parent still lacks ELMS_BROWSER_TEST_* / seed activation: "
                    "FORBIDDEN another runtime-bootstrap; FORBIDDEN verify-qa chase of the same BLOCKED; "
                    "write qa blocked|fail + open bugfix-queue item runtime_bootstrap_failed + finish QA → BUGFIX "
                    "(BUGFIX must then evidence-reclassify to harness/product fix if probe is the real root).\n"
                )
            return (
                f"\nGATE CLOSE CONTRACT: runtime-bootstrap reported {status} "
                f"(cycle {cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES}; remaining_blockers: {remaining_text}). "
                "HARD: re-run the exact blocked lane/wire with typed evidence in the parent process "
                "(parent must load the documented activation; child-only env does not count). "
                "If the lane is green, update qa-*.yaml and respawn verify-qa once. "
                "If the lane is still red or parent still lacks ELMS_BROWSER_TEST_* / seed activation: "
                "do not treat outcome=done as success — count the cycle as spent; "
                f"after {RUNTIME_BOOTSTRAP_MAX_CYCLES} cycles write runtime_bootstrap_failed queue + finish QA → BUGFIX. "
                "FORBIDDEN another bootstrap before the parent lane re-run.\n"
            )
        return (
            f"\nGATE CLOSE CONTRACT (repair_recorded — same step life): gate-repair reported "
            f"{event.get('status')} (remaining_blockers: {remaining_text}). "
            f"{repair_recorded_followup_protocol()}\n"
        )
    if event_name == "verdict_recorded" and str(event.get("verdict") or "") in {"FAIL", "BLOCKED"}:
        agent = str(event.get("agent_id") or "the verifier")
        raw_blockers = event.get("blockers") or []
        blockers = [str(item).strip() for item in raw_blockers if str(item).strip()]
        handoff = _normalize_recovery_handoff(cursor, engine, blockers)
        repair_blockers = list(handoff.repair_rows) or blockers
        blockers_block = ""
        if repair_blockers:
            from .verdict import is_protocol_blocker_row

            blockers_block = (
                "\nVERIFIER BLOCKERS (machine SoT — copy EXACTLY, do not invent/replace):\n"
                + "\n".join(f"- {row}" for row in repair_blockers)
                + "\n"
            )
            protocol_only = all(is_protocol_blocker_row(row) for row in repair_blockers)
        else:
            protocol_only = True
            blockers_block = (
                "\nVERIFIER BLOCKERS missing on this recorded FAIL (legacy/stale fence). "
                "HARD: do not invent product ACL/UI blockers. Re-run the same verifier once so it emits "
                "FAIL with required blockers '<id> | <path> | <concrete_fix>', then repair from that list.\n"
            )
        machine_handoff = _machine_handoff_prompt(handoff)
        browser_scope_block = ""
        if any(
            "browser_scope_mismatch" in row
            or "verify_browser_arg_rejected" in row
            or "browser_qa_not_run" in row
            for row in blockers
        ):
            browser_scope_block = (
                "\nBROWSER SCOPE RULE: this is a harness/contract issue. The current epic is "
                f"{cursor.epic_id}; repair the exact shard/implement VERIFY command so it contains "
                "--epic <current epic> and one journey registered for that epic. Do not run or cite "
                "A11/A12/A13/A14 journeys as evidence for another epic. Re-read the updated shard before rerun.\n"
            )
        if cursor.phase == "QA" and str(event.get("verdict") or "") == "FAIL" and not protocol_only:
            return (
                f"\nGATE CLOSE CONTRACT: {agent} returned FAIL, but the QA failure could not be routed to BUGFIX yet. "
                f"{blockers_block}"
                "Write/update the canonical qa-*.yaml with qa_result: fail and eligible blockers, create or merge "
                "bugfix-queue.yaml, then call the generated Handoff finish command once. The boundary will reconcile "
                "the recorded FAIL and route QA to BUGFIX atomically; only respawn verify-qa if the artifact or queue "
                "is invalid. Do not send a product QA failure to gate-repair.\n"
            )
        if cursor.phase == "QA" and str(event.get("verdict") or "") == "BLOCKED":
            if handoff.protocol_rows:
                if handoff.repair_rows:
                    return (
                        f"\nGATE CLOSE CONTRACT: {agent} returned BLOCKED with a malformed SoT handoff, "
                        "not a missing runtime."
                        f"{machine_handoff}{blockers_block}"
                        "Exclude the diagnostic rows above from BLOCKERS. Spawn gate-repair only "
                        "with the concrete rows in VERIFIER BLOCKERS, then re-run verify-qa with "
                        "the canonical ALLOW READ files. FORBIDDEN: runtime-bootstrap for this "
                        "prompt/path mismatch.\n"
                        f"{parent_repair_spawn_protocol()}"
                    )
                return (
                    f"\nGATE CLOSE CONTRACT: {agent} returned BLOCKED because the parent gate prompt "
                    "contained a malformed SoT path; this is not a runtime gap."
                    f"{machine_handoff}"
                    "Rebuild ALLOW READ from MACHINE-CANONICAL PATHS and respawn verify-qa once. "
                    "Do not spawn runtime-bootstrap, do not create BUGFIX, and do not pass a "
                    "directory row to gate-repair.\n"
                )
            cycles = runtime_bootstrap_cycle_count(engine.store, cursor)
            if qa_runtime_bootstrap_handoff_required(engine.store, cursor, latest_event=event):
                return qa_runtime_bootstrap_handoff_prompt(
                    cycles=cycles,
                    blockers_block=blockers_block,
                )
            remaining = RUNTIME_BOOTSTRAP_MAX_CYCLES - cycles
            return (
                f"\nGATE CLOSE CONTRACT: {agent} returned BLOCKED (runtime/evidence gap, not product FAIL). "
                f"runtime-bootstrap cycles used: {cycles}/{RUNTIME_BOOTSTRAP_MAX_CYCLES} "
                f"({remaining} remaining). "
                f"{blockers_block}"
                "Resolve the runtime gap directly when it is safe and inside the parent scope, or spawn "
                "agent_type=runtime-bootstrap with NEED/GOAL/ALLOW OPS/VERIFY derived from the verifier "
                "blockers (seed/login env/deps/service/fake-provider). If bootstrap is used, wait for accepted "
                "loop-result/v1; then re-run the blocked lane with typed evidence in the parent and "
                "respawn verify-qa once. "
                "done requires parent-visible activation (documented env/dotenv path the parent can load); "
                "child-only credentials are NOT done. "
                "FORBIDDEN: exit with prose only → finish_not_committed / useless QA retry. "
                "FORBIDDEN: treat missing Learner login as payment-provider credentials when payment is "
                "abstract/fake. Use gate-repair only for broken protocol or fences. "
                f"After {RUNTIME_BOOTSTRAP_MAX_CYCLES} cycles, if lane still red / parent activation still "
                "missing: write qa blocked + open bugfix-queue item runtime_bootstrap_failed and "
                "finish QA → BUGFIX; FORBIDDEN another bootstrap or verify-qa chase.\n"
            )
        if protocol_only:
            return (
                f"\nGATE CLOSE CONTRACT (protocol FAIL — same step life): {agent} returned "
                f"{event.get('verdict')} and the boundary recorded it. "
                "Protocol/handoff result; continue the same step life. "
                f"{machine_handoff}{blockers_block}{browser_scope_block}"
                "HARD: copy the verifier blockers above as the only diagnosis. "
                "If any id is checkpoints_pending → run "
                "`python3 $DEV_HUB/bin/loop.py implement-flush --project \"$PROJECT_ROOT\"` "
                "(machine-owned checkpoint statuses), then respawn the same verifier. "
                "If id is prompt_incomplete:* / schema_* / session mismatch → fix the spawn "
                "prompt / GATE_IDENTITY and respawn the same verifier. "
                "FORBIDDEN: invent NFR/ACL/UI product blockers or spawn gate-repair for protocol-only FAILs. "
                "Do not finish.\n"
            )
        route_block = ""
        if cursor.phase in {"IMPLEMENT", "TASK", "REFACTOR", "DECOMPOSE", "SECURITY"}:
            from .blocker_route import (
                classify_blocker_rows,
                load_step_allowlist,
                render_blocker_route_block,
            )

            allowlist = load_step_allowlist(
                engine.paths.project,
                cursor.role,
                cursor.epic_id,
                cursor.step_id,
                kind=str(getattr(cursor, "kind", None) or "feature"),
            )
            routed = classify_blocker_rows(
                repair_blockers,
                project=engine.paths.project,
                allowlist=allowlist,
            )
            route_block = "\n" + render_blocker_route_block(
                routed, gate_agent=agent
            ) + "\n"
        return (
            f"\nGATE CLOSE CONTRACT (FAIL — same step life): {agent} returned "
            f"{event.get('verdict')} and the boundary recorded it. "
            "Product/content blockers — not a schema problem. "
            f"{machine_handoff}{blockers_block}{browser_scope_block}{route_block}"
            "Do not finish, do not hunt evidence_sha256, do not re-validate empty loop.py validate flags, "
            "and do not respawn the verifier only to re-emit the same FAIL. "
            "HARD: classify each VERIFIER BLOCKER (A_scope_expand / B_runtime / D_in_scope_fix / "
            "C_need_human), act, then respawn the same verifier with the same GATE_IDENTITY. "
            "FORBIDDEN: invent different product blockers, drop paths/fixes, substitute a guess, "
            "or diary-stop because a path was outside the original files: list.\n"
        )
    return ""


def _decompose_retry_context(cursor, project: Path) -> str:
    if cursor.phase != "DECOMPOSE":
        return ""
    problems = decompose_yaml_problems(project, cursor.role, cursor.epic_id)
    index = project / "memory-bank" / cursor.role / "plan" / cursor.epic_id / "yaml" / "decompose-index.yaml"
    steps = index.parent / "steps"
    existing = []
    if index.is_file():
        existing.append(str(index.relative_to(project)))
    if steps.is_dir():
        existing.extend(
            str(path.relative_to(project)) for path in sorted(steps.glob("*.yaml"))
        )
    if not existing and not problems:
        return (
            "\nDECOMPOSE status: no yaml/decompose-index.yaml yet — create a clean tree from the plan. "
            "Do not claim prior attempt artifacts exist.\n"
        )
    lines = [
        "\nDECOMPOSE status (retry recognition): prior attempt left artifacts on disk. "
        "Do NOT restart from AGENTS as if the epic were empty — inspect and fix these paths first:",
        *[f"- {path}" for path in existing[:40]],
    ]
    if problems:
        lines.append(
            "If implement identity/scaffold is incomplete → run "
            "`python3 $DEV_HUB/bin/loop.py implement-seed --project \"$PROJECT_ROOT\"` "
            "then `implement-validate`; fill wire evidence only after wire lands."
        )
        lines.append("Current validate problems (MUST fix before verify-decompose PASS / finish):")
        lines.extend(f"- {item}" for item in problems[:20])
        lines.append(
            "Loop auto-repairs unknown double-quoted escapes and purges orphan steps on validate; "
            "remaining problems are structural (schema/fields/role) — fix those before finish."
        )
    else:
        lines.append(
            "Tree parses. Run verify-decompose; its PASS performs the complete structural and semantic "
            "DECOMPOSE check and promotes atomically. FORBIDDEN exit with only a prose 'завершён' "
            "after a previous finish_not_committed."
        )
    return "\n".join(lines) + "\n"


def _report_failure(
    args: argparse.Namespace,
    cursor,
    *,
    reason: str,
    status: str,
    attempt: int,
    runtime: str,
    model: str,
    cursor_path: Path,
    result=None,
) -> None:
    payload = {
        "ok": False,
        "error": reason,
        "status": status,
        "runtime": runtime,
        "model": model,
        "epic_id": cursor.epic_id,
        "role": cursor.role,
        "phase": cursor.phase,
        "step_id": cursor.step_id,
        "attempt": attempt,
        "cursor_path": str(cursor_path),
    }
    if result is not None:
        payload["exit_code"] = result.exit_code
        payload["session_log"] = str(result.log_path)
        payload["elapsed_sec"] = result.elapsed_sec
        payload["heartbeat_count"] = result.heartbeat_count
        payload["hung"] = result.hung
        if result.message:
            payload["detail"] = result.message
    if args.json:
        _print(payload, True)
        return
    print("loop error:", file=sys.stderr)
    for key in (
        "error", "runtime", "model", "epic_id", "role", "phase", "step_id",
        "attempt", "status", "exit_code", "elapsed_sec", "heartbeat_count",
        "hung", "detail", "session_log", "cursor_path",
    ):
        if key in payload:
            print(f"  {key}: {payload[key]}", file=sys.stderr)


def _epic(args: argparse.Namespace, engine: LoopEngine) -> str:
    if args.epic:
        return args.epic
    cursor = engine.store.read()
    if cursor:
        return cursor.epic_id
    raise TransitionError("--epic is required when cursor.json does not exist")


def run(args: argparse.Namespace) -> int:
    paths = LoopPaths.for_project(args.project)
    os.environ.setdefault("DEV_HUB", str(paths.hub))
    settings = LoopSettings.load(hub_root=paths.hub, project_root=paths.project)
    settings.apply_environment()
    from .runtime_prune import prune_dev_caches, prune_runtime

    prune_report = prune_runtime(paths, force=True)
    if prune_report.removed and not args.json:
        print(
            f"runtime-prune: removed {len(prune_report.removed)} disposable file(s) "
            f"(max_age_days={os.environ.get('LOOP_RUNTIME_MAX_AGE_DAYS', '7')})",
            flush=True,
        )
    cache_report = prune_dev_caches()
    if cache_report.removed and not args.json:
        print(
            f"dev-cache-prune: removed {len(cache_report.removed)} path(s) "
            "(npm/playwright/browser/cursor-snapshots)",
            flush=True,
        )
    engine = LoopEngine(paths)
    live_cursor = engine.store.read()
    if live_cursor is not None and live_cursor.status.value in {"active", "halted"}:
        # A long-lived runner must follow the kernel cursor, including a halted
        # recoverable epic, not a stale Makefile seed that may already be done.
        epic_id = live_cursor.epic_id
        role = live_cursor.role
    else:
        epic_id = _epic(args, engine)
        role = resolve_epic_role(paths.project, epic_id, args.role, kind=args.kind)
    cursor = engine.start(epic_id, role)
    _project_transition(
        project_root=paths.project,
        epic_id=cursor.epic_id,
        phase=cursor.phase,
        role=cursor.role,
        kind=cursor.kind,
        status=cursor.status,
        source="start",
    )
    if cursor.status.value == "complete":
        _print(engine.status(), args.json)
        return 0
    cli_model = args.model
    cli_effort = getattr(args, "effort", None)
    runtime_name = args.runtime or settings.runtime
    runtime = runtime_for(
        runtime_name,
        settings=settings,
        progress=True,
        progress_stream=sys.stderr if args.json else None,
        effort=cli_effort,
    )
    timeout = args.timeout if args.timeout is not None else settings.session_timeout
    max_attempts = args.max_attempts if args.max_attempts is not None else settings.max_attempts
    max_steps = args.max_steps if args.max_steps is not None else settings.max_steps
    backoff = args.backoff if args.backoff is not None else settings.retry_backoff
    supervisor = SessionSupervisor(engine, runtime, timeout=timeout, max_attempts=max_attempts, backoff=backoff)
    model = ""
    steps = 0
    while steps < max(1, max_steps):
        cursor = engine.store.read()
        if cursor is None:
            raise TransitionError("cursor disappeared")
        if cursor.status.value == "complete":
            return 0
        if cursor.status.value == "halted":
            return 1
        activate_loop_process(project_root=paths.project, session_id=cursor.session_id)
        selection = settings.model_for(
            phase=cursor.phase,
            step_id=cursor.step_id,
            role=cursor.role,
            cli_model=cli_model,
        )
        model = selection.model
        if not model:
            _print(
                {
                    "ok": False,
                    "error": "model_required",
                    "reason": f"set {selection.env_name} or pass --model",
                    **selection.as_dict(),
                },
                args.json,
            )
            return 2
        engine.record_event(
            {
                "event": "model_selected",
                "phase": cursor.phase,
                "step_id": cursor.step_id,
                "model": model,
                "model_source": selection.source,
                "effort": cli_effort,
            }
        )
        prompt = (
            f"You are operating epic {cursor.epic_id}, role {cursor.role}.\n"
            f"Current phase: {cursor.phase}; step: {cursor.step_id}.\n"
            f"GATE_IDENTITY session_id={cursor.session_id} epic_id={cursor.epic_id} step_id={cursor.step_id}\n"
            "Execution policy: approvals are disabled. Never request escalation, require_escalated permissions, "
            "or a second sandbox; run commands with the permissions already available and report a real denial.\n"
        )
        prompt += _phase_instruction(cursor, paths.project, engine)
        context_sync_pending = cursor.phase == "QA" and engine.qa_context_sync_pending(cursor)
        recovery_route = None if context_sync_pending else resolve_recovery_route(engine, cursor)
        qa_product_failure = bool(
            recovery_route is not None
            and recovery_route.action in {
                RecoveryAction.ROUTE_BUGFIX,
                RecoveryAction.WRITE_QA_FAILURE_AND_ROUTE_BUGFIX,
            }
        )
        gate_agent = (
            None
            if context_sync_pending or qa_product_failure
            else recovery_route.agent_id
            if recovery_route is not None
            else _phase_gate_agent(cursor.phase)
        )
        if cursor.phase == "CREATIVE":
            prompt += (
                "When CREATIVE is complete (artifact written and needs_creative closed on the same step), "
                "finish with `python3 $DEV_HUB/bin/loop.py finish --project <cwd> --step "
                f"{cursor.step_id}`. Do not edit cursor.json or generated activeContext.md. "
                "CREATIVE has no verifier gate — do not spawn verify-* agents. "
                "Do not mark the step completed; IMPLEMENT owns that after code lands."
            )
        elif context_sync_pending:
            prompt += (
                "accepted gate outcome=pass from verify-qa is already accepted; context-sync is the ONLY remaining worker.\n"
                "HARD: spawn agent_type=context-sync with fork_context=false; do not spawn verify-qa; "
                "do not call finish; do not re-run QA suites. "
                "If the previous context-sync was REJECTED (missing/invalid JSON fence), respawn the same "
                "worker — root-canon edits alone are not machine close without sync result fence. "
                "Child final response MUST be exactly one ```json object schema loop-result/v1 "
                "kind=sync with payload={}; "
                "emit no bare JSON and no prose outside the fence. "
                "FORBIDDEN create context-sync/ or sync-*.md. "
                "sync result=done closes QA atomically. Do not edit cursor.json or generated activeContext.md."
            )
        elif qa_product_failure:
            prompt += (
                "GATE CLOSE CONTRACT: merge all accepted QA product blockers into the QA artifact "
                "and bugfix queue, then finish QA once to route BUGFIX. Do not respawn verify-qa."
            )
        elif recovery_route is not None:
            prompt += (
                "GATE CLOSE CONTRACT: fix concrete accepted product blockers in parent or scoped IMPLEMENT workers when present, "
                f"then spawn only agent_type={recovery_route.agent_id} with the required pack. "
                "Stay in the same step life; do not call finish."
            )
        elif cursor.phase not in {"DECOMPOSE", "PLAN", "CLARIFY", "CREATIVE", "IMPLEMENT", "TASK", "REFACTOR", "SECURITY", "QA", "BUGFIX"}:
            prompt += (
                "Do not edit cursor.json or generated activeContext.md. "
                "This cursor phase is not part of the live loop contract; stop and request an explicit state migration. "
                "Do not search the product repo for hub scripts; use python3 $DEV_HUB/bin/loop.py only."
            )
        else:
            prompt += (
                "Work the current phase artifact and its declared checks. Do not edit cursor.json or generated "
                "activeContext.md. IMPLEMENT product work may be delegated to workers within the current shard; "
                "their results are not gate verdicts. When the work is complete, spawn the required gate; the boundary validates "
                "its single loop-result/v1 fence and the kernel owns all transitions. A rejected handoff means fix "
                "that handoff and repeat only that worker. Use python3 $DEV_HUB/bin/loop.py only."
            )
        if gate_agent:
            if recovery_route is not None:
                prompt += (
                    f" GATE CLOSE CONTRACT requires agent_type={gate_agent} after the indicated fixes; "
                    "the boundary accepts its result."
                )
            else:
                prompt += (
                    f" This phase requires exactly one {gate_agent} pre-finish gate before finish. "
                    f"Spawn it with fork_context=false and agent_type={gate_agent} after the phase work; "
                    "the child owns only the JSON fence; the boundary owns validation. "
                    "Do not require evidence_sha256."
                )
                if cursor.phase == "QA":
                    prompt += (
                        " After verify-qa FAIL: do not treat FAIL as 'cannot finish'. "
                        "Persist qa artifact + bugfix-queue, then call finish once to enter BUGFIX. "
                        "After verify-qa BLOCKED / missing runtime for a required lane: resolve it directly when safe "
                        "or spawn agent_type=runtime-bootstrap (≤2), re-run the lane, respawn verify-qa once per cycle — "
                        "FORBIDDEN prose-only exit (finish_not_committed). "
                        "After ≤2 bootstrap cycles, if lane still red or parent-visible activation is still "
                        "missing (false done counts): FORBIDDEN another runtime-bootstrap or verify-qa chase; "
                        "write runtime_bootstrap_failed queue + finish QA → BUGFIX."
                    )
                if cursor.phase == "BUGFIX":
                    prompt += (
                        " BUGFIX gate timing: spawn verify-bugfix only when every queue item is terminal, "
                        "verification.status=pass, and "
                        "`python3 $DEV_HUB/bin/loop.py check-bugfix-queue --project \"$PROJECT_ROOT\" --json` "
                        "returns ok:true (done_at/last_run_at copied from evidence_file.timestamp). "
                        "Accepted accepted gate outcome=pass from verify-bugfix atomically advances BUGFIX to re-QA; do not call "
                        "`finish --step BUGFIX` again after the gate is accepted. "
                        "This phase is one session for the whole queue — do not leave open items. "
                        "Exiting with open items or without finish after full close is finish_not_committed."
                    )
            prompt += _gate_protocol(cursor, paths.project, gate_agent, engine=engine)
        if cursor.phase != "CREATIVE" and not qa_product_failure:
            prompt += _gate_recovery_prompt(cursor, engine)
            prompt += _phase_incomplete_continue_prompt(cursor, engine)
        if cursor.phase == "DECOMPOSE":
            prompt += _decompose_retry_context(cursor, paths.project)
        prompt = f"{prompt}\n\n{engine.boundary.context(cursor)}"
        if not args.json:
            _print_step_banner(
                runtime=runtime_name,
                model=model,
                model_source=selection.source,
                cursor=cursor,
                settings=settings,
                effort=cli_effort,
            )
        session_run = supervisor.run_step(prompt, model=model, project=paths.project, session_id=cursor.session_id)
        cursor_after = engine.store.read()
        retry = engine.store.latest_event("retry")
        if not (
            session_run.transition is not None
            and session_run.transition.event == "retry"
            and retry is not None
            and bool((retry.get("details") or {}).get("gate_close_continue"))
            and str(retry.get("session_id") or "") == cursor.session_id
        ):
            steps += 1
        if session_run.transition is not None and session_run.transition.changed:
            _project_cursor_transition(
                project_root=paths.project,
                cursor_before=cursor,
                cursor_after=cursor_after,
                transition=session_run.transition,
                source="run",
            )
        elif cursor_after is not None and cursor_after.revision != cursor.revision:
            _project_cursor_transition(
                project_root=paths.project,
                cursor_before=cursor,
                cursor_after=cursor_after,
                source="run:implicit-transition",
            )
        if session_run.outcome == SessionOutcome.COMMITTED:
            return 0
        if session_run.outcome == SessionOutcome.PROGRESS_CONTINUE:
            # Reserved outcome (legacy partial BUGFIX). Current canon: one BUGFIX session
            # closes the whole queue — supervisors should not emit this for open items.
            continue
        if session_run.outcome == SessionOutcome.SESSION_ROTATED:
            # Soft retry minted a new session_id — rebuild GATE_IDENTITY prompt and
            # start a new runtime process. FORBIDDEN: reuse the prior session prompt.
            continue
        if session_run.outcome == SessionOutcome.STEP_RESTARTED:
            # Kernel minted a new session for the same active step; re-arm it in
            # this loop invocation rather than leaving an active orphan cursor.
            continue
        if session_run.outcome == SessionOutcome.STATE_CHANGED and session_run.result is not None:
            continue
        transition = session_run.transition
        status = transition.status.value if transition is not None else "halted"
        attempt = transition.attempt if transition is not None else cursor.attempt
        _report_failure(args, cursor, reason=session_run.reason, status=status, attempt=attempt, runtime=runtime_name, model=model, cursor_path=paths.cursor, result=session_run.result)
        return session_run.return_code
    halted = engine.halt("max_steps_exceeded")
    if cursor and cursor.epic_id:
        _project_transition(
            project_root=paths.project,
            epic_id=cursor.epic_id,
            phase="HALT",
            role=cursor.role,
            kind=cursor.kind,
            status=halted.status,
            source="halt",
        )
    _report_failure(args, cursor, reason="max_steps_exceeded", status=halted.status.value, attempt=halted.attempt, runtime=runtime_name, model=model, cursor_path=paths.cursor)
    return 1


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = _parser().parse_args(raw_argv)
    paths: LoopPaths | None = None
    try:
        paths = LoopPaths.for_project(args.project)
        settings = LoopSettings.load(hub_root=paths.hub, project_root=paths.project)
        settings.apply_environment()
        engine = LoopEngine(paths)
        if args.status or args.command == "status":
            _print(engine.status(), args.json)
            return 0
        if args.command == "doctor":
            result = engine.doctor()
            _print(result, args.json)
            return 0 if result.get("ok") else 1
        if args.command == "reconcile-board":
            cursor = engine.store.read()
            result = reconcile_board(
                paths.project,
                cursor=cursor,
                epic_id=args.epic,
                role=args.role,
            )
            _print(result, True)
            return 0 if result.get("ok") else 1
        if args.command == "check-references":
            cursor = engine.store.read()
            epic_id = args.epic or (cursor.epic_id if cursor else None)
            if not epic_id:
                _print({"ok": False, "error": "epic_required"}, True)
                return 2
            role = args.role
            if role in {"", "auto"}:
                if cursor and cursor.epic_id == epic_id:
                    role = cursor.role
                else:
                    role = resolve_epic_role(paths.project, epic_id, "auto", kind=args.kind)
            result = inspect_reference_integrity(paths.project, role, epic_id)
            _print(result, True)
            return 0 if result.get("ok") else 1
        if args.command == "validate":
            if not args.payload:
                _print(
                    {
                        "ok": False,
                        "error": "--payload is required",
                        "hint": (
                        "validate checks a JSON payload, not an implement yaml step. "
                        "For gate diagnostics use: python3 $DEV_HUB/bin/loop.py validate --schema "
                        "loop-result/v1 --project \"$PROJECT_ROOT\" "
                        "--payload '{\"schema\":\"loop-result/v1\",...}'. "
                            "For touched-path scope use: python3 $DEV_HUB/bin/loop.py scope --project \"$PROJECT_ROOT\" --json. "
                            "Do not pass --epic/--step alone; those flags do not select a step artifact here."
                        ),
                    },
                    True,
                )
                return 2
            schema = args.schema
            if not schema:
                _print({"ok": False, "error": "--schema is required"}, True)
                return 2
            raw_payload: object
            if isinstance(args.payload, str):
                try:
                    raw_payload = json.loads(args.payload)
                except json.JSONDecodeError as exc:
                    _print(
                        {
                            "schema": "loop-validate-result/v1",
                            "schema_id": schema,
                            "valid": False,
                            "errors": [str(exc)],
                            "diagnostic_codes": ["verdict_json_decode_error"],
                        },
                        True,
                    )
                    return 2
            else:
                raw_payload = args.payload
            identity = None
            cursor = engine.store.read()
            if cursor is not None and isinstance(raw_payload, dict):
                if schema == SCHEMA_LOOP_RESULT:
                    agent = str(raw_payload.get("agent_id") or "").strip()
                    if not agent:
                        agent = {
                            "gate": LoopEngine._required_gate_agent(cursor.phase) or "",
                            "sync": "context-sync",
                            "repair": "gate-repair",
                            "fix": "bugfix-fix",
                        }.get(str(raw_payload.get("kind") or ""), "")
                    identity = BoundaryIdentity(
                        session_id=cursor.session_id,
                        epic_id=cursor.epic_id,
                        step_id=cursor.step_id,
                        agent_id=agent or None,
                    )
            result = validate_boundary(schema, raw_payload, identity=identity)
            _print(result.as_dict(), True)
            return 0 if result.valid else 2
        if args.command == "scope":
            cursor = engine.store.read()
            if cursor is None:
                _print({"ok": False, "error": "cursor_missing"}, True)
                return 2
            result = BoundaryService(paths).scope(cursor)
            _print(result, args.json)
            return 0 if result["ok"] else 1
        if args.command == "checklist-ref":
            cursor = engine.store.read()
            if cursor is None:
                _print({"ok": False, "error": "cursor_missing"}, True)
                return 2
            agent_id = LoopEngine._required_gate_agent(cursor.phase)
            if not agent_id:
                _print(
                    {
                        "ok": False,
                        "error": "checklist_ref_unavailable",
                        "reason": f"no verifier gate for current phase {cursor.phase}",
                    },
                    True,
                )
                return 2
            checklist_ref = checklist_prompt_block(
                paths.project,
                role=cursor.role,
                epic_id=cursor.epic_id,
                step_id=cursor.step_id,
                agent_id=agent_id,
                kind=cursor.kind,
            )
            if checklist_ref.startswith("CHECKLIST_REF invalid:"):
                _print(
                    {
                        "ok": False,
                        "agent_id": agent_id,
                        "error": "checklist_ref_unavailable",
                        "reason": checklist_ref.removeprefix("CHECKLIST_REF invalid: "),
                    },
                    True,
                )
                return 1
            _print({"ok": True, "agent_id": agent_id, "checklist_ref": checklist_ref}, True)
            return 0
        if args.command == "preflight":
            epic_id = _epic(args, engine)
            role = resolve_epic_role(paths.project, epic_id, args.role, kind=args.kind)
            if role != "app":
                _print(
                    {
                        "ok": False,
                        "error": "preflight_role_not_supported",
                        "role": role,
                        "hint": "APP preflight is only for role=app; use the role-specific decompose gate otherwise.",
                    },
                    True,
                )
                return 2
            try:
                queue = validate_app_preflight(paths.project, role, epic_id)
            except (ValueError, FileNotFoundError, OSError) as exc:
                _print(
                    {
                        "ok": False,
                        "epic_id": epic_id,
                        "role": role,
                        "phase": "DECOMPOSE",
                        "next_phase": "APP IMPLEMENT",
                        "gate": "verify-decompose",
                        "error": str(exc),
                    },
                    True,
                )
                return 1
            _print(
                {
                    "ok": True,
                    "epic_id": epic_id,
                    "role": role,
                    "phase": "DECOMPOSE",
                    "next_phase": "APP IMPLEMENT",
                    "gate": "verify-decompose",
                    "steps": [step.step_id for step in queue.steps],
                    "checks": [
                        "canonical_ac_ids_and_quotes",
                        "requirements_coverage",
                        "files_produces",
                        "verify_commands",
                        "split_rationale",
                    ],
                    "status": "preflight_pass",
                },
                True,
            )
            return 0
        if args.command in {"check-bugfix-queue", "sync-bugfix-queue"}:
            cursor = engine.store.read()
            epic_id = args.epic or (cursor.epic_id if cursor else None)
            if not epic_id:
                _print(
                    {
                        "ok": False,
                        "error": "epic_required",
                        "hint": "Pass --epic or run while a BUGFIX cursor is active.",
                    },
                    True,
                )
                return 2
            role = args.role
            if role in {"", "auto"}:
                if cursor and cursor.epic_id == epic_id:
                    role = cursor.role
                else:
                    role = resolve_epic_role(paths.project, epic_id, "auto", kind=args.kind)
            if args.command == "sync-bugfix-queue":
                ready, reason = sync_bugfix_queue_evidence(paths.project, role, epic_id)
                payload = {
                    "ok": ready,
                    "epic_id": epic_id,
                    "role": role,
                    "reason": reason,
                    "contract": (
                        "new runtime evidence timestamps are copied into item.done_at and "
                        "verification.last_run_at; older evidence never moves an anchor backwards."
                    ),
                }
                _print(payload, True)
                return 0 if ready else 1
            # ``check`` is deliberately read-only.  Evidence materialization is
            # an explicit ``sync-bugfix-queue`` operation; a diagnostic command
            # must never rewrite the queue it is reporting on.
            ready, reason = bugfix_queue_state(paths.project, role, epic_id)
            payload = {
                "ok": ready,
                "epic_id": epic_id,
                "role": role,
                "reason": reason,
                "contract": (
                    "check is read-only; evidence_file must be immutable and its evidence_sha256 "
                    "must match the captured bytes. Use sync-bugfix-queue explicitly to materialize "
                    "a legacy mutable capture before checking again."
                ),
            }
            _print(payload, True)
            return 0 if ready else 1
        if args.command == "start":
            epic_id = _epic(args, engine)
            role = resolve_epic_role(paths.project, epic_id, args.role, kind=args.kind)
            cursor = engine.start(epic_id, role)
            projection_result = _project_transition(
                project_root=paths.project,
                epic_id=cursor.epic_id,
                phase=cursor.phase,
                role=cursor.role,
                kind=cursor.kind,
                status=cursor.status,
                source="start",
            )
            payload = cursor.to_dict()
            payload.update(_projection_fields(projection_result))
            _print(payload, args.json)
            return 0
        if args.command == "implement-flush":
            from .implement_schema import flush_implement_for_verify

            cursor = engine.store.read()
            if cursor is None:
                _print({"ok": False, "error": "cursor_missing"}, True)
                return 2
            queue = load_queue(paths.project, cursor.role, cursor.epic_id)
            step = next((item for item in queue.steps if item.step_id == cursor.step_id), None)
            if step is None:
                _print(
                    {"ok": False, "error": f"step_missing:{cursor.step_id}"},
                    True,
                )
                return 2
            path = implement_path(paths.project, queue.role, queue.epic_id, step)
            model = flush_implement_for_verify(
                path,
                expected_step_id=cursor.step_id,
                expected_plan_id=queue.epic_id,
                role=queue.role,
                title=step.title,
                decompose=load_step_decompose(paths.project, queue, step),
            )
            _print(
                {
                    "ok": True,
                    "event": "implement_flushed",
                    "path": str(path),
                    "status": model.status,
                    "checkpoints": [{"id": cp.id, "status": cp.status} for cp in model.checkpoints],
                },
                args.json,
            )
            return 0
        if args.command in {"implement-seed", "implement-validate"}:
            from .implement_schema import (
                ensure_implement_artifact,
                implement_artifact_problems,
            )

            cursor = engine.store.read()
            if cursor is None:
                _print({"ok": False, "error": "cursor_missing"}, True)
                return 2
            queue = load_queue(paths.project, cursor.role, cursor.epic_id)
            step = next((item for item in queue.steps if item.step_id == cursor.step_id), None)
            if step is None:
                _print(
                    {"ok": False, "error": f"step_missing:{cursor.step_id}"},
                    True,
                )
                return 2
            path = implement_path(paths.project, queue.role, queue.epic_id, step)
            decompose = load_step_decompose(paths.project, queue, step)
            if args.command == "implement-seed":
                result = ensure_implement_artifact(
                    path,
                    role=queue.role,
                    epic_id=queue.epic_id,
                    step_id=step.step_id,
                    title=step.title,
                    decompose=decompose,
                    overwrite=False,
                )
                structural = implement_artifact_problems(
                    path,
                    expected_step_id=cursor.step_id,
                    expected_plan_id=queue.epic_id,
                    require_wire_evidence=False,
                )
                result["event"] = "implement_seeded"
                result["structural_ok"] = not structural
                result["structural_problems"] = structural
                _print(result, args.json)
                return 0 if not structural else 1
            if args.command == "implement-validate":
                ensure_implement_artifact(
                    path,
                    role=queue.role,
                    epic_id=queue.epic_id,
                    step_id=step.step_id,
                    title=step.title,
                    decompose=decompose,
                    overwrite=False,
                )
                structural = implement_artifact_problems(
                    path,
                    expected_step_id=cursor.step_id,
                    expected_plan_id=queue.epic_id,
                    require_wire_evidence=False,
                )
                flush_ready = implement_artifact_problems(
                    path,
                    expected_step_id=cursor.step_id,
                    expected_plan_id=queue.epic_id,
                    require_wire_evidence=bool(decompose.get("wire_complete_required") is True),
                )
                payload = {
                    "ok": not structural,
                    "event": "implement_validated",
                    "path": str(path),
                    "structural_ok": not structural,
                    "structural_problems": structural,
                    "flush_ready": not flush_ready,
                    "flush_problems": flush_ready,
                    "hint": (
                        None
                        if not flush_ready
                        else (
                            "Identity/scaffold OK after seed; fill non-empty wire_complete "
                            "evidence and done|files|tests before implement-flush. "
                            "FORBIDDEN: gate-repair for identity/scaffold gaps."
                        )
                    ),
                }
                _print(payload, args.json)
                return 0 if not structural else 1

        if args.command == "board-sync":
            cursor = engine.store.read()
            target_epic = args.epic or (cursor.epic_id if cursor else None)
            if not target_epic:
                _print({"ok": False, "error": "--epic is required when no active cursor exists"}, args.json)
                return 2

            active_cursor = cursor is not None and cursor.epic_id == target_epic
            role = cursor.role if active_cursor else args.role
            if not active_cursor and role == "auto":
                try:
                    role = resolve_epic_role(paths.project, target_epic, role="auto", kind=args.kind)
                except (FileNotFoundError, ValueError):
                    role = "app"

            kind = cursor.kind if active_cursor else args.kind
            if not active_cursor and kind is None:
                try:
                    kind = resolve_epic_kind(paths.project, target_epic, role=role)
                except (FileNotFoundError, ValueError):
                    kind = None

            phase = cursor.phase if active_cursor else "QUEUED"
            if not phase:
                phase = "QUEUED"

            from ..board_projection.mapping import load_board_epic_map, resolve_map_path
            map_path = resolve_map_path(paths.project)
            current_map = load_board_epic_map(map_path)
            entry = current_map.epics.get(target_epic)
            if args.phase:
                # Explicit override (e.g. closed BUGFIX → DONE without inventing plan/).
                phase = args.phase
            elif entry and entry.last_phase and not active_cursor:
                phase = entry.last_phase
            elif not active_cursor and plan_path(
                paths.project,
                role,
                target_epic,
                kind=kind or "feature",
            ).is_file():
                phase = "PLAN"

            result = project_epic_phase(
                project_root=paths.project,
                epic_id=target_epic,
                phase=phase,
                role=role,
                kind=kind,
                title=str(args.title or ""),
                description=str(args.summary or ""),
            )
            success = result.status in {"success", "disabled"}
            payload = {
                "ok": success,
                "epic_id": target_epic,
                "status": result.status,
                "phase": phase,
                "external_id": result.external_id,
                "disabled_reason": result.disabled_reason,
                "error": result.error,
            }
            payload.update(_projection_fields(result))
            _print(payload, args.json)
            return 0 if success else 1
        if args.command == "board-docs":
            cursor = engine.store.read()
            target_epic = args.epic or (cursor.epic_id if cursor else None)
            if not target_epic:
                _print({"ok": False, "error": "--epic is required when no active cursor exists"}, args.json)
                return 2
            role = cursor.role if (cursor and cursor.epic_id == target_epic) else args.role
            kind = cursor.kind if (cursor and cursor.epic_id == target_epic) else args.kind
            result = publish_board_docs(
                project_root=paths.project,
                epic_id=target_epic,
                role=role,
                kind=kind,
                include_plan=not args.no_plan,
                include_prompt=not args.no_prompt,
            )
            success = result.status == "success"
            payload = {
                "ok": success,
                "epic_id": result.epic_id,
                "status": result.status,
                "external_id": result.external_id,
                "local_path": result.local_path,
                "attached": result.attached,
                "disabled_reason": result.disabled_reason,
                "error": result.error,
            }
            _print(payload, args.json)
            return 0 if success else 1
        if args.command == "project-docs":
            result = publish_project_docs(
                project_root=paths.project,
                files=list(args.docs_files or []),
                folder_name=args.folder,
            )
            success = result.status == "success"
            payload = {
                "ok": success,
                "status": result.status,
                "published": result.published,
                "disabled_reason": result.disabled_reason,
                "error": result.error,
            }
            _print(payload, args.json)
            return 0 if success else 1
        if args.command == "finish":
            cursor_before = engine.store.read()
            transition = engine.finish(step_id=args.step)
            cursor_after = engine.store.read()
            projection_result, completed_projection = _project_finish_transition(
                project_root=paths.project,
                cursor_before=cursor_before,
                cursor_after=cursor_after,
                transition=transition,
            )
            payload = {
                "event": transition.event,
                "status": transition.status.value,
                "phase": transition.phase,
                "step_id": transition.step_id,
            }
            payload.update(_projection_fields(projection_result))
            if completed_projection is not None and cursor_before is not None:
                payload.update(
                    {
                        "completed_epic_id": cursor_before.epic_id,
                        "completed_external_id": completed_projection.external_id,
                        "completed_projection_status": completed_projection.status,
                        "completed_projection_error": completed_projection.error,
                    }
                )
            _print(payload, args.json)
            return 0
        if args.command == "halt":
            cursor_before = engine.store.read()
            transition = engine.halt(args.reason)
            projection_result = _project_transition(
                project_root=paths.project,
                epic_id=cursor_before.epic_id if cursor_before else "",
                phase="HALT",
                role=cursor_before.role if cursor_before else "app",
                kind=cursor_before.kind if cursor_before else None,
                status=transition.status,
                source="halt",
            )
            payload = {
                "event": transition.event,
                "status": transition.status.value,
                "phase": transition.phase,
                "step_id": transition.step_id,
            }
            payload.update(_projection_fields(projection_result))
            _print(payload, args.json)
            return 0
        if args.command == "rewind":
            if not args.phase:
                _print({"ok": False, "error": "--phase is required for rewind"}, args.json)
                return 2
            cursor_before = engine.store.read()
            transition = engine.rewind(args.phase, reason=args.reason, step_id=args.step)
            projection_result = _project_transition(
                project_root=paths.project,
                epic_id=cursor_before.epic_id if cursor_before else "",
                phase=transition.phase,
                role=cursor_before.role if cursor_before else "app",
                kind=cursor_before.kind if cursor_before else None,
                status=transition.status,
                source="rewind",
            )
            payload = {
                "event": transition.event,
                "status": transition.status.value,
                "phase": transition.phase,
                "step_id": transition.step_id,
            }
            payload.update(_projection_fields(projection_result))
            _print(payload, args.json)
            return 0
        if args.command == "reopen":
            if not args.epic:
                _print({"ok": False, "error": "--epic is required for reopen"}, args.json)
                return 2
            transition = engine.reopen_after_post_acceptance_defect(
                args.epic,
                reason=args.reason,
            )
            _print(
                {
                    "event": transition.event,
                    "status": transition.status.value,
                    "phase": transition.phase,
                    "step_id": transition.step_id,
                    "reason": transition.reason,
                },
                args.json,
            )
            return 0
        return run(args)
    except (ValueError, FileNotFoundError, TransitionError) as exc:
        report = capture_exception(
            exc,
            operation=f"cli.{args.command}",
            project_root=paths.project if paths is not None else None,
            context={
                "command": args.command,
                "epic_id": args.epic,
                "phase": args.phase,
            },
        )
        _print(
            {
                "ok": False,
                "error": str(exc),
                "diagnostic_id": report["error_id"],
                "diagnostic_path": report.get("diagnostic_path"),
            },
            True,
        )
        return 2
    except Exception as exc:
        report = capture_exception(
            exc,
            operation=f"cli.{args.command}",
            project_root=paths.project if paths is not None else None,
            context={
                "command": args.command,
                "epic_id": args.epic,
                "phase": args.phase,
            },
        )
        _print(
            {
                "ok": False,
                "error": str(exc),
                "diagnostic_id": report["error_id"],
                "diagnostic_path": report.get("diagnostic_path"),
            },
            True,
        )
        return 1
        return 2
