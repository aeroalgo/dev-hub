from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class BlockerRouteClass(StrEnum):
    SCOPE_EXPAND = "A_scope_expand"
    RUNTIME = "B_runtime"
    NEED_HUMAN = "C_need_human"
    IN_SCOPE_FIX = "D_in_scope_fix"


_RUNTIME_TOKENS = (
    "docker",
    "compose",
    "container",
    "image pull",
    "tls",
    "econnreset",
    "playwright",
    "chromium",
    "sync_playwright",
    "keycloak",
    "modulenotfound",
    ".venv",
    "pip install",
    "npm err",
    "runtime",
    "bootstrap",
    "seed",
    "credential",
    "login",
    "uvicorn",
    "connection refused",
    "backend not",
    "local.restart",
)

_FORBIDDEN_EXPAND_PREFIXES = (
    ".cursor/rules/",
    ".claude/",
    ".agents/skills/",
    ".git/",
    "node_modules/",
    ".venv/",
    "venv/",
    "/etc/",
    "/home/",
    "/usr/",
)

_SCOPE_EXPAND_CAP = 5


@dataclass(frozen=True)
class RoutedBlocker:
    row: str
    route: BlockerRouteClass
    path: str | None = None
    dependency_of: str | None = None
    reason: str = ""


def _split_blocker_row(row: str) -> tuple[str, str, str]:
    parts = [part.strip() for part in str(row or "").split("|")]
    while len(parts) < 3:
        parts.append("")
    return parts[0], parts[1], "|".join(parts[2:]).strip()


def _normalize_rel(path: str) -> str:
    text = str(path or "").strip().replace("\\", "/")
    if text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


def _is_under_project(project: Path, rel: str) -> bool:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        return False
    lowered = rel.lower()
    if any(lowered.startswith(prefix) for prefix in _FORBIDDEN_EXPAND_PREFIXES):
        return False
    candidate = (project / rel).resolve()
    try:
        candidate.relative_to(project.resolve())
    except ValueError:
        return False
    return True


def _package_dir(rel: str) -> str:
    path = Path(_normalize_rel(rel))
    if path.name == "__init__.py":
        return path.parent.as_posix()
    if path.suffix in {".py", ".js", ".ts", ".tsx", ".json"}:
        return path.parent.as_posix()
    return path.as_posix()


def _dependency_of(rel: str, allowlist: list[str]) -> str | None:
    target = _normalize_rel(rel)
    if not target:
        return None
    target_pkg = _package_dir(target)
    for raw in allowlist:
        base = _normalize_rel(raw)
        if not base:
            continue
        if target == base:
            return base
        base_pkg = _package_dir(base)
        if target_pkg and base_pkg and (
            target_pkg == base_pkg
            or target_pkg.startswith(base_pkg + "/")
            or base_pkg.startswith(target_pkg + "/")
        ):
            return base
        # DocType / module tree: same first 5 path segments under elms/…/doctype/
        t_parts = target.split("/")
        b_parts = base.split("/")
        if "doctype" in t_parts and "doctype" in b_parts:
            ti = t_parts.index("doctype")
            bi = b_parts.index("doctype")
            if t_parts[: ti + 2] == b_parts[: bi + 2]:
                return base
    return None


def _looks_runtime(row: str, path: str, fix: str) -> bool:
    blob = f"{row} {path} {fix}".lower()
    return any(token in blob for token in _RUNTIME_TOKENS)


def classify_blocker_row(
    row: str,
    *,
    project: Path,
    allowlist: list[str],
) -> RoutedBlocker:
    blocker_id, path_raw, fix = _split_blocker_row(row)
    path = _normalize_rel(path_raw)
    allow = [_normalize_rel(item) for item in allowlist if str(item).strip()]

    if _looks_runtime(row, path, fix):
        return RoutedBlocker(
            row=row,
            route=BlockerRouteClass.RUNTIME,
            path=path or None,
            reason="project deps/runtime gap — Environment bootstrap / runtime-bootstrap",
        )

    if path and path in allow:
        return RoutedBlocker(
            row=row,
            route=BlockerRouteClass.IN_SCOPE_FIX,
            path=path,
            dependency_of=path,
            reason="path already in shard files:",
        )

    if path and _is_under_project(project, path):
        dep = _dependency_of(path, allow)
        if dep:
            return RoutedBlocker(
                row=row,
                route=BlockerRouteClass.SCOPE_EXPAND,
                path=path,
                dependency_of=dep,
                reason=f"project-local dependency of {dep}",
            )
        return RoutedBlocker(
            row=row,
            route=BlockerRouteClass.NEED_HUMAN,
            path=path,
            reason="path under project but not a dependency of current shard files:",
        )

    if path:
        return RoutedBlocker(
            row=row,
            route=BlockerRouteClass.NEED_HUMAN,
            path=path,
            reason="path outside project / forbidden expand surface",
        )

    # No path: treat non-runtime product prose as in-scope parent fix attempt
    if blocker_id or fix:
        return RoutedBlocker(
            row=row,
            route=BlockerRouteClass.IN_SCOPE_FIX,
            reason="no concrete expand path — fix within current files: or re-emit path",
        )
    return RoutedBlocker(
        row=row,
        route=BlockerRouteClass.NEED_HUMAN,
        reason="empty blocker row",
    )


def classify_blocker_rows(
    rows: list[str],
    *,
    project: Path,
    allowlist: list[str],
) -> list[RoutedBlocker]:
    routed = [
        classify_blocker_row(row, project=project, allowlist=allowlist)
        for row in rows
        if str(row).strip()
    ]
    expand = [item for item in routed if item.route == BlockerRouteClass.SCOPE_EXPAND]
    if len(expand) > _SCOPE_EXPAND_CAP:
        kept = {id(item) for item in expand[:_SCOPE_EXPAND_CAP]}
        trimmed: list[RoutedBlocker] = []
        for item in routed:
            if item.route != BlockerRouteClass.SCOPE_EXPAND:
                trimmed.append(item)
                continue
            if id(item) in kept:
                trimmed.append(item)
            else:
                trimmed.append(
                    RoutedBlocker(
                        row=item.row,
                        route=BlockerRouteClass.NEED_HUMAN,
                        path=item.path,
                        dependency_of=item.dependency_of,
                        reason=f"scope_expand cap {_SCOPE_EXPAND_CAP} exceeded this FAIL cycle",
                    )
                )
        return trimmed
    return routed


def expand_paths(routed: list[RoutedBlocker]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for item in routed:
        if item.route != BlockerRouteClass.SCOPE_EXPAND or not item.path:
            continue
        if item.path in seen:
            continue
        seen.add(item.path)
        paths.append(item.path)
    return paths


def render_blocker_route_block(
    routed: list[RoutedBlocker],
    *,
    gate_agent: str,
) -> str:
    if not routed:
        return ""
    lines = [
        "BLOCKER ROUTE (HARD — classify then act; FORBIDDEN diary-stop):",
    ]
    expand = expand_paths(routed)
    runtime = [item for item in routed if item.route == BlockerRouteClass.RUNTIME]
    human = [item for item in routed if item.route == BlockerRouteClass.NEED_HUMAN]
    in_scope = [item for item in routed if item.route == BlockerRouteClass.IN_SCOPE_FIX]

    if expand:
        lines.append(
            f"A_scope_expand (≤{_SCOPE_EXPAND_CAP}): add these concrete project-local "
            "dependency paths to BOTH decompose shard `files:` AND implement `files:`, "
            "then fix them in this same session:"
        )
        for item in routed:
            if item.route != BlockerRouteClass.SCOPE_EXPAND:
                continue
            lines.append(
                f"- {item.path} (dependency_of={item.dependency_of}) | {item.reason}"
            )
        lines.append(
            "Emit machine note `scope_expand_required: "
            + ", ".join(expand)
            + " | <blocker_id> | dependency_of=<files path>` in implement evidence."
        )
    if runtime:
        lines.append(
            "B_runtime: missing/broken project deps or local runtime — Environment bootstrap / "
            "runtime-bootstrap from project SoT (tooling, packages, services, seed/login). "
            "NOT scope_expand. Restore capability, then re-run the blocked lane."
        )
        for item in runtime[:8]:
            lines.append(f"- {item.row}")
    if in_scope:
        lines.append(
            "D_in_scope_fix: path already in allowlist (or no expand path) — fix inside "
            f"current `files:` then spawn {gate_agent}."
        )
        for item in in_scope[:8]:
            lines.append(f"- {item.row}")
    if human:
        lines.append(
            "C_need_human: out-of-project / non-dependency / expand-cap — record "
            "NEED_HUMAN with concrete reason; FORBIDDEN pretend fixed."
        )
        for item in human[:8]:
            lines.append(f"- {item.row} | {item.reason}")

    lines.append(
        f"Then spawn agent_type={gate_agent} again in the same step life. "
        "FORBIDDEN: Stop-at-scope prose exit while A/B blockers remain."
    )
    return "\n".join(lines)


def load_step_allowlist(
    project: Path,
    role: str,
    epic_id: str,
    step_id: str,
    *,
    kind: str = "feature",
) -> list[str]:
    """Union of decompose shard + implement artifact `files:` for the live step."""

    from .index import implement_path, load_queue, load_step_decompose

    paths: list[str] = []
    seen: set[str] = set()

    def _add(raw: object) -> None:
        text = _normalize_rel(str(raw or ""))
        if not text or text in seen:
            return
        seen.add(text)
        paths.append(text)

    try:
        queue = load_queue(project, role, epic_id, kind=kind)
    except (FileNotFoundError, ValueError, OSError):
        return paths
    step = next((item for item in queue.steps if item.step_id == step_id), None)
    if step is None:
        return paths
    try:
        payload = load_step_decompose(project, queue, step)
    except (FileNotFoundError, ValueError, OSError):
        payload = {}
    if isinstance(payload, dict):
        for item in payload.get("files") or []:
            _add(item)
        produces = (payload.get("context") or {}).get("produces") or []
        if isinstance(produces, list):
            for item in produces:
                if isinstance(item, dict):
                    _add(item.get("path"))
                else:
                    _add(item)
    try:
        impl = implement_path(project, role, epic_id, step, kind=kind)
        if impl.is_file():
            import yaml

            data = yaml.safe_load(impl.read_text(encoding="utf-8")) or {}
            if isinstance(data, dict):
                for item in data.get("files") or []:
                    _add(item)
    except (OSError, UnicodeError, ValueError):
        pass
    return paths


__all__ = [
    "BlockerRouteClass",
    "RoutedBlocker",
    "classify_blocker_row",
    "classify_blocker_rows",
    "expand_paths",
    "load_step_allowlist",
    "render_blocker_route_block",
]
