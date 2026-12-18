from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loop.kernel.engine import LoopEngine
from loop.kernel.lifecycle import load_payload, paths_from_payload
from loop.kernel.recovery import resolve_recovery_route
from loop_guard import continue_event, hooks_enabled


def main() -> None:
    if not hooks_enabled():
        return
    payload = load_payload()
    engine = LoopEngine(paths_from_payload(payload))
    cursor = engine.store.read()
    session_id = os.environ.get("LOOP_SESSION_ID")
    if (
        cursor is None
        or cursor.status.value != "active"
        or not session_id
        or cursor.session_id != session_id
        or not engine._required_gate_agent(cursor.phase)
    ):
        continue_event()
        return
    route = resolve_recovery_route(engine, cursor)
    if route:
        action = f"Continue in the same session: {route.reason}. Next required agent: {route.agent_id}."
    elif cursor.phase == "QA" and engine.qa_context_sync_pending(cursor):
        action = "Continue in the same session: run context-sync to complete the accepted QA gate."
    elif cursor.phase == "QA" and engine.latest_gate_failure(cursor):
        action = "Continue in the same session: complete the QA failure artifact and bugfix queue, then route to BUGFIX."
    else:
        action = "Continue working and run the required verifier; only its accepted result can advance the step."
    print(json.dumps({"decision": "block", "reason": action}, ensure_ascii=False))


if __name__ == "__main__":
    main()
