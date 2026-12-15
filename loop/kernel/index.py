from __future__ import annotations

import hashlib
import os
import re
import shlex
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml

from .evidence import (
    evidence_scope_root,
    evidence_file_ref,
    is_runtime_claim,
    materialize_runtime_evidence,
    requires_runtime_verification,
    RUNTIME_EVIDENCE_MAX_SKEW_SECONDS,
    runtime_evidence_timestamp,
    validate_runtime_artifact_path,
    validate_runtime_evidence,
)
from .store import FileMutation


SUPPORTED_ROLES = ("app",)
ROLE_RULES_DIR = {"app": "app_developer"}


@dataclass(frozen=True)
class Step:
    step_id: str
    status: str
    title: str
    shard: str | None


@dataclass(frozen=True)
class Queue:
    path: Path
    role: str
    epic_id: str
    steps: tuple[Step, ...]
    kind: str = "feature"

    @property
    def pending(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.status not in {"completed", "done"})


EpicKind = Literal["feature", "refactor", "security"]
SUPPORTED_KINDS: tuple[EpicKind, ...] = ("feature", "refactor", "security")


def normalize_role(role: str) -> str:
    value = str(role or "").strip().lower()
    if value not in SUPPORTED_ROLES:
        raise ValueError(f"unsupported role: {role!r}")
    return value


def role_rules_dir(role: str) -> str:
    return ROLE_RULES_DIR[normalize_role(role or "app")]


def normalize_kind(kind: str | None) -> EpicKind:
    value = str(kind or "feature").strip().lower()
    if value not in SUPPORTED_KINDS:
        raise ValueError(f"unsupported kind: {kind!r}")
    return value  # type: ignore[return-value]


def plan_root(kind_or_project: Path | str = "feature", role: str | None = None, kind: str | None = None) -> Path:
    if isinstance(kind_or_project, Path):
        project = kind_or_project
        if role is None:
            raise ValueError("role required when project path is provided")
        k = normalize_kind(kind or "feature")
        sub = Path("plan") if k == "feature" else Path(k) / "plan"
        return project / "memory-bank" / normalize_role(role) / sub
    k = normalize_kind(kind_or_project)
    return Path("plan") if k == "feature" else Path(k) / "plan"


def index_path(project: Path, role: str, epic_id: str, kind: str = "feature") -> Path:
    if not epic_id or Path(epic_id).name != epic_id:
        raise ValueError(f"invalid epic id: {epic_id!r}")
    return plan_root(project, role, kind) / epic_id / "yaml" / "decompose-index.yaml"


def plan_path(project: Path, role: str, epic_id: str, kind: str = "feature") -> Path:
    if not epic_id or Path(epic_id).name != epic_id:
        raise ValueError(f"invalid epic id: {epic_id!r}")
    return plan_root(project, role, kind) / epic_id / "md" / "plan.md"


def discover_epic_kinds(project: Path, epic_id: str, role: str | None = None) -> list[EpicKind]:
    if not epic_id or Path(epic_id).name != epic_id:
        raise ValueError(f"invalid epic id: {epic_id!r}")
    roles = [normalize_role(role)] if role and str(role).strip().lower() != "auto" else list(SUPPORTED_ROLES)
    found: list[EpicKind] = []
    for kind in SUPPORTED_KINDS:
        for r in roles:
            if plan_path(project, r, epic_id, kind=kind).is_file() or index_path(project, r, epic_id, kind=kind).is_file():
                if kind not in found:
                    found.append(kind)
                break
    return found


def discover_epic_roles(project: Path, epic_id: str, kind: str | None = None) -> list[str]:
    if not epic_id or Path(epic_id).name != epic_id:
        raise ValueError(f"invalid epic id: {epic_id!r}")
    kinds = [normalize_kind(kind)] if kind else list(SUPPORTED_KINDS)
    found: list[str] = []
    for role in SUPPORTED_ROLES:
        for k in kinds:
            if plan_path(project, role, epic_id, kind=k).is_file() or index_path(project, role, epic_id, kind=k).is_file():
                if role not in found:
                    found.append(role)
                break
    return found


def _all_searched_plan_roots(epic_id: str, roles: tuple[str, ...] | list[str] = SUPPORTED_ROLES) -> list[str]:
    roots: list[str] = []
    for r in roles:
        for k in SUPPORTED_KINDS:
            sub = "plan" if k == "feature" else f"{k}/plan"
            roots.append(f"memory-bank/{r}/{sub}/{epic_id}/md/plan.md")
    return roots


def resolve_epic_kind(project: Path, epic_id: str, kind: str | None = None, role: str | None = None) -> EpicKind:
    if kind is not None and str(kind).strip().lower() not in {"", "auto"}:
        normalized = normalize_kind(kind)
        kinds = discover_epic_kinds(project, epic_id, role=role)
        if kinds and normalized not in kinds:
            raise FileNotFoundError(
                f"canonical plan missing for kind {normalized!r}: {epic_id} "
                f"(epic exists under kind(s) {kinds}; pass --kind {kinds[0]})"
            )
        if not kinds:
            target_roles = [normalize_role(role)] if role and role != "auto" else SUPPORTED_ROLES
            searched = _all_searched_plan_roots(epic_id, target_roles)
            raise FileNotFoundError(f"canonical plan missing: searched roots {', '.join(searched)}")
        return normalized
    kinds = discover_epic_kinds(project, epic_id, role=role)
    if not kinds:
        target_roles = [normalize_role(role)] if role and role != "auto" else SUPPORTED_ROLES
        searched = _all_searched_plan_roots(epic_id, target_roles)
        raise FileNotFoundError(f"canonical plan missing: searched roots {', '.join(searched)}")
    if len(kinds) > 1:
        raise ValueError(f"ambiguous epic {epic_id!r} found in kinds {kinds}; pass --kind explicitly")
    return kinds[0]


def resolve_epic_role(project: Path, epic_id: str, role: str | None = "auto", kind: str | None = None) -> str:
    requested_role = str(role or "auto").strip().lower()
    if kind is not None and str(kind).strip().lower() not in {"", "auto"}:
        target_kind = normalize_kind(kind)
        if requested_role in {"", "auto"}:
            found = discover_epic_roles(project, epic_id, kind=target_kind)
            if not found:
                other_kinds = discover_epic_kinds(project, epic_id)
                if other_kinds:
                    raise FileNotFoundError(
                        f"canonical plan missing for kind {target_kind!r}: {epic_id} "
                        f"(epic exists under kind(s) {other_kinds}; pass --kind {other_kinds[0]})"
                    )
                searched = _all_searched_plan_roots(epic_id)
                raise FileNotFoundError(f"canonical plan missing: searched roots {', '.join(searched)}")
            if len(found) > 1:
                raise ValueError(
                    f"ambiguous epic {epic_id!r} found in roles {found}; pass --role explicitly"
                )
            return found[0]
        normalized = normalize_role(requested_role)
        plan = plan_path(project, normalized, epic_id, kind=target_kind)
        index = index_path(project, normalized, epic_id, kind=target_kind)
        if plan.is_file() or index.is_file():
            return normalized
        elsewhere = discover_epic_roles(project, epic_id, kind=target_kind)
        if elsewhere:
            raise FileNotFoundError(
                f"canonical plan missing: {plan} "
                f"(epic exists under role(s) {elsewhere}; pass --role {elsewhere[0]})"
            )
        other_kinds = discover_epic_kinds(project, epic_id, role=normalized)
        if other_kinds:
            raise FileNotFoundError(
                f"canonical plan missing for kind {target_kind!r}: {plan} "
                f"(epic exists under kind(s) {other_kinds}; pass --kind {other_kinds[0]})"
            )
        searched = _all_searched_plan_roots(epic_id, [normalized])
        raise FileNotFoundError(f"canonical plan missing: searched roots {', '.join(searched)}")

    target_role = requested_role if requested_role not in {"", "auto"} else None
    if target_role is not None:
        normalized = normalize_role(target_role)
        if not discover_epic_kinds(project, epic_id, role=normalized):
            elsewhere = discover_epic_roles(project, epic_id)
            if elsewhere:
                plan = plan_path(project, normalized, epic_id, kind="feature")
                raise FileNotFoundError(
                    f"canonical plan missing: {plan} "
                    f"(epic exists under role(s) {elsewhere}; pass --role {elsewhere[0]})"
                )
    resolved_kind = resolve_epic_kind(project, epic_id, role=target_role)
    return resolve_epic_role(project, epic_id, role=requested_role, kind=resolved_kind)


def load_queue(project: Path, role: str, epic_id: str, kind: str | None = None) -> Queue:
    resolved_kind = kind
    if resolved_kind is not None:
        path = index_path(project, role, epic_id, kind=resolved_kind)
    else:
        default_path = index_path(project, role, epic_id, kind="feature")
        if default_path.is_file():
            path = default_path
            resolved_kind = "feature"
        else:
            kinds = discover_epic_kinds(project, epic_id, role=role)
            if len(kinds) == 1:
                resolved_kind = kinds[0]
                path = index_path(project, role, epic_id, kind=resolved_kind)
            else:
                resolved_kind = "feature"
                path = default_path
    if not path.is_file():
        raise FileNotFoundError(f"canonical decompose index missing: {path}")
    payload = _load_yaml_mapping(path)
    if not isinstance(payload.get("steps"), list):
        raise ValueError(f"invalid decompose index: {path}")
    steps: list[Step] = []
    for raw in payload["steps"]:
        if not isinstance(raw, dict):
            raise ValueError(f"invalid step entry in {path}")
        step_id = str(raw.get("id") or raw.get("step_id") or "").strip()
        if not step_id:
            raise ValueError(f"step without id in {path}")
        steps.append(
            Step(
                step_id=step_id,
                status=str(raw.get("status") or "pending").lower(),
                title=str(raw.get("title") or step_id),
                shard=str(raw.get("file") or raw.get("shard") or "") or None,
            )
        )
    return Queue(path=path, role=normalize_role(role), epic_id=epic_id, steps=tuple(steps), kind=normalize_kind(resolved_kind))


# YAML 1.1 double-quoted single-char escapes (plus \x / \u / \U handled separately).
_YAML_DQ_ONE_CHAR_ESCAPES = frozenset('0abtnvfre N_LP"\\/')


def repair_yaml_double_quoted_escapes(text: str) -> tuple[str, int]:
    """Fix invalid ``\\.``-style escapes inside double-quoted scalars.

    Authors mean a literal backslash for ``rg``; YAML double-quotes reject most
    ``\\X`` sequences. Doubling the backslash preserves the intended string value.
    """
    out: list[str] = []
    repairs = 0
    i = 0
    n = len(text)
    in_dq = False
    while i < n:
        ch = text[i]
        if not in_dq:
            out.append(ch)
            if ch == '"':
                in_dq = True
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt in _YAML_DQ_ONE_CHAR_ESCAPES:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            if nxt == "x" and i + 3 < n and all(c in "0123456789abcdefABCDEF" for c in text[i + 2 : i + 4]):
                out.append(text[i : i + 4])
                i += 4
                continue
            if nxt == "u" and i + 5 < n and all(c in "0123456789abcdefABCDEF" for c in text[i + 2 : i + 6]):
                out.append(text[i : i + 6])
                i += 6
                continue
            if nxt == "U" and i + 9 < n and all(c in "0123456789abcdefABCDEF" for c in text[i + 2 : i + 10]):
                out.append(text[i : i + 10])
                i += 10
                continue
            out.append("\\\\")
            out.append(nxt)
            repairs += 1
            i += 2
            continue
        if ch == '"':
            in_dq = False
        out.append(ch)
        i += 1
    return "".join(out), repairs


_DECOMPOSE_LIST_FIELDS = (
    "as_built",
    "delta",
    "deletes",
    "out_of_scope",
    "checkpoints",
    "verify",
    "tdd",
)


def _coerce_decompose_list_value(value: Any) -> tuple[list[Any], bool]:
    """Normalize bool/scalar mistaken for a list field. Returns (list, changed)."""
    if isinstance(value, list):
        return value, False
    if value is None or value is False or value is True:
        return [], True
    if isinstance(value, str):
        text = value.strip()
        return ([text] if text else []), True
    return [value], True


def normalize_decompose_list_fields(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Rewrite shard when list fields were authored as bool/scalar (e.g. ``tdd: true``)."""
    changed_fields: list[str] = []
    for field in _DECOMPOSE_LIST_FIELDS:
        if field not in payload:
            continue
        coerced, changed = _coerce_decompose_list_value(payload.get(field))
        if changed:
            payload[field] = coerced
            changed_fields.append(field)
    if not changed_fields:
        return payload
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines(keepends=True)
    out: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        indent = line[: len(line) - len(stripped)]
        replaced = False
        for field in changed_fields:
            # Only top-level keys (no leading spaces beyond indent of root mapping).
            if re.match(rf"^{re.escape(field)}\s*:", stripped):
                newline = "\n" if line.endswith("\n") else ""
                out.append(f"{indent}{field}: []{newline}")
                replaced = True
                break
        if not replaced:
            out.append(line)
    path.write_text("".join(out), encoding="utf-8")
    return payload


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    try:
        payload = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        repaired, count = repair_yaml_double_quoted_escapes(raw)
        if count <= 0 or repaired == raw:
            try:
                yaml.safe_load(raw)
            except yaml.YAMLError as exc:
                raise ValueError(
                    f"invalid YAML (unrecoverable): {path}: {exc}"
                ) from exc
        try:
            payload = yaml.safe_load(repaired) or {}
        except yaml.YAMLError as exc:
            raise ValueError(
                f"invalid YAML after escape repair: {path}: {exc}"
            ) from exc
        path.write_text(repaired, encoding="utf-8")
    if not isinstance(payload, dict):
        raise ValueError(f"YAML root must be a mapping: {path}")
    return payload


def purge_orphan_decompose_shards(steps_root: Path, referenced: set[Path]) -> list[str]:
    """Delete steps/*.yaml not listed in the decompose index. Returns removed names."""
    if not steps_root.is_dir():
        return []
    removed: list[str] = []
    for path in sorted(steps_root.glob("*.yaml")):
        if path.resolve() not in referenced:
            path.unlink()
            removed.append(path.name)
    return removed


def decompose_yaml_problems(project: Path, role: str, epic_id: str) -> list[str]:
    """Return remaining problems after auto-repair (empty if clean/missing)."""
    problems: list[str] = []
    index = project / "memory-bank" / normalize_role(role) / "plan" / epic_id / "yaml" / "decompose-index.yaml"
    steps_root = index.parent / "steps"
    if not index.is_file():
        if steps_root.is_dir():
            orphans = sorted(p.name for p in steps_root.glob("*.yaml"))
            if orphans:
                problems.append(f"orphan steps without index: {', '.join(orphans)}")
        return problems
    try:
        validate_decompose_tree(project, role, epic_id)
    except (ValueError, FileNotFoundError, OSError) as exc:
        problems.append(str(exc))
    return problems


_INDEX_STEP_STATUSES = frozenset({"pending", "completed", "done", "in_progress"})
_FRESH_DECOMPOSE_STATUSES = frozenset({"pending"})
_COMPLETED_INDEX_STATUSES = frozenset({"completed", "done"})
_QA_SCHEMAS = frozenset({"epic-qa/v1", "app-qa/v1"})
_CANONICAL_AC_ID = re.compile(r"^AC-\d{3}$")
_PLAN_AC_ID = re.compile(r"\bAC-\d{3}\b")


def _string_list(value: Any, *, field: str, path: Path, required: bool = True) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"APP decompose field {field!r} must be a list: {path}")
    result = [str(item).strip() for item in value if str(item).strip()]
    if required and not result:
        raise ValueError(f"APP decompose field {field!r} must not be empty: {path}")
    return result


def _covered_path(produced: str, files: list[str]) -> bool:
    normalized = produced.rstrip("/")
    return any(
        candidate == normalized or candidate.startswith(normalized + "/")
        for candidate in files
    )


def _browser_command_flags(command: str, *, queue: Queue, shard: Path) -> tuple[str, str] | None:
    """Validate the ownership fence of a browser gate command.

    The product runner owns the journey registry.  The hub owns the cheaper
    invariant that a shard must explicitly bind its browser command to the
    queue epic and to one journey, otherwise an old shared runner can execute
    a different epic's checks.
    """

    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"browser_scope_mismatch: cannot parse verify command in {shard}: {exc}") from exc
    runner_index = next(
        (
            index
            for index, token in enumerate(tokens)
            if Path(token).name == "run_browser_qa.py"
        ),
        None,
    )
    if runner_index is None:
        return None
    runner_tokens = tokens[runner_index + 1 :]
    if "--smoke-only" in runner_tokens:
        return None

    def flag_value(flag: str) -> str | None:
        values: list[str] = []
        for index, token in enumerate(runner_tokens):
            if token == flag and index + 1 < len(runner_tokens):
                values.append(runner_tokens[index + 1])
            elif token.startswith(flag + "="):
                values.append(token.split("=", 1)[1])
        if len(values) != 1 or not values[0].strip():
            return None
        return values[0].strip()

    epic = flag_value("--epic")
    journey = flag_value("--journey")
    if epic is None:
        raise ValueError(
            f"browser_scope_mismatch: {shard} runs scripts/run_browser_qa.py without "
            f"--epic {queue.epic_id!r}"
        )
    if epic != queue.epic_id:
        raise ValueError(
            f"browser_scope_mismatch: verify command targets {epic}, current epic is {queue.epic_id}"
        )
    if journey is None:
        raise ValueError(
            f"browser_scope_mismatch: browser verify for {queue.epic_id} must select exactly one --journey"
        )
    return epic, journey


def _validate_browser_verify_scope(
    verify: list[str],
    *,
    queue: Queue,
    shard: Path,
    files: list[str],
    browser_scope: Any = None,
) -> None:
    browser_commands = 0
    for command in verify:
        selected = _browser_command_flags(command, queue=queue, shard=shard)
        if selected is None:
            continue
        browser_commands += 1
        if not any(Path(path).name == "run_browser_qa.py" for path in files):
            raise ValueError(
                f"browser_scope_mismatch: {shard} owns a browser gate but files: does not include "
                "scripts/run_browser_qa.py"
            )
    if browser_commands > 1:
        raise ValueError(
            f"browser_scope_mismatch: {shard} declares multiple browser gate commands; "
            "keep one task-scoped runner command"
        )
    if browser_commands:
        if not isinstance(browser_scope, dict):
            raise ValueError(
                f"browser_scope_mismatch: {shard} has a browser gate but no browser_scope contract"
            )
        declared_epic = str(browser_scope.get("epic_id") or "").strip()
        declared_journey = str(browser_scope.get("journey") or "").strip()
        selected_epic, selected_journey = next(
            _browser_command_flags(command, queue=queue, shard=shard)
            for command in verify
            if _browser_command_flags(command, queue=queue, shard=shard) is not None
        )
        if declared_epic != queue.epic_id or declared_epic != selected_epic:
            raise ValueError(
                f"browser_scope_mismatch: browser_scope epic is {declared_epic!r}, "
                f"current epic is {queue.epic_id}"
            )
        if not declared_journey or declared_journey != selected_journey:
            raise ValueError(
                f"browser_scope_mismatch: browser_scope journey {declared_journey!r} "
                f"does not match verify journey {selected_journey!r}"
            )


def _validate_app_decompose_contract(
    project: Path,
    queue: Queue,
    index_payload: dict[str, Any],
    step_id: str,
    shard: Path,
    shard_payload: dict[str, Any],
) -> None:
    """Fail closed on the APP preflight contract before any implementation starts."""

    plan = plan_path(project, queue.role, queue.epic_id, kind=queue.kind)
    if not plan.is_file():
        raise FileNotFoundError(f"APP plan missing for decompose preflight: {plan}")
    plan_text = plan.read_text(encoding="utf-8")
    plan_ac_ids = set(_PLAN_AC_ID.findall(re.sub(r"<!--\s*risk-ac:.*?-->", "", plan_text)))
    if not plan_ac_ids:
        raise ValueError(f"APP plan has no canonical AC-### IDs: {plan}")

    contract = shard_payload.get("plan_contract")
    if not isinstance(contract, dict):
        raise ValueError(f"APP plan_contract must be a mapping: {shard}")
    ac_ids = _string_list(contract.get("ac_ids"), field="plan_contract.ac_ids", path=shard)
    invalid_ids = [ac_id for ac_id in ac_ids if not _CANONICAL_AC_ID.fullmatch(ac_id)]
    if invalid_ids:
        raise ValueError(f"APP canonical AC IDs invalid {invalid_ids}: {shard}")
    if len(set(ac_ids)) != len(ac_ids):
        raise ValueError(f"APP plan_contract.ac_ids contains duplicates: {shard}")
    unknown_ids = sorted(set(ac_ids) - plan_ac_ids)
    if unknown_ids:
        raise ValueError(f"APP AC IDs not present in plan {unknown_ids}: {shard}")

    quotes = _string_list(contract.get("ac_quotes"), field="plan_contract.ac_quotes", path=shard)
    quote_ids = [match.group(0) for quote in quotes if (match := _PLAN_AC_ID.search(quote))]
    if set(quote_ids) != set(ac_ids) or len(quote_ids) != len(ac_ids):
        raise ValueError(
            f"APP ac_quotes must contain exactly one quote for each ac_id "
            f"(ids={ac_ids}, quote_ids={quote_ids}): {shard}"
        )

    coverage = index_payload.get("requirements_coverage")
    if not isinstance(coverage, list):
        raise ValueError(f"APP index requirements_coverage must be a list: {queue.path}")
    coverage_by_id = {
        str(row.get("id") or "").strip(): str(row.get("step") or "").strip()
        for row in coverage
        if isinstance(row, dict)
    }
    for ac_id in ac_ids:
        if coverage_by_id.get(ac_id) != step_id:
            raise ValueError(
                f"APP AC coverage mismatch for {ac_id}: expected step {step_id}, "
                f"got {coverage_by_id.get(ac_id)!r}: {queue.path}"
            )

    context = shard_payload.get("context")
    if not isinstance(context, dict):
        raise ValueError(f"APP context must be a mapping: {shard}")
    files = _string_list(shard_payload.get("files"), field="files", path=shard)
    produces = context.get("produces")
    if not isinstance(produces, list) or not produces:
        raise ValueError(f"APP context.produces must be a non-empty list: {shard}")
    produced_paths: list[str] = []
    for item in produces:
        produced_path = item.get("path") if isinstance(item, dict) else item
        value = str(produced_path or "").strip()
        if not value:
            raise ValueError(f"APP context.produces contains an empty path: {shard}")
        produced_paths.append(value)
    uncovered = [path for path in produced_paths if not _covered_path(path, files)]
    if uncovered:
        raise ValueError(f"APP files do not cover context.produces {uncovered}: {shard}")

    verify = _string_list(shard_payload.get("verify"), field="verify", path=shard)
    risk_markers = re.findall(r"<!--\s*risk-ac:(.*?)-->", plan_text, re.DOTALL)
    if any(not _CANONICAL_AC_ID.fullmatch(marker.strip()) for marker in risk_markers):
        raise ValueError(f"invalid risk-ac marker in {plan}: expected one AC-### per marker")
    risk_ids = {marker.strip() for marker in risk_markers}
    if risk_ids - plan_ac_ids:
        raise ValueError(f"risk-ac references unknown AC: {sorted(risk_ids - plan_ac_ids)}")
    expected_risks = risk_ids.intersection(ac_ids)
    if expected_risks:
        checks = shard_payload.get("risk_checks")
        if not isinstance(checks, list):
            raise ValueError(f"risk_checks required for {sorted(expected_risks)}: {shard}")
        seen: set[str] = set()
        for check in checks:
            if not isinstance(check, dict) or check.get("ac_id") not in expected_risks:
                raise ValueError(f"risk_checks contains an unknown AC: {shard}")
            ac_id = check["ac_id"]
            if ac_id in seen:
                raise ValueError(f"risk_checks duplicate {ac_id}: {shard}")
            seen.add(ac_id)
            for field in ("counterexample", "observation"):
                if not isinstance(check.get(field), str) or not check[field].strip():
                    raise ValueError(f"risk_checks {ac_id} requires {field}: {shard}")
            _string_list(check.get("boundaries"), field="risk_checks.boundaries", path=shard)
            if check.get("verify") not in verify:
                raise ValueError(f"risk_checks {ac_id} verify must be a shard verify command: {shard}")
        if seen != expected_risks:
            raise ValueError(f"risk_checks missing {sorted(expected_risks - seen)}: {shard}")
    if any(command.lower() in {"true", "false", "ok", "todo", "tbd"} for command in verify):
        raise ValueError(f"APP verify contains a placeholder command: {shard}")
    _validate_browser_verify_scope(
        verify,
        queue=queue,
        shard=shard,
        files=files,
        browser_scope=shard_payload.get("browser_scope"),
    )
    checkpoints = shard_payload.get("checkpoints")
    if not isinstance(checkpoints, list) or not checkpoints:
        raise ValueError(f"APP checkpoints must be a non-empty list: {shard}")
    for checkpoint in checkpoints:
        if not isinstance(checkpoint, dict):
            raise ValueError(f"APP checkpoint must be a mapping: {shard}")
        command = str(checkpoint.get("verify") or "").strip()
        if not command or command not in verify:
            raise ValueError(
                f"APP checkpoint verify must be an exact command from shard verify: {shard}"
            )

    skills = shard_payload.get("skills")
    if not isinstance(skills, dict) or not _string_list(skills.get("impl"), field="skills.impl", path=shard):
        raise ValueError(f"APP skills.impl must be non-empty: {shard}")


def validate_app_preflight(project: Path, role: str, epic_id: str) -> Queue:
    """Validate the APP tree at the explicit DECOMPOSE → IMPLEMENT boundary."""

    return validate_decompose_tree(
        project,
        role,
        epic_id,
        require_fresh_pending=True,
    )


def validate_decompose_tree(
    project: Path,
    role: str,
    epic_id: str,
    *,
    require_fresh_pending: bool = False,
) -> Queue:
    queue = load_queue(project, role, epic_id)
    payload = _load_yaml_mapping(queue.path)
    if payload.get("schema") != "epic-decompose-index/v1":
        raise ValueError(f"invalid decompose index schema: {queue.path}")
    if str(payload.get("plan_id") or "") != epic_id:
        raise ValueError(f"decompose index plan_id mismatch: expected {epic_id}, got {payload.get('plan_id')!r}")
    if not queue.steps:
        raise ValueError(f"decompose index has no steps: {queue.path}")

    expected_role = normalize_role(role)
    if expected_role == "app":
        if len(queue.steps) > 1:
            effort_probe = payload.get("effort_probe")
            if not isinstance(effort_probe, dict):
                raise ValueError(
                    f"APP multi-step index requires effort_probe.independent_outcomes and split_seams: {queue.path}"
                )
            independent_outcomes = effort_probe.get("independent_outcomes")
            split_seams = effort_probe.get("split_seams")
            if not independent_outcomes or not split_seams:
                raise ValueError(
                    f"APP multi-step index requires independent outcomes and split seams: {queue.path}"
                )
            rationale = str(payload.get("split_rationale") or "").strip()
            if not rationale:
                raise ValueError(f"APP multi-step index requires split_rationale: {queue.path}")
    steps_root = (queue.path.parent / "steps").resolve()
    seen: set[str] = set()
    referenced_shards: set[Path] = set()
    required_step_fields = {
        "schema",
        "role",
        "step_id",
        "plan_id",
        "title",
        "next_phase",
        "goal",
        "plan_contract",
        "context",
        "as_built",
        "delta",
        "deletes",
        "out_of_scope",
        "skills",
        "checkpoints",
        "verify",
        "tdd",
    }
    for position, raw in enumerate(payload["steps"]):
        missing_index_fields = sorted({"id", "file", "title", "next_phase", "status"}.difference(raw))
        if missing_index_fields:
            raise ValueError(f"decompose index step missing fields {missing_index_fields}: {queue.path}")
        step_id = str(raw.get("id") or raw.get("step_id") or "").strip()
        if step_id in seen:
            raise ValueError(f"duplicate decompose step: {step_id}")
        seen.add(step_id)
        status = str(raw.get("status") or "pending").strip().lower()
        if status not in _INDEX_STEP_STATUSES:
            raise ValueError(
                f"decompose index step {step_id!r} has invalid status {status!r}; "
                f"allowed={sorted(_INDEX_STEP_STATUSES)}"
            )
        if require_fresh_pending and status not in _FRESH_DECOMPOSE_STATUSES:
            # An interrupted APP epic may already have completed earlier shards.
            # Those artifacts do not replace this gate; they only let the gate
            # validate the preserved prefix before reopening the pending suffix.
            if expected_role != "app" or status not in _COMPLETED_INDEX_STATUSES:
                raise ValueError(
                    f"decompose finish forbids step {step_id!r} status {status!r}; "
                    "must be pending (completed is machine-owned only after IMPLEMENT finish)"
                )
            completed_step = queue.steps[position]
            complete, reason = step_implement_complete(project, queue, completed_step)
            if not complete:
                raise ValueError(
                    f"APP completed prefix step {step_id!r} has no completed implement artifact: {reason}"
                )
        file_ref = str(raw.get("file") or "").strip()
        if not file_ref:
            raise ValueError(f"decompose step {step_id!r} has no file")
        shard = shard_path(project, queue, queue.steps[position])
        if shard is None or not shard.is_file():
            raise FileNotFoundError(f"decompose shard missing: {file_ref} ({queue.path})")
        if shard.resolve().parent != steps_root:
            raise ValueError(f"decompose shard outside canonical steps directory: {shard}")
        referenced_shards.add(shard.resolve())
        shard_payload = normalize_decompose_list_fields(shard, _load_yaml_mapping(shard))
        missing = sorted(required_step_fields.difference(shard_payload))
        if missing:
            raise ValueError(f"decompose shard missing fields {missing}: {shard}")
        if shard_payload.get("schema") != "epic-decompose/v1":
            raise ValueError(f"invalid decompose shard schema: {shard}")
        if normalize_role(str(shard_payload.get("role") or "")) != expected_role:
            raise ValueError(f"decompose shard role mismatch: {shard}")
        if str(shard_payload.get("step_id") or "") != step_id:
            raise ValueError(f"decompose shard step_id mismatch: {shard}")
        if str(shard_payload.get("plan_id") or "") != epic_id:
            raise ValueError(f"decompose shard plan_id mismatch: {shard}")
        for field in _DECOMPOSE_LIST_FIELDS:
            if not isinstance(shard_payload.get(field), list):
                raise ValueError(f"decompose shard field {field!r} must be a list: {shard}")
        for field in ("plan_contract", "context", "skills"):
            if not isinstance(shard_payload.get(field), dict):
                raise ValueError(f"decompose shard field {field!r} must be a mapping: {shard}")
        if expected_role == "app":
            _validate_app_decompose_contract(
                project,
                queue,
                payload,
                step_id,
                shard,
                shard_payload,
            )
    purge_orphan_decompose_shards(steps_root, referenced_shards)
    return queue


def step_implement_complete(project: Path, queue: Queue, step: Step) -> tuple[bool, str]:
    """Whether a step has a machine-valid completed implement artifact."""
    from .implement_schema import validate_implement_artifact

    path = implement_path(project, queue.role, queue.epic_id, step)
    if not path.is_file():
        return False, f"implement artifact missing: {path}"
    try:
        model = validate_implement_artifact(
            path,
            expected_step_id=step.step_id,
            expected_plan_id=queue.epic_id,
            rewrite=False,
            require_wire_evidence=bool(
                load_step_decompose(project, queue, step).get("wire_complete_required") is True
            ),
        )
    except ValueError as exc:
        return False, str(exc)
    if model.status != "completed":
        return False, f"implement status {model.status!r} not completed: {path}"
    return True, "implement complete"


def queue_implement_gaps(project: Path, queue: Queue) -> tuple[tuple[Step, str], ...]:
    """Steps that still need IMPLEMENT evidence before QA is legal."""
    gaps: list[tuple[Step, str]] = []
    for step in queue.steps:
        ok, reason = step_implement_complete(project, queue, step)
        if not ok:
            gaps.append((step, reason))
    return tuple(gaps)


def queue_ready_for_qa(project: Path, queue: Queue) -> tuple[bool, str]:
    """Fail-closed: every step must be index-completed AND have completed implement yaml."""
    if not queue.steps:
        return False, "decompose index has no steps"
    gaps = queue_implement_gaps(project, queue)
    if gaps:
        detail = "; ".join(f"{step.step_id}: {reason}" for step, reason in gaps[:8])
        more = "" if len(gaps) <= 8 else f" (+{len(gaps) - 8} more)"
        return False, f"implement incomplete before QA: {detail}{more}"
    incomplete_index = [
        step.step_id
        for step in queue.steps
        if step.status not in _COMPLETED_INDEX_STATUSES
    ]
    if incomplete_index:
        return (
            False,
            "index steps not completed before QA: " + ", ".join(incomplete_index),
        )
    return True, "implement queue complete"


def prepare_step_status(queue: Queue, step_id: str, status: str) -> FileMutation:
    payload = dict(_load_yaml_mapping(queue.path))
    changed = False
    for raw in payload.get("steps", []):
        if str(raw.get("id") or raw.get("step_id") or "") == step_id:
            raw["status"] = status
            changed = True
            break
    if not changed:
        raise ValueError(f"step {step_id!r} not found in {queue.path}")
    current = queue.path.read_text(encoding="utf-8")
    content = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    expected_hash = "sha256:" + hashlib.sha256(current.encode("utf-8")).hexdigest()
    return FileMutation(queue.path.resolve(), content, expected_hash)


def shard_path(project: Path, queue: Queue, step: Step) -> Path | None:
    if not step.shard:
        return None
    raw = Path(step.shard)
    if raw.is_absolute():
        return raw
    candidates = (
        queue.path.parent / raw,
        queue.path.parent / "steps" / raw.name,
        project / "memory-bank" / queue.role / "implement" / queue.epic_id / raw.name,
    )
    return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])


def load_step_decompose(project: Path, queue: Queue, step: Step) -> dict[str, Any]:
    """Load the decompose shard mapping for a queue step (empty dict if missing/invalid)."""
    path = shard_path(project, queue, step)
    if path is None or not path.is_file():
        return {}
    # Use the same repair-and-reparse path as phase artifacts.  A malformed
    # shard must not silently disappear from the contract just because this
    # caller used to have a raw safe_load fallback.
    payload = phase_payload(path)
    return payload if isinstance(payload, dict) else {}


def execute_path(project: Path, role: str, epic_id: str, step: Step | str, kind: str = "feature") -> Path:
    if not epic_id or Path(epic_id).name != epic_id:
        raise ValueError(f"invalid epic id: {epic_id!r}")
    k = normalize_kind(kind)
    sub = Path("implement") if k == "feature" else Path(k) / "implement"
    if isinstance(step, Step):
        filename = Path(step.shard).name if step.shard else f"{step.step_id}.yaml"
    else:
        filename = Path(step).name if step.endswith(".yaml") else f"{step}.yaml"
    return project / "memory-bank" / normalize_role(role) / sub / epic_id / filename


def implement_path(project: Path, role: str, epic_id: str, step: Step, kind: str = "feature") -> Path:
    return execute_path(project, role, epic_id, step, kind=kind)


def phase_artifacts(project: Path, role: str, epic_id: str, kind: str) -> list[Path]:
    root = project / "memory-bank" / normalize_role(role) / kind / epic_id
    if not root.is_dir():
        return []
    if kind == "qa":
        pattern = "qa-*.yaml"
    elif kind == "context-sync":
        pattern = "sync-*.md"
    else:
        pattern = "*.yaml"

    def _artifact_sort_key(path: Path) -> tuple[int, str]:
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        return (mtime_ns, path.name)

    return sorted(root.glob(pattern), key=_artifact_sort_key)


def _qa_referenced_evidence_paths(project: Path, keep: Path) -> set[Path]:
    payload = phase_payload(keep)
    if not isinstance(payload, dict):
        return set()
    refs: set[Path] = set()
    project_root = project.resolve()

    def _add(raw: object) -> None:
        value = str(raw or "").strip()
        if not value:
            return
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = project_root / candidate
        try:
            refs.add(candidate.resolve())
        except OSError:
            return

    _add(payload.get("evidence_file"))
    for lane in payload.get("lanes") or []:
        if isinstance(lane, dict):
            _add(lane.get("evidence_file"))
    live = payload.get("live_smoke")
    if isinstance(live, dict):
        _add(live.get("evidence_file"))
    return refs


def purge_stale_qa_artifacts(
    project: Path,
    role: str,
    epic_id: str,
    *,
    keep: Path,
) -> list[str]:
    """Delete older qa-*.yaml (and unreferenced evidence/) after accepted PASS.

    Keeps ``keep`` and any evidence files it references. Returns removed relative paths.
    """
    role_name = normalize_role(role)
    root = project / "memory-bank" / role_name / "qa" / epic_id
    if not root.is_dir():
        return []
    try:
        keep_resolved = keep.resolve()
    except OSError as exc:
        raise ValueError(f"cannot resolve kept QA artifact: {keep}") from exc
    if not keep_resolved.is_file():
        raise ValueError(f"kept QA artifact missing: {keep_resolved}")
    project_root = project.resolve()
    removed: list[str] = []
    for path in phase_artifacts(project, role_name, epic_id, "qa"):
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved == keep_resolved:
            continue
        try:
            relative = resolved.relative_to(project_root).as_posix()
        except ValueError:
            relative = resolved.as_posix()
        path.unlink()
        removed.append(relative)
    evidence_root = root / "evidence"
    if evidence_root.is_dir():
        keep_evidence = _qa_referenced_evidence_paths(project, keep_resolved)
        for path in sorted(evidence_root.rglob("*"), reverse=True):
            if not path.is_file():
                continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved in keep_evidence:
                continue
            try:
                relative = resolved.relative_to(project_root).as_posix()
            except ValueError:
                relative = resolved.as_posix()
            path.unlink()
            removed.append(relative)
        for path in sorted(evidence_root.rglob("*"), reverse=True):
            if path.is_dir():
                try:
                    path.rmdir()
                except OSError:
                    pass
    return removed


def phase_payload(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    try:
        payload = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        repaired, count = repair_yaml_double_quoted_escapes(raw)
        if count <= 0 or repaired == raw:
            return None
        try:
            payload = yaml.safe_load(repaired) or {}
        except yaml.YAMLError:
            return None
        try:
            path.write_text(repaired, encoding="utf-8")
        except OSError:
            return None
    return payload if isinstance(payload, dict) else None


def latest_phase_payload(paths: list[Path]) -> tuple[Path | None, dict[str, Any] | None]:
    for path in reversed(paths):
        payload = phase_payload(path)
        if payload is not None:
            return path, payload
    return None, None




def _terminal_item_evidence_state(
    project: Path,
    item: dict[str, Any],
    *,
    role: str | None = None,
    epic_id: str | None = None,
) -> tuple[bool, str]:
    """Validate evidence for a terminal queue item before it can be trusted."""

    status = str(item.get("status") or "").strip().lower()
    if status not in {"done", "closed"}:
        return True, "bugfix_item_not_terminal"
    if status == "done" and not str(item.get("done_at") or "").strip():
        return False, "bugfix_item_done_at_required"
    if not str(item.get("evidence") or "").strip():
        return False, "bugfix_item_evidence_required"
    if not is_runtime_claim(item):
        return True, "bugfix_item_evidence_valid"

    reference = evidence_file_ref(item)
    return validate_runtime_evidence(
        project,
        reference,
        expected_command=item.get("verify"),
        anchor=item.get("done_at"),
        expected_sha256=item.get("evidence_sha256"),
        immutable_root=(evidence_scope_root(project, role, epic_id) if role and epic_id else None),
        expected_epic_id=epic_id or "",
        expected_journey_id=item.get("journey_id") or "",
    )


def _queue_verification_state(
    project: Path,
    verification: dict[str, Any],
    *,
    role: str | None = None,
    epic_id: str | None = None,
) -> tuple[bool, str]:
    """Validate the queue-level verification receipt when it represents a live run."""

    status = str(verification.get("status") or "").strip().lower()
    if status != "pass":
        return False, "bugfix_verification_required"
    if not all(
        str(verification.get(field) or "").strip()
        for field in ("command", "last_run_at", "evidence")
    ):
        return False, "bugfix_verification_required"
    if not (
        requires_runtime_verification(verification.get("command"))
        or evidence_file_ref(verification)
    ):
        return True, "bugfix_verification_valid"

    reference = evidence_file_ref(verification)
    return validate_runtime_evidence(
        project,
        reference,
        expected_command=verification.get("command"),
        anchor=verification.get("last_run_at"),
        expected_sha256=verification.get("evidence_sha256"),
        immutable_root=(evidence_scope_root(project, role, epic_id) if role and epic_id else None),
        expected_epic_id=epic_id or "",
        expected_journey_id=verification.get("journey_id") or "",
    )


def qa_runtime_evidence_state(
    project: Path,
    payload: dict[str, Any],
    *,
    role: str | None = None,
    epic_id: str | None = None,
) -> tuple[bool, str]:
    """Validate runtime claims embedded in a QA artifact.

    Unit-only QA artifacts remain valid without a live lane. Once an artifact
    declares a passing live smoke or browser journey, the claim must point to
    a real, typed runtime artifact; prose and static/mock traces are rejected.
    """

    return _qa_runtime_evidence_state(project, payload, role=role, epic_id=epic_id)


_QA_ABSORBED_LANE_STATUSES = frozenset(
    {
        "n/a",
        "na",
        "skipped",
        "not_applicable",
        "not_run",
    }
)

_APP_RUNTIME_LANE_IDS = frozenset(
    {
        "browser",
        "live_smoke",
        "wire_journey",
    }
)


def _app_required_lane_ids(payload: dict[str, Any]) -> tuple[set[str], str | None]:
    """Return the APP lane contract declared by the charter and lane rows."""

    lanes = payload.get("lanes")
    if not isinstance(lanes, list) or not lanes:
        return set(), "qa_lanes_required"

    lane_ids: set[str] = set()
    row_required: set[str] = set()
    for lane in lanes:
        if not isinstance(lane, dict):
            return set(), "qa_lane_invalid"
        lane_id = str(lane.get("id") or "").strip()
        if not lane_id:
            return set(), "qa_lane_id_required"
        if lane_id in lane_ids:
            return set(), "qa_lane_duplicate"
        lane_ids.add(lane_id)
        if lane.get("required") is True:
            row_required.add(lane_id)

    charter = payload.get("charter")
    charter_required: set[str] = set()
    if isinstance(charter, dict):
        surfaces = charter.get("surfaces_required")
        if isinstance(surfaces, list):
            charter_required = {
                str(surface).strip()
                for surface in surfaces
                if str(surface).strip()
            }

    required = charter_required | row_required
    if not required:
        return set(), "qa_required_lane_missing"
    missing = required - lane_ids
    if missing:
        return set(), "qa_required_lane_missing"
    return required, None


def _app_lane_contract_state(payload: dict[str, Any]) -> tuple[bool, str]:
    """Validate APP's machine-readable required-lane boundary."""

    required, error = _app_required_lane_ids(payload)
    if error:
        return False, error
    lanes = payload.get("lanes")
    assert isinstance(lanes, list)
    by_id = {
        str(lane.get("id") or "").strip(): lane
        for lane in lanes
        if isinstance(lane, dict)
    }
    passing = {"pass", "passed", "complete", "completed"}
    for lane_id in sorted(required):
        status = str(by_id[lane_id].get("status") or "").strip().lower()
        if status not in passing:
            return False, "qa_required_lane_not_pass"
    return True, "qa_required_lanes_pass"


def _qa_runtime_evidence_state(
    project: Path,
    payload: dict[str, Any],
    *,
    role: str | None = None,
    epic_id: str | None = None,
) -> tuple[bool, str]:
    """Validate every declared live QA lane."""
    declared = False
    success_reason = "runtime_evidence_valid"
    immutable_root = evidence_scope_root(project, role, epic_id) if role and epic_id else None

    lanes = payload.get("lanes")
    if isinstance(lanes, list):
        for lane in lanes:
            if not isinstance(lane, dict):
                continue
            lane_id = str(lane.get("id") or "").strip().lower()
            lane_status = str(lane.get("status") or "").strip().lower()
            if lane_id not in _APP_RUNTIME_LANE_IDS:
                continue
            if lane_status in _QA_ABSORBED_LANE_STATUSES or not lane_status:
                continue
            if lane_status not in {"pass", "passed", "complete", "completed"}:
                return False, "qa_required_lane_not_pass"
            declared = True
            reference = evidence_file_ref(lane)
            if not reference:
                return False, "runtime_evidence_required"
            if Path(reference).suffix.lower() in {".json", ".yaml", ".yml"}:
                valid, reason = validate_runtime_evidence(
                    project,
                    reference,
                    expected_command=lane.get("command"),
                    anchor=lane.get("last_run_at") or lane.get("recorded_at"),
                    expected_sha256=lane.get("evidence_sha256"),
                    immutable_root=immutable_root,
                    expected_epic_id=epic_id or "",
                    expected_journey_id=lane.get("journey_id") or "",
                )
            else:
                valid, reason = validate_runtime_artifact_path(
                    project,
                    reference,
                    expected_sha256=lane.get("evidence_sha256"),
                    immutable_root=immutable_root,
                )
                if valid:
                    success_reason = reason
            if not valid:
                return False, reason

    live_smoke = payload.get("live_smoke")
    if isinstance(live_smoke, dict):
        live_status = str(live_smoke.get("status") or "").strip().lower()
        if live_status in _QA_ABSORBED_LANE_STATUSES or not live_status:
            pass
        elif live_status == "pass":
            declared = True
            reference = evidence_file_ref(live_smoke)
            valid, reason = validate_runtime_evidence(
                project,
                reference,
                expected_command=live_smoke.get("command"),
                anchor=live_smoke.get("last_run_at") or live_smoke.get("recorded_at"),
                expected_sha256=live_smoke.get("evidence_sha256"),
                immutable_root=immutable_root,
                expected_epic_id=epic_id or "",
                expected_journey_id=live_smoke.get("journey_id") or "",
            )
            if not valid:
                return valid, reason
        else:
            return False, "qa_live_smoke_not_pass"

    browser = payload.get("browser")
    if isinstance(browser, dict):
        browser_status = str(browser.get("status") or "").strip().lower()
        if browser_status in _QA_ABSORBED_LANE_STATUSES or not browser_status:
            pass
        elif browser_status == "pass":
            declared = True
            journeys = browser.get("journeys")
            if not isinstance(journeys, list) or not journeys:
                return False, "qa_browser_journeys_required"
            reference = evidence_file_ref(browser)
            if not reference:
                return False, "qa_browser_evidence_required"
            if Path(reference).suffix.lower() in {".json", ".yaml", ".yml"}:
                valid, reason = validate_runtime_evidence(
                    project,
                    reference,
                    expected_command=browser.get("command"),
                    anchor=browser.get("last_run_at") or browser.get("recorded_at"),
                    expected_sha256=browser.get("evidence_sha256"),
                    immutable_root=immutable_root,
                    expected_epic_id=epic_id or "",
                    expected_journey_id=browser.get("journey_id") or "",
                )
            else:
                valid, reason = validate_runtime_artifact_path(
                    project,
                    reference,
                    expected_sha256=browser.get("evidence_sha256"),
                    immutable_root=immutable_root,
                )
                if valid:
                    success_reason = reason
            if not valid:
                return valid, reason
        else:
            return False, "qa_browser_not_pass"

    return True, success_reason if declared else "qa_runtime_evidence_not_declared"


def qa_pass_state(project: Path, role: str, epic_id: str) -> tuple[bool, str]:
    """Return whether the latest QA PASS has valid declared runtime evidence."""

    from .qa_route import qa_artifact_wire_appetite_conflict

    wire_ok, wire_reason = qa_artifact_wire_appetite_conflict(project, role, epic_id)
    if not wire_ok:
        return False, wire_reason

    artifacts = phase_artifacts(project, role, epic_id, "qa")
    if not artifacts:
        return False, "qa_artifact_missing"
    payload = phase_payload(artifacts[-1])
    if payload is None:
        return False, "qa_artifact_invalid"
    qa_result = qa_verdict(artifacts[-1])
    if qa_result != "pass":
        return False, "qa_result_not_pass"
    suite_scope = str(payload.get("suite_scope") or "").strip().lower()
    if role == "app" and suite_scope != "app_lanes":
        return False, "qa_suite_scope_app_lanes_required"
    if role == "app":
        lanes_valid, lanes_reason = _app_lane_contract_state(payload)
        if not lanes_valid:
            top_level_failure = any(
                isinstance(payload.get(name), dict)
                and str(payload[name].get("status") or "").strip().lower()
                not in _QA_ABSORBED_LANE_STATUSES | {"", "pass", "passed", "complete", "completed"}
                for name in ("live_smoke", "browser")
            )
            if lanes_reason != "qa_lanes_required" or not top_level_failure:
                return False, lanes_reason
    # A PASS cannot close or advance QA while a product bug is still queued.
    # Closed historical queues remain valid evidence for a re-QA; only open
    # work items block the PASS.
    queue_payload = phase_payload(bugfix_queue_path(project, role, epic_id))
    if isinstance(queue_payload, dict):
        items = queue_payload.get("items")
        if isinstance(items, list) and any(
            isinstance(item, dict)
            and str(item.get("status") or "").strip().lower()
            in {"open", "in_progress", "blocked"}
            for item in items
        ):
            return False, "bugfix_queue_open"
    synced, sync_reason = sync_qa_runtime_evidence(project, role, epic_id)
    if not synced:
        return False, sync_reason
    # Re-read the artifact after an atomic anchor refresh.  The runtime file is
    # the timestamp SoT; validating the pre-refresh mapping would reject the
    # same evidence that was just reconciled.
    payload = phase_payload(artifacts[-1])
    if payload is None:
        return False, "qa_artifact_invalid"
    return _qa_runtime_evidence_state(project, payload, role=role, epic_id=epic_id)


def bugfix_queue_path(project: Path, role: str, epic_id: str) -> Path:
    return project / "memory-bank" / normalize_role(role) / "bugfix" / epic_id / "bugfix-queue.yaml"


def bugfix_report_paths(project: Path, role: str, epic_id: str) -> list[Path]:
    root = bugfix_queue_path(project, role, epic_id).parent
    return sorted(root.glob("bugfix-*.md")) if root.is_dir() else []


def sync_qa_runtime_evidence(project: Path, role: str, epic_id: str) -> tuple[bool, str]:
    """Materialize QA captures into the epic-owned immutable evidence scope.

    This is an explicit write operation used by the PASS boundary.  It never
    rewrites a QA timestamp to make a mutable shared capture appear current.
    A stale anchor remains a real validation failure and must be regenerated by
    the QA run.
    """

    artifacts = phase_artifacts(project, role, epic_id, "qa")
    if not artifacts:
        return True, "qa_runtime_evidence_not_declared"
    path = artifacts[-1]
    payload = phase_payload(path)
    if payload is None:
        return False, "qa_artifact_invalid"

    changed = False

    def sync_entry(entry: dict[str, Any], *, lane: str) -> tuple[bool, str]:
        nonlocal changed
        if str(entry.get("status") or "").strip().lower() != "pass":
            return True, "runtime_evidence_not_declared"
        reference = evidence_file_ref(entry)
        if not reference:
            return True, "runtime_evidence_not_declared"
        try:
            materialized = materialize_runtime_evidence(
                project,
                role=role,
                epic_id=epic_id,
                reference=reference,
                journey_id=entry.get("journey_id") or lane,
            )
        except ValueError as exc:
            return False, str(exc)
        if entry.get("evidence_file") != materialized.path:
            entry["evidence_file"] = materialized.path
            changed = True
        if entry.get("evidence_sha256") != materialized.sha256:
            entry["evidence_sha256"] = materialized.sha256
            changed = True
        return True, "runtime_evidence_valid"

    live_smoke = payload.get("live_smoke")
    if isinstance(live_smoke, dict):
        ok, reason = sync_entry(live_smoke, lane="live-smoke")
        if not ok:
            return False, reason

    browser = payload.get("browser")
    if isinstance(browser, dict):
        ok, reason = sync_entry(browser, lane="browser")
        if not ok:
            return False, reason

    lanes = payload.get("lanes")
    if isinstance(lanes, list):
        for lane in lanes:
            if not isinstance(lane, dict):
                continue
            lane_id = str(lane.get("id") or "").strip().lower()
            lane_status = str(lane.get("status") or "").strip().lower()
            if lane_id not in _APP_RUNTIME_LANE_IDS:
                continue
            if lane_status in _QA_ABSORBED_LANE_STATUSES or not lane_status:
                continue
            if lane_status in {"pass", "passed", "complete", "completed"}:
                ok, reason = sync_entry(lane, lane=lane_id)
                if not ok:
                    return False, reason

    if not changed:
        return True, "qa_runtime_anchors_current"

    content = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return True, "qa_runtime_evidence_materialized"


def _bugfix_current_item(payload: dict[str, Any]) -> dict[str, Any] | None:
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return None
    current_id = str(payload.get("current_id") or "").strip()
    if current_id:
        for item in items:
            if isinstance(item, dict) and str(item.get("id") or "").strip() == current_id:
                return item
    for preferred in ("in_progress", "open", "blocked"):
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("status") or "").strip().lower() == preferred:
                return item
    for item in reversed(items):
        if isinstance(item, dict):
            return item
    return None


def bugfix_queue_coherence_state(project: Path, role: str, epic_id: str) -> tuple[bool, str]:
    """Fail-closed when queue header/report drift away from the current item SoT."""
    path = bugfix_queue_path(project, role, epic_id)
    payload = phase_payload(path)
    if payload is None:
        return False, "bugfix_queue_missing"
    if payload.get("schema") != "epic-bugfix-queue/v1":
        return False, "bugfix_queue_schema_invalid"
    current = _bugfix_current_item(payload)
    if current is None:
        return True, "bugfix_queue_coherence_ok"
    item_status = str(current.get("status") or "").strip().lower()
    if item_status not in {"open", "in_progress", "blocked"}:
        return True, "bugfix_queue_coherence_ok"
    verification = payload.get("verification")
    if isinstance(verification, dict):
        item_evidence = str(current.get("evidence") or "").strip()
        verification_evidence = str(verification.get("evidence") or "").strip()
        if item_evidence and verification_evidence and item_evidence != verification_evidence:
            return False, "bugfix_queue_coherence_drift"
        verification_status = str(verification.get("status") or "").strip().lower()
        if verification_status == "pass":
            return False, "bugfix_queue_coherence_drift"
    item_class = str(current.get("class") or "").strip()
    if item_class:
        for report in sorted(path.parent.glob("bugfix-*.md")):
            try:
                text = report.read_text(encoding="utf-8")
            except OSError:
                continue
            if not text.strip():
                continue
            class_mentioned = "Class:" in text or "class:" in text
            if class_mentioned and item_class not in text:
                return False, "bugfix_report_coherence_drift"
    return True, "bugfix_queue_coherence_ok"


def _sync_bugfix_queue_coherence_payload(payload: dict[str, Any]) -> bool:
    """Rewrite verification.evidence from the current open item so header cannot drift."""
    current = _bugfix_current_item(payload)
    if current is None:
        return False
    item_status = str(current.get("status") or "").strip().lower()
    if item_status not in {"open", "in_progress", "blocked"}:
        return False
    verification = payload.get("verification")
    if not isinstance(verification, dict):
        verification = {}
        payload["verification"] = verification
    changed = False
    item_evidence = str(current.get("evidence") or "").strip()
    if item_evidence and str(verification.get("evidence") or "").strip() != item_evidence:
        verification["evidence"] = item_evidence
        changed = True
    verification_status = str(verification.get("status") or "").strip().lower()
    if verification_status in {"", "pass"}:
        verification["status"] = "blocked"
        changed = True
    item_verify = str(current.get("verify") or "").strip()
    if item_verify and not str(verification.get("command") or "").strip():
        verification["command"] = item_verify
        changed = True
    item_evidence_file = evidence_file_ref(current)
    if item_evidence_file and evidence_file_ref(verification) != item_evidence_file:
        verification["evidence_file"] = item_evidence_file
        changed = True
    return changed


def bugfix_queue_state(project: Path, role: str, epic_id: str) -> tuple[bool, str]:
    """Validate the machine SoT that controls BUGFIX completion."""
    path = bugfix_queue_path(project, role, epic_id)
    payload = phase_payload(path)
    if payload is None:
        return False, "bugfix_queue_missing"
    if payload.get("schema") != "epic-bugfix-queue/v1":
        return False, "bugfix_queue_schema_invalid"
    coherence_ok, coherence_reason = bugfix_queue_coherence_state(project, role, epic_id)
    if not coherence_ok:
        return False, coherence_reason
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return False, "bugfix_queue_items_missing"
    statuses: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            return False, "bugfix_queue_item_invalid"
        status = str(item.get("status") or "").strip().lower()
        if status not in {"open", "in_progress", "blocked", "done", "closed", "cancelled"}:
            return False, "bugfix_queue_item_invalid"
        item_ok, item_reason = _terminal_item_evidence_state(
            project,
            item,
            role=role,
            epic_id=epic_id,
        )
        if not item_ok:
            return False, item_reason
        statuses.append(status)
    if any(status in {"open", "in_progress", "blocked"} for status in statuses):
        return False, "bugfix_queue_open"
    verification = payload.get("verification")
    if not isinstance(verification, dict):
        return False, "bugfix_verification_required"
    verification_ok, verification_reason = _queue_verification_state(
        project,
        verification,
        role=role,
        epic_id=epic_id,
    )
    if not verification_ok:
        return False, verification_reason
    return True, "bugfix_queue_ready"


def bugfix_queue_needs_human_state(
    project: Path, role: str, epic_id: str
) -> tuple[bool, str]:
    """Return whether BUGFIX has reached an explicit, terminal human boundary.

    A blocked queue remains non-finishable: it must never pass ``verify-bugfix``.
    It is nevertheless terminal for automatic execution when every remaining
    active item records a concrete ``blocked_reason`` and explicitly requests
    human action.  Keeping this distinct from ``bugfix_queue_state`` preserves
    the normal evidence requirements for a successful BUGFIX transition.
    """
    path = bugfix_queue_path(project, role, epic_id)
    payload = phase_payload(path)
    if payload is None:
        return False, "bugfix_queue_missing"
    if payload.get("schema") != "epic-bugfix-queue/v1":
        return False, "bugfix_queue_schema_invalid"
    coherence_ok, coherence_reason = bugfix_queue_coherence_state(project, role, epic_id)
    if not coherence_ok:
        return False, coherence_reason
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return False, "bugfix_queue_items_missing"

    active_items: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            return False, "bugfix_queue_item_invalid"
        status = str(item.get("status") or "").strip().lower()
        if status not in {"open", "in_progress", "blocked", "done", "closed", "cancelled"}:
            return False, "bugfix_queue_item_invalid"
        if status in {"open", "in_progress", "blocked"}:
            active_items.append(item)

    if not active_items:
        return False, "bugfix_queue_no_active_items"
    if any(str(item.get("status") or "").strip().lower() != "blocked" for item in active_items):
        return False, "bugfix_queue_actionable_items_remain"
    if any(
        item.get("needs_human") is not True
        or not str(item.get("blocked_reason") or "").strip()
        for item in active_items
    ):
        return False, "bugfix_queue_blocked_not_terminal"
    return True, "bugfix_queue_blocked_needs_human"


def sync_bugfix_queue_evidence(project: Path, role: str, epic_id: str) -> tuple[bool, str]:
    """Materialize runtime queue captures into the epic-owned evidence scope.

    Queue timestamps are claims about the run that produced the capture.  This
    operation may update the evidence reference and hash, but never silently
    changes ``done_at`` or ``last_run_at``.
    """

    path = bugfix_queue_path(project, role, epic_id)
    payload = phase_payload(path)
    if payload is None:
        return False, "bugfix_queue_missing"
    if payload.get("schema") != "epic-bugfix-queue/v1":
        return False, "bugfix_queue_schema_invalid"
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return False, "bugfix_queue_items_missing"

    changed = False
    def materialize_entry(entry: dict[str, Any], lane: str) -> tuple[bool, str]:
        nonlocal changed
        reference = evidence_file_ref(entry)
        try:
            materialized = materialize_runtime_evidence(
                project,
                role=role,
                epic_id=epic_id,
                reference=reference,
                journey_id=entry.get("journey_id") or lane,
            )
        except ValueError as exc:
            return False, str(exc)
        if entry.get("evidence_file") != materialized.path:
            entry["evidence_file"] = materialized.path
            changed = True
        if entry.get("evidence_sha256") != materialized.sha256:
            entry["evidence_sha256"] = materialized.sha256
            changed = True
        return True, "runtime_evidence_valid"

    for item in items:
        if not isinstance(item, dict):
            return False, "bugfix_queue_item_invalid"
        status = str(item.get("status") or "").strip().lower()
        if status not in {"done", "closed"} or not is_runtime_claim(item):
            continue
        if status == "done" and not str(item.get("done_at") or "").strip():
            return False, "bugfix_item_done_at_required"
        ok, reason = materialize_entry(item, "bugfix-item")
        if not ok:
            return False, reason

    verification = payload.get("verification")
    if isinstance(verification, dict) and str(verification.get("status") or "").strip().lower() == "pass":
        if (
            requires_runtime_verification(verification.get("command"))
            or evidence_file_ref(verification)
        ):
            ok, reason = materialize_entry(verification, "bugfix-verification")
            if not ok:
                return False, reason

    if _sync_bugfix_queue_coherence_payload(payload):
        changed = True

    if not changed:
        return True, "bugfix_queue_anchors_current"

    content = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return True, "bugfix_queue_evidence_materialized"


def _timestamp_seconds(value: object) -> float | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def bugfix_queue_intake(project: Path, role: str, epic_id: str) -> tuple[bool, str]:
    """Validate a QA-created queue before BUGFIX has completed it."""
    path = bugfix_queue_path(project, role, epic_id)
    payload = phase_payload(path)
    if payload is None:
        return False, "bugfix_queue_missing"
    if payload.get("schema") != "epic-bugfix-queue/v1":
        return False, "bugfix_queue_schema_invalid"
    coherence_ok, coherence_reason = bugfix_queue_coherence_state(project, role, epic_id)
    if not coherence_ok:
        return False, coherence_reason
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return False, "bugfix_queue_items_missing"
    statuses = []
    for item in items:
        if not isinstance(item, dict):
            return False, "bugfix_queue_item_invalid"
        status = str(item.get("status") or "").strip().lower()
        if status not in {"open", "in_progress", "blocked", "done", "closed", "cancelled"}:
            return False, "bugfix_queue_item_invalid"
        item_ok, item_reason = _terminal_item_evidence_state(
            project,
            item,
            role=role,
            epic_id=epic_id,
        )
        if not item_ok:
            return False, item_reason
        statuses.append(status)
    verification = payload.get("verification")
    if isinstance(verification, dict) and str(verification.get("status") or "").strip().lower() == "pass":
        verification_ok, verification_reason = _queue_verification_state(
            project,
            verification,
            role=role,
            epic_id=epic_id,
        )
        if not verification_ok:
            return False, verification_reason
    return True, "bugfix_queue_valid"


def bugfix_queue_route_intake(project: Path, role: str, epic_id: str) -> tuple[bool, str]:
    """Validate the minimum structure needed to route QA FAIL into BUGFIX.

    Terminal evidence is intentionally checked by the BUGFIX gate.  A stale
    historical terminal item must not strand a new product failure in QA.
    """
    path = bugfix_queue_path(project, role, epic_id)
    payload = phase_payload(path)
    if payload is None:
        return False, "bugfix_queue_missing"
    if payload.get("schema") != "epic-bugfix-queue/v1":
        return False, "bugfix_queue_schema_invalid"
    coherence_ok, coherence_reason = bugfix_queue_coherence_state(project, role, epic_id)
    if not coherence_ok:
        return False, coherence_reason
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return False, "bugfix_queue_items_missing"
    open_items = False
    for item in items:
        if not isinstance(item, dict):
            return False, "bugfix_queue_item_invalid"
        status = str(item.get("status") or "").strip().lower()
        if status not in {"open", "in_progress", "blocked", "done", "closed", "cancelled"}:
            return False, "bugfix_queue_item_invalid"
        open_items = open_items or status in {"open", "in_progress", "blocked"}
    return (True, "bugfix_queue_route_ready") if open_items else (False, "bugfix_queue_open_item_required")


def qa_verdict(path: Path) -> str | None:
    payload = phase_payload(path)
    if payload is None:
        return None
    if payload.get("schema") not in _QA_SCHEMAS:
        return None
    if "verdict" in payload or "status" in payload:
        return None
    value = payload.get("qa_result")
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized if normalized in {"pass", "fail", "blocked"} else None
