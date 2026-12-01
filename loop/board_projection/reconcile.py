from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .mapping import load_board_epic_map, resolve_map_path


def project_after_transition(*args: Any, **kwargs: Any) -> Any:
    """Lazy compatibility seam for the board projection write service.

    Keeping this name at module scope preserves the test/integration patch
    point without importing ``service`` while the kernel is still importing.
    """
    from .service import project_after_transition as _project_after_transition

    return _project_after_transition(*args, **kwargs)


_ROLES = ("back", "front", "integration", "app")


def _epic_ref(row: dict[str, Any]) -> str:
    for value in (row.get("epic_id"), row.get("id")):
        if str(value or "").strip():
            return str(value).strip()
    plan = str(row.get("plan") or "").strip()
    stem = Path(plan).stem
    return stem[5:] if stem.startswith("plan-") else stem


def _roadmap_done(project: Path, role: str) -> list[str]:
    path = project / "memory-bank" / role / "roadmap" / "queue.yaml"
    if not path.is_file():
        return []
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError):
        return []
    if not isinstance(payload, dict):
        return []
    done = payload.get("done")
    if not isinstance(done, list):
        return []
    return [ref for row in done if isinstance(row, dict) and (ref := _epic_ref(row))]


def desired_board_phases(project: Path, cursor: Any | None = None) -> dict[str, str]:
    desired: dict[str, str] = {}
    for role in _ROLES:
        for epic_id in _roadmap_done(project, role):
            desired[epic_id] = "DONE"
    if cursor is not None and str(getattr(cursor, "epic_id", "") or "").strip():
        phase = "DONE" if getattr(getattr(cursor, "status", None), "value", "") == "complete" else str(cursor.phase)
        desired[str(cursor.epic_id)] = phase
    return desired


def inspect_board_drift(project: Path, cursor: Any | None = None) -> dict[str, Any]:
    map_path = resolve_map_path(project_root=project)
    board_map = load_board_epic_map(map_path)
    desired = desired_board_phases(project, cursor)
    issues: list[dict[str, Any]] = []
    for epic_id, phase in sorted(desired.items()):
        entry = board_map.epics.get(epic_id)
        actual = entry.last_phase if entry is not None else None
        if actual != phase or (entry is not None and entry.sync_error):
            issues.append(
                {
                    "code": "board_projection_drift",
                    "epic_id": epic_id,
                    "expected_phase": phase,
                    "actual_phase": actual,
                    "sync_error": entry.sync_error if entry is not None else None,
                }
            )
    return {
        "ok": not issues,
        "map_path": str(map_path),
        "provider": board_map.provider,
        "desired": desired,
        "issues": issues,
    }


def reconcile_board(
    project: Path,
    *,
    cursor: Any | None = None,
    epic_id: str | None = None,
    role: str = "auto",
) -> dict[str, Any]:
    desired = desired_board_phases(project, cursor)
    if epic_id:
        target = str(epic_id).strip()
        if target not in desired:
            return {
                "ok": False,
                "issues": [{"code": "epic_not_in_durable_state", "epic_id": target}],
                "results": [],
            }
        desired = {target: desired[target]}
    results: list[dict[str, Any]] = []
    for target, phase in sorted(desired.items()):
        target_role = role
        if target_role in {"", "auto"} and cursor is not None and str(getattr(cursor, "epic_id", "")) == target:
            target_role = str(cursor.role)
        if target_role in {"", "auto"}:
            target_role = next((candidate for candidate in _ROLES if target in _roadmap_done(project, candidate)), "back")
        result = project_after_transition(
            project_root=project,
            epic_id=target,
            phase=phase,
            role=target_role,
            kind=getattr(cursor, "kind", None) if cursor is not None and getattr(cursor, "epic_id", "") == target else None,
        )
        results.append(
            {
                "epic_id": target,
                "phase": phase,
                "role": target_role,
                "status": result.status,
                "external_id": result.external_id,
                "error": result.error,
                "diagnostic_id": result.diagnostic_id,
            }
        )
    return {
        "ok": all(row["status"] in {"success", "disabled"} for row in results),
        "results": results,
    }


__all__ = ["desired_board_phases", "inspect_board_drift", "reconcile_board"]
