from __future__ import annotations

from pathlib import Path
from typing import Any

from .index import implement_path, load_queue


def _nonempty_rows(rows: object) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if not isinstance(rows, list):
        return out
    for row in rows:
        text = " ".join(str(row or "").split()).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def scrape_implement_open_blockers(
    project: Path,
    role: str,
    epic_id: str,
    step_id: str,
    *,
    kind: str = "feature",
) -> list[str]:
    """Turn implement-artifact diary blockers into machine-carry rows."""

    try:
        queue = load_queue(project, role, epic_id, kind=kind)
    except (FileNotFoundError, ValueError, OSError):
        return []
    step = next((item for item in queue.steps if item.step_id == step_id), None)
    if step is None:
        return []
    path = implement_path(project, role, epic_id, step, kind=kind)
    if not path.is_file():
        return []
    try:
        import yaml
    except ImportError:
        return []
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return []
    if not isinstance(payload, dict):
        return []

    rows: list[str] = []
    for evidence in payload.get("evidence") or []:
        if not isinstance(evidence, dict):
            continue
        result = str(evidence.get("result") or "").strip()
        lowered = result.lower()
        if not result:
            continue
        if not any(token in lowered for token in ("blocked", "blocker", "fail", "error")):
            continue
        if "passed" in lowered and "blocked" not in lowered and "fail" not in lowered:
            continue
        command = " ".join(str(evidence.get("command") or "").split())[:120]
        summary = " ".join(result.split())[:360]
        rows.append(f"evidence:{command or 'check'} | {summary}")

    for decision in payload.get("decisions") or []:
        if not isinstance(decision, dict):
            continue
        decision_text = str(decision.get("decision") or "").strip()
        why = str(decision.get("why") or "").strip()
        blob = f"{decision_text} {why}".lower()
        if not decision_text:
            continue
        if not any(
            token in blob
            for token in ("stop", "blocker", "blocked", "outside", "cannot", "failed")
        ):
            continue
        rows.append(
            "decision:"
            + " ".join(decision_text.split())[:160]
            + (" | " + " ".join(why.split())[:220] if why else "")
        )
    return _nonempty_rows(rows)


def latest_step_open_blockers(
    events: list[dict[str, Any]],
    *,
    epic_id: str,
    step_id: str,
) -> list[str]:
    """Latest machine open-blocker set for this epic/step (cross-session)."""

    for event in reversed(events):
        if str(event.get("event") or "") != "step_open_blockers":
            continue
        if str(event.get("epic_id") or "") != epic_id:
            continue
        if str(event.get("step_id") or "") != step_id:
            continue
        return _nonempty_rows(event.get("blockers") or [])
    return []


def latest_gate_fail_blockers_for_step(
    events: list[dict[str, Any]],
    *,
    epic_id: str,
    step_id: str,
    phase: str | None = None,
) -> list[str]:
    """Latest accepted FAIL/BLOCKED blockers for this epic/step (cross-session)."""

    for event in reversed(events):
        if str(event.get("event") or "") != "verdict_recorded":
            continue
        if str(event.get("epic_id") or "") != epic_id:
            continue
        if str(event.get("step_id") or "") != step_id:
            continue
        if phase and str(event.get("phase") or "") != phase:
            continue
        verdict = str(event.get("verdict") or event.get("outcome") or "").upper()
        if verdict not in {"FAIL", "BLOCKED"}:
            continue
        rows = _nonempty_rows(event.get("blockers") or [])
        if rows:
            return rows
    return []


def collect_open_step_blockers(
    *,
    project: Path,
    role: str,
    epic_id: str,
    step_id: str,
    phase: str,
    events: list[dict[str, Any]],
    kind: str = "feature",
    extra: list[str] | None = None,
) -> list[str]:
    """Merge durable open blockers for same-step continue / post-limit restart."""

    merged: list[str] = []
    seen: set[str] = set()

    def _add(rows: list[str]) -> None:
        for row in rows:
            text = " ".join(str(row or "").split()).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            merged.append(text)

    _add(_nonempty_rows(extra or []))
    _add(latest_step_open_blockers(events, epic_id=epic_id, step_id=step_id))
    _add(
        latest_gate_fail_blockers_for_step(
            events, epic_id=epic_id, step_id=step_id, phase=phase
        )
    )
    if phase in {"IMPLEMENT", "TASK", "REFACTOR"}:
        _add(
            scrape_implement_open_blockers(
                project, role, epic_id, step_id, kind=kind
            )
        )
    return merged[:24]


def step_open_blockers_event(
    *,
    epic_id: str,
    step_id: str,
    phase: str,
    session_id: str,
    blockers: list[str],
    source: str,
) -> dict[str, Any]:
    return {
        "event": "step_open_blockers",
        "epic_id": epic_id,
        "step_id": step_id,
        "phase": phase,
        "session_id": session_id,
        "source": source,
        "blockers": _nonempty_rows(blockers),
    }


def render_open_blockers_block(blockers: list[str], *, gate_agent: str) -> str:
    rows = _nonempty_rows(blockers)
    if not rows:
        return (
            "OPEN BLOCKERS: (none recorded yet). If a check fails, WRITE the concrete "
            f"blocker into the phase artifact evidence/decisions AND fix it in this same "
            f"session, then spawn {gate_agent}."
        )
    lines = [
        "OPEN BLOCKERS (machine carry — write + fix in this same step life):",
        *[f"- {row}" for row in rows[:12]],
        f"next_action: fix EVERY open blocker above (including Environment bootstrap), "
        f"then spawn agent_type={gate_agent}. FORBIDDEN diary-only exit; FORBIDDEN ignore "
        "carried blockers after a limit restart.",
    ]
    return "\n".join(lines)


__all__ = [
    "collect_open_step_blockers",
    "latest_gate_fail_blockers_for_step",
    "latest_step_open_blockers",
    "render_open_blockers_block",
    "scrape_implement_open_blockers",
    "step_open_blockers_event",
]
