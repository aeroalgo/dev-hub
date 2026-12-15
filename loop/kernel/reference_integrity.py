from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .index import bugfix_queue_path, phase_artifacts, phase_payload, normalize_role


_EXPLICIT_PATH_FIELDS = frozenset(
    {
        "evidence_file",
        "runtime_evidence_file",
        "trace_file",
        "qa_artifact",
        "qa_path",
        "qa_ref",
        "source_qa",
        "context_sync_path",
        "sync_path",
        "decompose_ref",
        "catalog",
        "stack_profile",
    }
)
_PATH_TOKEN_RE = re.compile(r"`([^`]+)`|(?:^|:)\s*([^\s,;]+)")


def _relative_path(project: Path, raw: object) -> Path | None:
    value = str(raw or "").strip().strip("'\"")
    if not value or value.startswith("<") or "://" in value:
        return None
    candidate = Path(value)
    if candidate.is_absolute():
        try:
            candidate = candidate.resolve().relative_to(project.resolve())
        except ValueError:
            return None
    resolved = (project / candidate).resolve()
    try:
        resolved.relative_to(project.resolve())
    except ValueError:
        return None
    return resolved


def _add_mapping_refs(project: Path, payload: Any, *, source: str, issues: list[dict[str, str]], checked: list[str]) -> None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in _EXPLICIT_PATH_FIELDS and isinstance(value, str) and value.strip():
                checked.append(f"{source}:{key}")
                target = _relative_path(project, value)
                if target is None or not target.is_file():
                    issues.append({"code": "reference_missing", "source": source, "field": key, "reference": value})
            else:
                _add_mapping_refs(project, value, source=source, issues=issues, checked=checked)
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            _add_mapping_refs(project, value, source=f"{source}[{index}]", issues=issues, checked=checked)


def _add_context_refs(project: Path, path: Path, issues: list[dict[str, str]], checked: list[str]) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        issues.append({"code": "reference_source_unreadable", "source": str(path)})
        return
    for number, line in enumerate(lines, start=1):
        if not re.search(r"QA evidence|Source.*QA|Wire/smoke", line, re.IGNORECASE):
            continue
        values = [match[0] or match[1] for match in _PATH_TOKEN_RE.findall(line)]
        for value in values:
            if not ("/" in value or value.endswith((".yaml", ".yml", ".json", ".md"))):
                continue
            checked.append(f"{path.relative_to(project).as_posix()}:{number}")
            target = _relative_path(project, value)
            if target is None or not target.is_file():
                issues.append({
                    "code": "reference_missing",
                    "source": f"{path.relative_to(project).as_posix()}:{number}",
                    "reference": value,
                })


def inspect_reference_integrity(project: Path, role: str, epic_id: str) -> dict[str, Any]:
    role_value = normalize_role(role)
    issues: list[dict[str, str]] = []
    checked: list[str] = []

    qa_paths = phase_artifacts(project, role_value, epic_id, "qa")
    if qa_paths:
        payload = phase_payload(qa_paths[-1])
        if payload is None:
            issues.append({"code": "reference_source_invalid", "source": str(qa_paths[-1])})
        else:
            _add_mapping_refs(project, payload, source=qa_paths[-1].relative_to(project).as_posix(), issues=issues, checked=checked)

    queue_path = bugfix_queue_path(project, role_value, epic_id)
    if queue_path.is_file():
        payload = phase_payload(queue_path)
        if payload is None:
            issues.append({"code": "reference_source_invalid", "source": queue_path.relative_to(project).as_posix()})
        else:
            _add_mapping_refs(project, payload, source=queue_path.relative_to(project).as_posix(), issues=issues, checked=checked)

    sync_paths = phase_artifacts(project, role_value, epic_id, "context-sync")
    if sync_paths:
        _add_context_refs(project, sync_paths[-1], issues, checked)

    return {
        "ok": not issues,
        "role": role_value,
        "epic_id": epic_id,
        "checked": checked,
        "issues": issues,
    }


__all__ = ["inspect_reference_integrity"]
