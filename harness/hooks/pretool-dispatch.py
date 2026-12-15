from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loop_guard import active_context_write_denied, allow, hooks_enabled
from loop.kernel.boundary import BoundaryService, is_read_payload, is_write_payload, provider_from_payload, render_read
from loop.kernel.engine import TransitionError
from loop.kernel.lifecycle import SubagentLifecycle
from loop.kernel.store import CursorStore, LoopPaths


def _paths(payload: dict[str, object]) -> LoopPaths:
    return LoopPaths.for_project(payload.get("cwd") or payload.get("project"))


def _cursor(paths: LoopPaths):
    return CursorStore(paths).read()


def _tool_name(payload: dict[str, object]) -> str:
    tool_input = payload.get("tool_input")
    nested = tool_input if isinstance(tool_input, dict) else {}
    return str(
        payload.get("tool_name")
        or payload.get("tool")
        or payload.get("name")
        or nested.get("tool_name")
        or nested.get("tool")
        or ""
    ).strip().lower()


def _is_spawn_tool(payload: dict[str, object]) -> bool:
    name = _tool_name(payload)
    return name in {"spawn_agent", "task", "agent"} or "spawn" in name


def main() -> None:
    if not hooks_enabled():
        return
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError, ValueError):
        print('{"permission":"deny","reason":"invalid_hook_payload"}')
        return
    if not isinstance(payload, dict):
        print('{"permission":"deny","reason":"invalid_hook_payload"}')
        return
    if active_context_write_denied(payload):
        print('{"permission":"deny","reason":"activeContext_owned_by_loop"}')
        return
    try:
        paths = _paths(payload)
        cursor = _cursor(paths)
        if cursor is not None and _is_spawn_tool(payload):
            spawn_payload = dict(payload)
            tool_input = payload.get("tool_input")
            if isinstance(tool_input, dict):
                spawn_payload = {**spawn_payload, **tool_input}
            try:
                SubagentLifecycle(paths).start_context(spawn_payload)
            except TransitionError as exc:
                print(
                    json.dumps(
                        {
                            "permission": "deny",
                            "reason": str(exc),
                            "hookSpecificOutput": {
                                "hookEventName": "PreToolUse",
                                "permissionDecision": "deny",
                                "permissionDecisionReason": str(exc),
                            },
                        },
                        ensure_ascii=False,
                    )
                )
                return
        if cursor is not None and is_read_payload(payload):
            decision = BoundaryService(paths).read(payload, cursor)
            if not decision.allowed:
                print(json.dumps(render_read(decision, provider_from_payload(payload)), ensure_ascii=False))
                return
        elif cursor is not None and is_write_payload(payload):
            result = BoundaryService(paths).change(payload, cursor, stage="pre")
            if not result["ok"]:
                print(json.dumps({"permission": "deny", "reason": result["reason"], "paths": result["rejected"]}, ensure_ascii=False))
                return
    except Exception as exc:
        print(json.dumps({"permission": "deny", "reason": "boundary_error", "message": str(exc)}, ensure_ascii=False))
        return
    allow()


if __name__ == "__main__":
    main()
