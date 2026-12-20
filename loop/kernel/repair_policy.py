from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .verdict import blocker_id_of


_PATH_LINE_RANGE_RE = re.compile(r"^(?P<path>.*?):\d+(?:-\d+)?$")


@dataclass(frozen=True)
class BlockerHandoff:
    """Machine-normalized FAIL/BLOCKED rows for the repair boundary.

    A verifier may describe a missing allow-list entry using a directory or a
    path copied from a role-less legacy layout.  Those are prompt-boundary
    diagnostics, not files that gate-repair should edit.  Concrete product
    rows stay in ``repair_rows``; malformed SoT rows are kept in
    ``protocol_rows`` and expanded into ``canonical_paths`` for the parent to
    rebuild its prompt.
    """

    repair_rows: tuple[str, ...] = ()
    protocol_rows: tuple[str, ...] = ()
    canonical_paths: tuple[str, ...] = ()


def _project_relative(project: Path, path: Path) -> str:
    try:
        return path.absolute().relative_to(project.absolute()).as_posix()
    except ValueError:
        return path.as_posix()


def _canonical_plan_paths(
    project: Path,
    role: str,
    epic_id: str,
    *,
    kind: str = "feature",
) -> list[Path]:
    """Return concrete plan/index/shard files for the active epic."""

    # Keep this import local: index.py uses repair_policy for other policy
    # helpers in some runtime configurations.
    from .index import index_path, load_queue, plan_path

    paths: list[Path] = [
        plan_path(project, role, epic_id, kind=kind),
        index_path(project, role, epic_id, kind=kind),
    ]
    try:
        queue = load_queue(project, role, epic_id, kind=kind)
    except (FileNotFoundError, ValueError, OSError):
        queue = None
    if queue is not None:
        for step in queue.steps:
            if step.shard:
                paths.append(queue.path.parent / "steps" / Path(step.shard).name)
    return paths


def _canonicalize_plan_reference(
    project: Path,
    role: str,
    epic_id: str,
    raw_path: str,
    *,
    kind: str = "feature",
) -> tuple[list[Path], bool]:
    """Map a plan directory/role-less path to concrete current-epic files.

    The boolean reports whether the input was a malformed SoT reference.  It
    deliberately does not treat arbitrary product directories as plan roots.
    """

    normalized = str(raw_path or "").strip().replace("\\", "/")
    if not normalized:
        return [], False
    line_range = _PATH_LINE_RANGE_RE.match(normalized)
    if line_range is not None:
        normalized = line_range.group("path").strip()
    had_trailing_slash = normalized.endswith("/")
    candidate_text = normalized.rstrip("/")
    candidate = Path(candidate_text)
    if candidate.is_absolute():
        try:
            candidate_text = candidate.resolve().relative_to(project.resolve()).as_posix()
        except ValueError:
            return [], False

    parts = tuple(part for part in Path(candidate_text).parts if part not in {".", ""})
    try:
        plan_index = parts.index("plan")
    except ValueError:
        concrete = Path(candidate_text)
        if not concrete.is_absolute():
            concrete = project / concrete
        if line_range is not None and concrete.is_file():
            return [concrete], True
        return [], False
    if plan_index + 1 >= len(parts) or parts[plan_index + 1] != epic_id:
        return [], False

    suffix = parts[plan_index + 2 :]
    from .index import plan_path

    canonical_root = plan_path(project, role, epic_id, kind=kind).parent.parent
    canonical = canonical_root.joinpath(*suffix) if suffix else canonical_root
    # A role-less path such as memory-bank/plan/E1/... is always a mismatch
    # for a managed role, even when the product happens to contain that old
    # directory on disk.
    expected_prefix = ("memory-bank", role, *(() if kind == "feature" else (kind,)), "plan", epic_id)
    role_mismatch = tuple(parts[: len(expected_prefix)]) != expected_prefix

    is_directory = had_trailing_slash or candidate.is_dir() or canonical.is_dir()
    if is_directory:
        if canonical == canonical_root or canonical == canonical_root / "yaml":
            return _canonical_plan_paths(project, role, epic_id, kind=kind), True
        if canonical == canonical_root / "yaml" / "steps":
            steps = canonical / "steps"
            return sorted(steps.glob("*.yaml")) if steps.is_dir() else [], True
        if canonical.is_dir():
            return sorted(canonical.glob("*.yaml")), True
        return [], True
    if canonical == canonical_root:
        return _canonical_plan_paths(project, role, epic_id, kind=kind), True
    # Only return a mapped file when it is a concrete file in the canonical
    # tree.  This prevents a typo from becoming an invented repair target.
    if canonical.is_file():
        return [canonical], role_mismatch
    return [], role_mismatch


def normalize_blocker_handoff(
    rows: list[str],
    *,
    project: Path,
    role: str,
    epic_id: str,
    kind: str = "feature",
) -> BlockerHandoff:
    """Normalize directory/legacy SoT rows before constructing gate-repair.

    ``allow_sot_missing`` describes the verifier's input boundary.  It must
    never be handed to a write-only child as a directory edit.  The parent
    receives the current concrete plan/index/shard paths and can re-run the
    verifier with a corrected ALLOW READ section.
    """

    repair_rows: list[str] = []
    protocol_rows: list[str] = []
    canonical_paths: list[str] = []
    seen_repair: set[str] = set()
    seen_paths: set[str] = set()

    for raw in rows:
        row = " ".join(str(raw or "").split())
        match = re.match(r"^(?P<id>[^\s|]+)\s*\|\s*(?P<path>[^|]+?)\s*\|\s*(?P<fix>.+)$", row)
        if match is None:
            protocol_rows.append(row)
            continue
        blocker_id = match.group("id").strip()
        raw_path = match.group("path").strip()
        fix = match.group("fix").strip()
        mapped, malformed = _canonicalize_plan_reference(
            project,
            role,
            epic_id,
            raw_path,
            kind=kind,
        )
        is_allow_sot = blocker_id.lower().startswith("gate_repair:allow_sot_missing") or blocker_id.lower() == "allow_sot_missing"
        if is_allow_sot:
            protocol_rows.append(row)
            targets = mapped or _canonical_plan_paths(project, role, epic_id, kind=kind)
            for target in targets:
                label = _project_relative(project, target)
                if label not in seen_paths:
                    seen_paths.add(label)
                    canonical_paths.append(label)
            continue

        if mapped and malformed:
            for target in mapped:
                label = _project_relative(project, target)
                normalized_row = f"{blocker_id} | {label} | {fix}"
                if normalized_row not in seen_repair:
                    seen_repair.add(normalized_row)
                    repair_rows.append(normalized_row)
            continue

        if row not in seen_repair:
            seen_repair.add(row)
            repair_rows.append(row)

    return BlockerHandoff(
        repair_rows=tuple(repair_rows),
        protocol_rows=tuple(protocol_rows),
        canonical_paths=tuple(canonical_paths),
    )

_UNRECOGNIZED_ARGV_RE = re.compile(
    r"unrecognized arguments?|unknown (?:option|argument|flag)|invalid (?:option|argument|flag)|"
    r"no such (?:option|command|flag)|argparse|usage:",
    re.IGNORECASE,
)
_REJECTED_TOKEN_RE = re.compile(
    r"(?:unrecognized arguments?|unknown (?:option|argument|flag)|invalid (?:option|argument|flag))"
    r"\s*:?\s*(?P<token>--?\S+)",
    re.IGNORECASE,
)
_JOURNEY_FLAG_RE = re.compile(r"--journey\b", re.IGNORECASE)
_BROWSER_SCOPE_RE = re.compile(
    r"browser_scope_mismatch|current epic is|not registered for epic|requires --epic",
    re.IGNORECASE,
)
_CURRENT_EPIC_RE = re.compile(r"current epic is\s+(?P<epic>[A-Za-z0-9_.-]+)", re.IGNORECASE)
_TARGET_EPIC_RE = re.compile(
    r"(?:targets?|targeting|--epic)\s+(?P<epic>[A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)
_VERIFY_FROZEN_RE = re.compile(
    r"verify[_ -]?frozen|stale verify|rejected argv|frozen.*(?:argv|schema)",
    re.IGNORECASE,
)
_EVIDENCE_SPLIT_RE = re.compile(
    r"evidence[_ -]?source[_ -]?split|claim.*(?:split|drift)|(?:split|drift).*claim|"
    r"(?:shard|copy|source).*(?:mismatch|drift)",
    re.IGNORECASE,
)

# Abstract contradiction classes. New patterns should map into these buckets
# instead of inventing one-off repair prose.
CONTRADICTION_CLASS_CONTRACT_RUNTIME = "contract_runtime_mismatch"
CONTRADICTION_CLASS_EVIDENCE_SPLIT = "evidence_source_split"
CONTRADICTION_CLASS_VERIFY_FROZEN = "verify_frozen_against_fix"
CONTRADICTION_CLASS_SCOPE_STARVATION = "scope_starvation"

STRATEGY_ALIGN_CONTRACT = "align_contract_to_runtime"
STRATEGY_WIDEN_WRITE = "widen_write_surface"
STRATEGY_REDERIVE_VERIFY = "rederive_verify_after_edit"
STRATEGY_ALTERNATE_PROBE = "alternate_equivalent_probe"
STRATEGY_ESCALATE = "escalate_need_human"

_CONTRACT_RUNTIME_IDS = frozenset(
    {
        "verify_browser_arg_rejected",
        "verify_arg_rejected",
        "verify_cli_rejected",
        "runner_arg_rejected",
        "command_arg_rejected",
        "capability_arg_rejected",
        "verify_command_invalid",
    }
)
_VERIFY_FROZEN_IDS = frozenset({"verify_frozen_against_fix", "stale_verify"})
_EVIDENCE_SPLIT_IDS = frozenset({"evidence_source_split", "evidence_claim_drift"})
_SCOPE_STARVATION_IDS = frozenset({"scope_starvation", "allow_write_too_narrow"})


@dataclass(frozen=True)
class RepairStrategy:
    id: str
    intent: str
    allowed: str
    forbidden: str


STRATEGIES: tuple[RepairStrategy, ...] = (
    RepairStrategy(
        id=STRATEGY_ALIGN_CONTRACT,
        intent=(
            "Rewrite verify/checkpoint/test-matrix commands so they match the real "
            "runtime CLI/API that already exists."
        ),
        allowed=(
            "Edit contract surfaces that still encode the rejected argv/schema; "
            "prefer the documented supported runner interface."
        ),
        forbidden=(
            "Do not invent new product runner flags just to preserve a bad plan string "
            "when the runner is outside the current write allowlist."
        ),
    ),
    RepairStrategy(
        id=STRATEGY_WIDEN_WRITE,
        intent=(
            "If the same broken contract string still lives in sibling artifacts, "
            "expand ALLOW WRITE to every concrete duplicate path needed to clear the class."
        ),
        allowed=(
            "Include decompose shard, implement artifact, and any other concrete file "
            "that still carries the rejected command/claim."
        ),
        forbidden=(
            "Do not widen to unrelated modules, whole directories, or speculative refactors."
        ),
    ),
    RepairStrategy(
        id=STRATEGY_REDERIVE_VERIFY,
        intent=(
            "After contract edits, recompute VERIFY from the updated SoT instead of "
            "replaying the argv that the blocker already rejected."
        ),
        allowed=(
            "Reload decompose `verify:` / checkpoint commands (or the documented "
            "equivalent capability check) and run that refreshed command."
        ),
        forbidden=(
            "Do not freeze the failed/rejected argv into VERIFY across repair cycles."
        ),
    ),
    RepairStrategy(
        id=STRATEGY_ALTERNATE_PROBE,
        intent=(
            "If the primary probe cannot express the acceptance claim on this host, "
            "try one documented equivalent probe that proves the same AC."
        ),
        allowed=(
            "Use an already-supported runner mode/capability that maps to the same "
            "acceptance claim; keep evidence typed and scoped."
        ),
        forbidden=(
            "Do not invent an unrelated green command that does not prove the blocker claim."
        ),
    ),
    RepairStrategy(
        id=STRATEGY_ESCALATE,
        intent=(
            "If strategies above leave the same remaining_blockers unchanged, stop thrashing "
            "and escalate with a concrete contradiction diagnosis."
        ),
        allowed=("Emit status=fail with remaining_blockers naming the unresolved class."),
        forbidden=("Do not endlessly respawn with identical stale VERIFY."),
    ),
)


def classify_blocker_row(row: str) -> str | None:
    text = " ".join(str(row or "").split())
    if not text:
        return None
    blocker_id = blocker_id_of(text).lower()
    fix = ""
    matched = re.match(
        r"^[^\s|]+\s*\|\s*[^|]+?\s*\|\s*(?P<fix>.+)$",
        text,
    )
    if matched is not None:
        fix = matched.group("fix")
    blob = f"{blocker_id} {fix}".lower()
    if blocker_id in _VERIFY_FROZEN_IDS or _VERIFY_FROZEN_RE.search(blob):
        return CONTRADICTION_CLASS_VERIFY_FROZEN
    if blocker_id in _EVIDENCE_SPLIT_IDS or _EVIDENCE_SPLIT_RE.search(blob):
        return CONTRADICTION_CLASS_EVIDENCE_SPLIT
    if blocker_id in _SCOPE_STARVATION_IDS or "scope_starvation" in blob:
        return CONTRADICTION_CLASS_SCOPE_STARVATION
    if (
        blocker_id in _CONTRACT_RUNTIME_IDS
        or "arg_rejected" in blocker_id
        or "cli_rejected" in blocker_id
        or _UNRECOGNIZED_ARGV_RE.search(blob)
        or "align" in blob and ("cli" in blob or "runner" in blob or "command" in blob)
        or _BROWSER_SCOPE_RE.search(blob)
    ):
        return CONTRADICTION_CLASS_CONTRACT_RUNTIME
    if "implement" in blob and "shard" in blob and ("mismatch" in blob or "drift" in blob):
        return CONTRADICTION_CLASS_EVIDENCE_SPLIT
    if "allow write" in blob or "out of scope" in blob or "scope" in blob and "starv" in blob:
        return CONTRADICTION_CLASS_SCOPE_STARVATION
    return None


def classify_blocker_rows(rows: list[str]) -> set[str]:
    classes: set[str] = set()
    for row in rows:
        classified = classify_blocker_row(row)
        if classified:
            classes.add(classified)
    return classes


def extract_rejected_tokens(text: str) -> set[str]:
    found: set[str] = set()
    for match in _REJECTED_TOKEN_RE.finditer(str(text or "")):
        token = match.group("token").strip().rstrip(";,)")
        if token:
            found.add(token)
    if _JOURNEY_FLAG_RE.search(str(text or "")) and "unrecognized" in str(text or "").lower():
        found.add("--journey")
    return found


def verify_contradicts_blocker(*, verify_command: str, blocker_row: str) -> bool:
    """True when VERIFY still encodes the rejected contract the blocker asks to remove."""
    verify = str(verify_command or "")
    row = str(blocker_row or "")
    if not verify.strip() or not row.strip():
        return False
    contradiction_class = classify_blocker_row(row)
    if contradiction_class not in {
        CONTRADICTION_CLASS_CONTRACT_RUNTIME,
        CONTRADICTION_CLASS_VERIFY_FROZEN,
    }:
        return False
    if _BROWSER_SCOPE_RE.search(row):
        if "scripts/run_browser_qa.py" not in verify:
            return False
        current = _CURRENT_EPIC_RE.search(row)
        target = _TARGET_EPIC_RE.search(row)
        verify_epics = re.findall(
            r"(?:--epic(?:=|\s+))(?P<epic>[A-Za-z0-9_.-]+)",
            verify,
            flags=re.IGNORECASE,
        )
        if "requires --epic" in row.lower() and not verify_epics:
            return True
        if current and verify_epics:
            current_epic = current.group("epic")
            if target and target.group("epic") != current_epic:
                return any(
                    epic == target.group("epic")
                    or epic.startswith(target.group("epic"))
                    or target.group("epic").startswith(epic)
                    for epic in verify_epics
                )
            return any(epic != current_epic for epic in verify_epics)
        return bool(target and verify_epics and target.group("epic") in verify_epics)
    rejected = extract_rejected_tokens(row)
    if not rejected:
        # Fall back: journey-style invented flags called out by id/fix prose.
        if "--journey" in verify and (
            "journey" in row.lower() or "arg_rejected" in blocker_id_of(row).lower()
        ):
            return True
        return False
    return any(token in verify for token in rejected)


def strategies_for_classes(classes: set[str]) -> list[RepairStrategy]:
    if not classes:
        return list(STRATEGIES)
    ordered = list(STRATEGIES)
    if CONTRADICTION_CLASS_CONTRACT_RUNTIME in classes:
        # Prefer contract alignment + verify re-derive before alternate probes.
        priority = {
            STRATEGY_ALIGN_CONTRACT: 0,
            STRATEGY_WIDEN_WRITE: 1,
            STRATEGY_REDERIVE_VERIFY: 2,
            STRATEGY_ALTERNATE_PROBE: 3,
            STRATEGY_ESCALATE: 4,
        }
        ordered.sort(key=lambda item: priority.get(item.id, 99))
    return ordered


def gate_repair_self_heal_protocol() -> str:
    strategy_lines: list[str] = []
    for item in STRATEGIES:
        strategy_lines.append(
            f"- `{item.id}`: {item.intent} Allowed: {item.allowed} Forbidden: {item.forbidden}"
        )
    return "\n".join(
        [
            "CONTRADICTION SELF-HEAL (hard invariants, flexible strategy choice):",
            "When BLOCKERS describe a contradiction between contract and runtime/evidence,",
            "choose a safe resolution instead of replaying the failing command blindly.",
            "Classes:",
            f"- `{CONTRADICTION_CLASS_CONTRACT_RUNTIME}`: plan/verify/test command rejects on real CLI/API.",
            f"- `{CONTRADICTION_CLASS_EVIDENCE_SPLIT}`: the same claim diverges across shard/implement/plan copies.",
            f"- `{CONTRADICTION_CLASS_VERIFY_FROZEN}`: parent VERIFY still embeds the rejected argv/schema.",
            f"- `{CONTRADICTION_CLASS_SCOPE_STARVATION}`: ALLOW WRITE is too narrow to clear remaining copies.",
            "Strategy menu (DEFAULT starting order; skip or reorder when the evidence justifies it, "
            "and record decision/why/verify):",
            *strategy_lines,
            "Execution rules:",
            "1) Read ALLOW WRITE paths first; classify the blocker into one of the classes above.",
            "2) Use one strategy at a time and switch when its evidence does not address the class; "
            "record what changed via fixed/remaining blockers.",
            "3) After contract edits, RECOMPUTE the verification command from the updated SoT "
            "(decompose `verify:` / checkpoint / documented equivalent). "
            "FORBIDDEN: re-run a VERIFY argv that still contains tokens the blocker rejected.",
            "4) If parent VERIFY contradicts the blocker class, treat that as "
            f"`{CONTRADICTION_CLASS_VERIFY_FROZEN}`: ignore the stale VERIFY argv, repair the contract, "
            "then run the recomputed command.",
            "5) If duplicates remain outside ALLOW WRITE, status=partial|fail with remaining_blockers "
            f"naming `{CONTRADICTION_CLASS_SCOPE_STARVATION}` so parent can widen ALLOW WRITE next cycle.",
            "6) Prefer aligning the contract down to the supported runtime over inventing runner features "
            "outside the write allowlist.",
        ]
    )


def parent_repair_spawn_protocol() -> str:
    return "\n".join(
        [
            "CONTRADICTION SELF-HEAL for parent spawn (HARD):",
            "1) Preserve every concrete BLOCKER id and original row from the accepted verifier fence. "
            "Rows marked MACHINE HANDOFF DIAGNOSTIC are prompt-boundary diagnostics: "
            "do not copy them into gate-repair BLOCKERS.",
            "2) Seed ALLOW WRITE from blocker paths, then WIDEN only to necessary concrete duplicates "
            "that still encodes the same rejected contract string "
            "(decompose shard + implement artifact + other named copies).",
            "2a) Every BLOCKERS and ALLOW WRITE path must be one concrete file. "
            "Directories, role-less memory-bank/plan paths, globs, and invented files are forbidden. "
            "Use MACHINE-CANONICAL PATHS supplied by the kernel for the current role/epic.",
            "2b) For a blocker in a plan, shard, implement artifact, or an ownership/scope boundary, "
            "include the current shard and the smallest relevant plan jump in ALLOW READ. "
            "They explain the intended contract but never expand ALLOW WRITE.",
            "2c) If direct code/test evidence proves the original blocker path cannot express the required "
            "fix, the parent may add a companion BLOCKERS row with the SAME existing blocker id and a "
            "concrete file/fix already listed in the current shard `files:`. Keep the original row, state "
            "decision/why/verify, and add that exact file to ALLOW WRITE. This refines repair ownership; "
            "it does not change acceptance criteria, invent blocker ids, or expand beyond shard scope.",
            "3) VERIFY must be recomputed from the current decompose shard after the latest "
            "repair_recorded. FORBIDDEN: paste the rejected/failed argv into VERIFY when the "
            f"blocker class is `{CONTRADICTION_CLASS_CONTRACT_RUNTIME}` / arg-rejected.",
            "4) Across repair cycles: keep the same blocker ids, but refresh ALLOW WRITE/VERIFY "
            "from current disk SoT. Do not freeze a contradictory VERIFY across respawns.",
            "5) Allow the child to try alternate documented strategies from the self-heal menu; "
            "do not force a single brittle fix path when the class is abstractly contradictory.",
            "6) If the child returns scope_starvation / verify_frozen_against_fix, widen write "
            "surfaces or recompute VERIFY once, then respawn. If still unchanged → NEED_HUMAN.",
        ]
    )


def _blocker_write_paths(blockers: list[str]) -> list[str]:
    paths: list[str] = []
    for row in blockers:
        parts = [part.strip() for part in str(row).split("|", 2)]
        if len(parts) < 2 or not parts[1]:
            continue
        path = parts[1].split(":", 1)[0].strip()
        if path and path not in paths:
            paths.append(path)
    return paths[:10]


def gate_spawn_ritual_block(*, agent_id: str) -> str:
    """One-life GATE CLOSE CONTRACT: verify → PASS | FAIL→fix→verify | DENY→pack→verify."""

    expected = str(agent_id or "").strip()
    if not expected:
        raise ValueError("GATE CLOSE CONTRACT requires the exact agent_type")
    failure_action = (
        "4. Accepted QA product FAIL/BLOCKED → update the QA artifact and merge all blockers "
        "into the bugfix queue; finish QA once to route BUGFIX. For protocol/fence blockers, "
        "fix the handoff or use gate-repair, then spawn verify-qa again."
        if expected == "verify-qa"
        else "4. Accepted FAIL/BLOCKED with blockers → classify each row then act in the same "
        "step life: A_scope_expand = project-local code dependency path ∉ files: but "
        "dependency_of current files: → add to decompose+implement `files:` (≤5/cycle) then "
        "fix; B_runtime = missing/broken project deps or local runtime → Environment "
        "bootstrap / runtime-bootstrap (NOT scope_expand); D_in_scope_fix = already in "
        "files:; C_need_human = out-of-project / non-dependency. Use gate-repair only for "
        "broken yaml/json/protocol fences → then spawn "
        f"{expected} again. Repeat until accepted PASS. FORBIDDEN diary-stop / Stop-at-scope "
        "while A/B blockers remain."
    )
    return "\n".join(
        [
            f"GATE CLOSE CONTRACT (HARD, one life) for agent_type={expected}:",
            "1. When the step is ready (or after fixing accepted blockers): spawn_agent "
            f"{expected} with fork_context=false.",
            "2. Prompt body must include live GATE_IDENTITY, CHECKLIST_REF from "
            "`python3 $DEV_HUB/bin/loop.py checklist-ref --project \"$PROJECT_ROOT\" --json`, "
            "and ALLOW READ (repo-relative paths including the checklist source).",
            "3. Accepted PASS (blockers empty) → kernel accepts the transition. Follow its route; stop coding.",
            failure_action,
            "5. Spawn DENY → rebuild pack and respawn the same required agent. Same step life.",
            "6. FORBIDDEN: inventing PASS/FAIL without an accepted child loop-result/v1 fence.",
            "7. Product edits are allowed ONLY to clear concrete accepted blockers "
            "(including A_scope_expand paths after they are added to `files:`) "
            "or to repair a broken gate pack/artifact so verify can run.",
        ]
    )


def denied_spawn_pre_kernel_correction(
    *,
    denial_message: str,
    expected_agent: str,
    blockers: list[str] | None = None,
) -> str:
    """In-session correction: enter GATE CLOSE CONTRACT, do not continue open coding."""

    expected = str(expected_agent or "").strip()
    if not expected:
        raise ValueError("PRE_KERNEL_CORRECTION requires the exact agent_type")
    rows = [str(row).strip() for row in (blockers or []) if str(row).strip()]
    denial = str(denial_message or "")
    non_gate = "non_gate_collab_spawn" in denial
    lines = [
        f"  ! PRE_KERNEL_CORRECTION managed child spawn denied: {denial}; "
        "child was NOT accepted by the loop.",
        (
            "NEXT ACTION: fix the accepted blockers in parent or scoped IMPLEMENT workers, rebuild the pack, then "
            f"spawn ONLY agent_type={expected} under GATE CLOSE CONTRACT (same step life)."
            if rows and expected.startswith("verify-")
            else f"NEXT ACTION (only): immediately spawn ONLY agent_type={expected} under "
            "GATE CLOSE CONTRACT below (same step life)."
        ),
        "FORBIDDEN now: open-ended product/porting work, sleep/wait, "
        "or claiming the step done. Product fixes come AFTER an accepted FAIL "
        "with concrete blockers (or to fix a broken pack so verify can run).",
        "",
        f"REQUIRED SPAWN agent_type={expected}",
    ]
    if rows and expected.startswith("verify-"):
        lines.extend(["ACCEPTED BLOCKERS:", *[f"- {row}" for row in rows]])
    if expected == "gate-repair":
        lines.append("BLOCKERS:")
        if rows:
            lines.extend(f"- {row}" for row in rows)
        else:
            lines.append(
                "- <copy every '<id> | <path> | <concrete_fix>' row from the "
                "accepted FAIL/BLOCKED fence>"
            )
        write_paths = _blocker_write_paths(rows)
        lines.append("ALLOW WRITE:")
        if write_paths:
            lines.extend(f"- {path}" for path in write_paths)
        else:
            lines.append("- <concrete files from BLOCKERS paths only>")
        lines.append("VERIFY:")
        lines.append(
            "- <one targeted command recomputed from current shard/index SoT; "
            "never paste the rejected verifier argv>"
        )
        lines.append(parent_repair_spawn_protocol())
    else:
        if non_gate:
            lines.append(
                "That spawn did not satisfy the required gate contract. "
                f"Rebuild the pack and spawn {expected}."
            )
        lines.append("")
        lines.append(gate_spawn_ritual_block(agent_id=expected))
    return "\n".join(lines)


def repair_recorded_followup_protocol() -> str:
    return (
        "Follow the kernel route for the accepted repair_recorded event. If status is done, "
        "or status is partial with remaining_blockers empty, RECOMPUTE VERIFY from the current "
        "decompose shard (do not reuse a stale rejected argv), then re-run the same verifier "
        "with the same GATE_IDENTITY. If status is partial or fail with concrete remaining_blockers, "
        "continue repair: respawn gate-repair with the same blocker ids but refreshed ALLOW WRITE/VERIFY "
        "from disk SoT, or apply those ALLOW WRITE fixes yourself. Do not run the verifier while "
        "product blockers remain. If remaining_blockers contains prompt_incomplete, use the kernel's "
        "fresh-verifier route instead of repeating the malformed repair handoff. "
        "When remaining_blockers name a contradiction class "
        f"({CONTRADICTION_CLASS_CONTRACT_RUNTIME}/{CONTRADICTION_CLASS_VERIFY_FROZEN}/"
        f"{CONTRADICTION_CLASS_SCOPE_STARVATION}/{CONTRADICTION_CLASS_EVIDENCE_SPLIT}), "
        "choose or switch strategy (align contract, widen write, rederive verify, alternate probe) "
        "instead of repeating the identical spawn when the blocker fingerprint is unchanged. "
        "A different safe strategy is allowed when evidence warrants it; record decision/why/verify. "
        "Do not finish before a fresh PASS. "
        "Never treat prompt_incomplete:parent_evidence_id as a completed repair cycle."
    )
