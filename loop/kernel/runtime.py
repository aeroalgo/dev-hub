from __future__ import annotations

import codecs
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TextIO

from ..config import LoopSettings
from .model import RuntimeResult

_TOOL_PROGRESS_RE = re.compile(r'"type"\s*:\s*"(?:tool_use|tool_result)"')
_CODEX_PROGRESS_RE = re.compile(
    r'"item"\s*:\s*\{[^{}]*"type"\s*:\s*"'
    r"(?:command_execution|agent_message|file_change|collab_tool_call|mcp_tool_call|web_search)"
    r'"'
)
_COLLAB_TERMINAL_STATES = frozenset(
    {
        "completed",
        "failed",
        "errored",
        "error",
        "cancelled",
        "canceled",
        "closed",
        "stopped",
        "done",
        "success",
        "finished",
        "complete",
        "ok",
    }
)
_EXHAUSTED_RATE_LIMIT_RE = re.compile(
    r"(?i)(?:error_kind=[\"']retry_limit[\"'].*?http_status_code=429|"
    r"http_status_code=429.*?error_kind=[\"']retry_limit[\"']|429 Too Many Requests)"
)


def _progress_seen(tail: str, chunk: str, *, mode: str) -> tuple[bool, str]:
    """Detect externally observable provider progress across split JSON events.

    Reasoning chunks are deliberately excluded. A model can stream an unlimited
    planning monologue without reading, changing, or verifying anything; treating
    that as activity defeats the idle watchdog and leaves a BUGFIX session stuck.
    """
    if not chunk:
        return False, tail
    if mode == "stream_bytes":
        return True, tail
    combined = tail + chunk
    pattern = _CODEX_PROGRESS_RE if mode == "codex_json" else _TOOL_PROGRESS_RE
    found = any(match.end() > len(tail) for match in pattern.finditer(combined))
    return found, combined[-128:]


_INFLIGHT_TOOL_TYPES = frozenset({"command_execution", "mcp_tool_call"})


def _inflight_tool_state(
    text: str,
    pending: set[str],
) -> tuple[set[str], bool]:
    """Track in-flight Codex shell/MCP tools for idle-timeout suppression.

    Long ``make local.up`` / docker build / playwright install emit
    ``item.started`` once, then stay silent on the JSON stream while the
    process runs. Without this, stream_idle_timeout kills a healthy session.

    Wall-clock session timeout still bounds a hung command. Tool completion
    (or process exit) MUST clear pending so idle resumes.
    """
    before = set(pending)
    for raw_line in text.splitlines():
        try:
            payload = json.loads(raw_line)
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        item = payload.get("item")
        if not isinstance(item, dict):
            continue
        item_type = str(item.get("type") or "")
        if item_type not in _INFLIGHT_TOOL_TYPES:
            continue
        item_id = str(item.get("id") or "").strip()
        if not item_id:
            command = str(item.get("command") or item.get("cmd") or item.get("name") or "tool")
            item_id = f"{item_type}:{command[:120]}"
        event_type = str(payload.get("type") or "")
        status = str(item.get("status") or "").lower()
        completed = event_type == "item.completed" or status in _COLLAB_TERMINAL_STATES
        if event_type == "item.started" and not completed:
            pending.add(item_id)
        elif completed:
            pending.discard(item_id)
    cleared = bool(before) and not pending
    return pending, cleared


def _collaboration_state(
    text: str,
    pending: set[str],
 ) -> tuple[set[str], bool]:
    """Track native Codex children for idle-timeout suppression.

    Subagent completion / wait return MUST clear pending. Otherwise idle timeout
    is bypassed forever and the parent session never ends after the child finishes.

    Returns (pending, wave_completed). wave_completed is True when a
    wait/close cleared the last pending child in this batch.
    """
    wave_completed = False
    for raw_line in text.splitlines():
        try:
            payload = json.loads(raw_line)
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        item = payload.get("item")
        if not isinstance(item, dict) or item.get("type") != "collab_tool_call":
            continue
        tool = str(item.get("tool") or "").rsplit(".", 1)[-1]
        if tool not in {"spawn_agent", "wait", "close_agent"}:
            continue
        event_type = str(payload.get("type") or "")
        item_status = str(item.get("status") or "").lower()
        receiver_ids = {
            str(value).strip()
            for value in (item.get("receiver_thread_ids") or [])
            if str(value).strip()
        }
        states = item.get("agents_states")
        if not isinstance(states, dict):
            states = {}
        pending_before = set(pending)
        active: set[str] = set()
        for thread_id, state in states.items():
            thread = str(thread_id).strip()
            if not thread:
                continue
            status = str(state.get("status") or "").lower() if isinstance(state, dict) else ""
            if status in _COLLAB_TERMINAL_STATES:
                pending.discard(thread)
            elif status:
                # Unknown empty status must not keep the parent wait open forever.
                active.add(thread)
                pending.add(thread)
        started = event_type == "item.started" or (
            event_type != "item.completed" and item_status not in _COLLAB_TERMINAL_STATES
        )
        completed = event_type == "item.completed" or item_status in _COLLAB_TERMINAL_STATES
        if tool == "spawn_agent" and started and not completed:
            pending.update(receiver_ids)
        elif tool == "wait" and event_type == "item.started" and receiver_ids:
            pending.update(receiver_ids)
        elif completed and tool in {"wait", "close_agent"}:
            if tool == "wait" and not states:
                continue
            # Wait/close finished: drop receivers that are not still active.
            # spawn_agent completed alone must NOT clear — child may still be running.
            for thread in receiver_ids:
                if thread not in active:
                    pending.discard(thread)
            if not active:
                pending.difference_update(receiver_ids)
                if not receiver_ids and not states:
                    # Completed wait with no child ids → collaboration is done.
                    pending.clear()
        # Wave done when this wait/close drained the last pending child
        # (states may discard before the wait branch — compare to item start).
        if (
            completed
            and tool in {"wait", "close_agent"}
            and (pending_before or receiver_ids)
            and not pending
        ):
            wave_completed = True
    return pending, wave_completed


def _message_value(value: object) -> str | None:
    if isinstance(value, dict):
        if "message" in value:
            return _message_value(value["message"])
        if "error" in value:
            return _message_value(value["error"])
        return str(value)
    if isinstance(value, str):
        try:
            return _message_value(json.loads(value))
        except json.JSONDecodeError:
            return value
    return str(value) if value is not None else None


def _error_message(output: str) -> str | None:
    for line in reversed(output.splitlines()):
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or payload.get("type") not in {"error", "turn.failed"}:
            continue
        message = _message_value(payload.get("message") or payload.get("error"))
        if message:
            return message
    return None


class Runtime:
    name = "runtime"
    progress_mode = "stream_bytes"

    def __init__(
        self,
        settings: LoopSettings | None = None,
        *,
        progress: bool = True,
        progress_stream: TextIO | None = None,
    ) -> None:
        self.settings = settings
        self.progress = progress
        self.progress_stream = progress_stream or sys.stdout
        self._progress_buffer = ""

    def _progress_line(self, line: str) -> str | None:
        return None

    def _progress_finished(self, code: int) -> str | None:
        return None

    def _record_codex_file_changes(self, text: str) -> None:
        pass

    def _progress_started(self, project: Path, prompt: str) -> None:
        self._progress_buffer = ""

    def _watchdog_settings(self) -> tuple[float | None, float | None, float]:
        """Return heartbeat, idle and kill-grace settings."""
        settings = self.settings
        heartbeat = getattr(settings, "status_heartbeat", None) if settings else None
        idle = getattr(settings, "stream_idle_timeout", None) if settings else None
        kill_grace = float(getattr(settings, "session_kill_grace", 5) if settings else 5)
        return (
            float(heartbeat) if heartbeat is not None else None,
            float(idle) if idle is not None else None,
            max(0.0, kill_grace),
        )

    def _emit_progress(self, text: str, *, final: bool = False) -> None:
        self._progress_buffer += text
        lines = self._progress_buffer.split("\n")
        if final:
            self._progress_buffer = ""
        else:
            self._progress_buffer = lines.pop()
        for line in lines:
            rendered = self._progress_line(line.rstrip("\r"))
            if rendered and self.progress:
                print(rendered, file=self.progress_stream, flush=True)

    def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
        raise NotImplementedError

    def executable(self) -> str | None:
        raise NotImplementedError

    def unavailable_message(self) -> str:
        return f"runtime binary unavailable: {self.name}"

    def environment(self, project: Path) -> dict[str, str] | None:
        """Return process environment for one runtime invocation."""
        return None

    def run(self, prompt: str, *, model: str, project: Path, log_path: Path, timeout: int) -> RuntimeResult:
        binary = self.executable()
        if not binary:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            message = self.unavailable_message()
            log_path.write_text(f"RUNTIME_ERROR {message}\n", encoding="utf-8")
            return RuntimeResult(self.name, 127, log_path, message=message)
        command = self.command(prompt, model=model, project=project)
        self._progress_started(project, prompt)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        heartbeat_sec, idle_timeout, kill_grace = self._watchdog_settings()
        session_id = log_path.stem
        started = time.monotonic()
        last_activity = started
        last_heartbeat = started
        heartbeat_count = 0
        activity_tail = ""
        collaboration_buffer = ""
        collaboration_pending: set[str] = set()
        tool_pending: set[str] = set()
        last_activity_label = "starting"
        timed_out = False
        idle_timed_out = False
        provider_rate_limited = False
        rate_limit_tail = ""

        with log_path.open("w", encoding="utf-8") as log:
            effort = getattr(self, "effort", None)
            effort_part = f" effort={effort}" if effort else ""
            log.write(f"SESSION_START runtime={self.name} model={model}{effort_part}\n")
            log.flush()
            try:
                proc = subprocess.Popen(
                    command,
                    cwd=project,
                    env=self.environment(project),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    bufsize=0,
                    start_new_session=True,
                )
            except OSError as exc:
                message = f"could not start {self.name}: {exc}"
                log.write(f"RUNTIME_ERROR {message}\n")
                return RuntimeResult(self.name, 127, log_path, message=message)

            output_chunks: list[str] = []
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

            def emit(data: bytes = b"", *, final: bool = False) -> str:
                text = decoder.decode(data, final=final)
                if text:
                    output_chunks.append(text)
                    log.write(text)
                    log.flush()
                if text or final:
                    self._emit_progress(text, final=final)
                return text

            def terminate(sig: signal.Signals) -> None:
                try:
                    os.killpg(proc.pid, sig)
                except (OSError, ProcessLookupError):
                    try:
                        proc.send_signal(sig)
                    except OSError:
                        pass

            def stop_and_collect() -> None:
                try:
                    remaining, _ = proc.communicate(timeout=kill_grace)
                except subprocess.TimeoutExpired:
                    terminate(signal.SIGKILL)
                    remaining, _ = proc.communicate()
                if remaining:
                    emit(remaining)
                emit(final=True)

            def reap_session_tree() -> None:
                """Close the whole runtime process group after the session ends.

                Codex may leave nested hosts (code-mode-host / spawn_agent) that
                keep OmniRoute sockets open after the parent `codex exec` exits.
                Timeout paths already call stop_and_collect; success/interrupt
                must still reap leftovers so connections close with the session.
                """
                if proc.pid is None:
                    return
                if proc.poll() is None:
                    terminate(signal.SIGTERM)
                    try:
                        proc.wait(timeout=kill_grace)
                    except subprocess.TimeoutExpired:
                        terminate(signal.SIGKILL)
                        try:
                            proc.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            pass
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (OSError, ProcessLookupError):
                    return
                deadline = time.monotonic() + max(0.05, kill_grace)
                while time.monotonic() < deadline:
                    try:
                        os.killpg(proc.pid, 0)
                    except (OSError, ProcessLookupError):
                        log.write(f"SESSION_REAP session={session_id} status=cleaned\n")
                        log.flush()
                        return
                    time.sleep(0.05)
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                    log.write(f"SESSION_REAP session={session_id} status=force_killed\n")
                    log.flush()
                except (OSError, ProcessLookupError):
                    pass

            def write_heartbeat(now: float, *, state: str) -> None:
                nonlocal last_heartbeat, heartbeat_count
                if heartbeat_sec is None or now - last_heartbeat < heartbeat_sec:
                    return
                elapsed = now - started
                idle_for = now - last_activity
                heartbeat = (
                    f"SESSION_HEARTBEAT session={session_id} elapsed={elapsed:.1f}s "
                    f"idle_for={idle_for:.1f}s state={state} "
                    f"activity=\"{last_activity_label}\"\n"
                )
                log.write(heartbeat)
                log.flush()
                heartbeat_count += 1
                if self.progress:
                    print(
                        f"==> heartbeat: session={session_id} elapsed={elapsed:.1f}s "
                        f"idle_for={idle_for:.1f}s state={state} "
                        f"activity=\"{last_activity_label}\"",
                        file=self.progress_stream,
                        flush=True,
                    )
                last_heartbeat = now

            def abandon_stdout_wait(*, reason: str) -> None:
                """Leave the select loop after the child is done / killed.

                communicate() closes stdout but leaves it registered in the
                selector. Without unregister, the wait loop spins forever on an
                exited process (heartbeat state=exited, activity stuck).
                """
                nonlocal collaboration_pending, tool_pending
                collaboration_pending.clear()
                tool_pending.clear()
                for sel_key in list(selector.get_map().values()):
                    try:
                        selector.unregister(sel_key.fileobj)
                    except (KeyError, ValueError, OSError):
                        pass
                log.write(f"SESSION_WAIT_ABANDON session={session_id} reason={reason}\n")
                log.flush()

            selector = selectors.DefaultSelector()
            try:
                if proc.stdout is None:
                    raise RuntimeError("runtime stdout pipe was not created")
                selector.register(proc.stdout, selectors.EVENT_READ)
                deadline = started + max(1, timeout)
                while True:
                    now = time.monotonic()
                    remaining = deadline - now
                    if remaining <= 0:
                        timed_out = proc.poll() is None
                        if timed_out:
                            terminate(signal.SIGTERM)
                            stop_and_collect()
                        abandon_stdout_wait(reason="wall_timeout")
                        break
                    # Process already gone: do not keep "collaboration wait"
                    # alive — no further JSONL can clear pending.
                    if proc.poll() is not None and not selector.get_map():
                        break
                    if proc.poll() is not None and collaboration_pending:
                        collaboration_pending.clear()
                    if proc.poll() is not None and tool_pending:
                        tool_pending.clear()
                    poll_for = min(
                        remaining,
                        0.25,
                        heartbeat_sec or remaining,
                        idle_timeout or remaining,
                    )
                    try:
                        events = selector.select(max(0.01, poll_for))
                    except (ValueError, OSError):
                        # Closed/invalid fd left in selector after communicate().
                        abandon_stdout_wait(reason="selector_closed")
                        break
                    now = time.monotonic()
                    idle_suppressed = bool(
                        (collaboration_pending or tool_pending) and proc.poll() is None
                    )
                    if idle_suppressed:
                        # In-flight shell/MCP or native collab wait: keep idle
                        # clock frozen. Wall timeout still bounds a hung tool.
                        if tool_pending:
                            last_activity_label = (
                                "command_execution wait (idle suppressed)"
                            )
                        else:
                            last_activity_label = (
                                "native collaboration wait (idle suppressed)"
                            )
                        last_activity = now
                    write_heartbeat(now, state="running" if proc.poll() is None else "exited")
                    if (
                        idle_timeout is not None
                        and proc.poll() is None
                        and not collaboration_pending
                        and not tool_pending
                        and now - last_activity >= idle_timeout
                    ):
                        idle_timed_out = True
                        idle_for = now - last_activity
                        log.write(
                            f"SESSION_IDLE_TIMEOUT session={session_id} "
                            f"idle_timeout={idle_timeout:g}s idle_for={idle_for:.1f}s\n"
                        )
                        log.flush()
                        if self.progress:
                            print(
                                f"==> idle timeout: session={session_id} "
                                f"idle_for={idle_for:.1f}s limit={idle_timeout:g}s",
                                file=self.progress_stream,
                                flush=True,
                            )
                        terminate(signal.SIGTERM)
                        stop_and_collect()
                        abandon_stdout_wait(reason="idle_timeout")
                        break
                    # Exited process + drained/stuck selector → leave immediately.
                    if proc.poll() is not None and not events:
                        abandon_stdout_wait(reason="process_exited")
                        break
                    for key, _ in events:
                        data = os.read(key.fd, 65536)
                        if data:
                            text = emit(data)
                            rate_limit_tail = (rate_limit_tail + text)[-8192:]
                            now = time.monotonic()
                            if self.progress_mode == "codex_json":
                                collaboration_buffer += text
                                complete_lines = collaboration_buffer.split("\n")
                                collaboration_buffer = complete_lines.pop()
                                batch = "\n".join(complete_lines)
                                self._record_codex_file_changes(batch)
                                (
                                    collaboration_pending,
                                    collab_wave_done,
                                ) = _collaboration_state(
                                    batch,
                                    collaboration_pending,
                                )
                                tool_pending, tool_wave_done = _inflight_tool_state(
                                    batch,
                                    tool_pending,
                                )
                                collaboration_buffer = collaboration_buffer[-64_000:]
                                # Subagent wait/close cleared last pending child.
                                # Unlock idle (76397ab communicate semantics) so
                                # Codex keep-alive cannot hang the parent forever.
                                if collab_wave_done:
                                    last_activity = now
                                    last_activity_label = "collab_complete"
                                    log.write(
                                        f"SESSION_COLLAB_COMPLETE session={session_id} "
                                        "pending_cleared=1\n"
                                    )
                                    log.flush()
                                if tool_wave_done:
                                    last_activity = now
                                    last_activity_label = "command_complete"
                                    log.write(
                                        f"SESSION_TOOL_COMPLETE session={session_id} "
                                        "pending_cleared=1\n"
                                    )
                                    log.flush()
                            if _EXHAUSTED_RATE_LIMIT_RE.search(rate_limit_tail):
                                provider_rate_limited = True
                                log.write(
                                    f"SESSION_RATE_LIMIT session={session_id} http_status_code=429\n"
                                )
                                log.flush()
                                terminate(signal.SIGTERM)
                                stop_and_collect()
                                abandon_stdout_wait(reason="provider_rate_limited")
                                break
                            progressed, activity_tail = _progress_seen(
                                activity_tail, text, mode=self.progress_mode
                            )
                            if progressed:
                                last_activity = now
                                last_activity_label = (
                                    "output" if self.progress_mode == "stream_bytes" else self.progress_mode
                                )

                            def _kill_for_managed_gate() -> bool:
                                if not getattr(self, "_end_session_requested", False):
                                    return False
                                if proc.poll() is not None:
                                    abandon_stdout_wait(reason="managed_gate_already_exited")
                                    return True
                                log.write(
                                    f"SESSION_END_REQUESTED session={session_id} "
                                    "reason=managed_gate_committed\n"
                                )
                                log.flush()
                                if self.progress:
                                    print(
                                        f"==> session end requested: session={session_id} "
                                        "reason=managed_gate_committed",
                                        file=self.progress_stream,
                                        flush=True,
                                    )
                                terminate(signal.SIGTERM)
                                stop_and_collect()
                                abandon_stdout_wait(reason="managed_gate_committed")
                                return True

                            # Gate PASS / continue_session=False: end parent now
                            # (Codex often keeps the thread alive after wait returns).
                            if _kill_for_managed_gate():
                                break
                            continue
                        selector.unregister(key.fileobj)
                        emit(final=True)
                        if proc.poll() is not None:
                            break
                    else:
                        continue
                    if provider_rate_limited:
                        break
                    if proc.poll() is not None:
                        abandon_stdout_wait(reason="stdout_eof")
                        break
            except KeyboardInterrupt:
                terminate(signal.SIGTERM)
                stop_and_collect()
                log.write("SESSION_INTERRUPT\n")
                elapsed_sec = time.monotonic() - started
                log.write(f"SESSION_END exit_code=130 elapsed={elapsed_sec:.3f}s\n")
                return RuntimeResult(
                    self.name,
                    130,
                    log_path,
                    message="user interrupt",
                    interrupted=True,
                    elapsed_sec=elapsed_sec,
                    heartbeat_count=heartbeat_count,
                )
            except subprocess.TimeoutExpired:
                timed_out = True
                terminate(signal.SIGTERM)
                stop_and_collect()
            finally:
                reap_session_tree()
                selector.close()
                if proc.stdout is not None and not proc.stdout.closed:
                    proc.stdout.close()
            if timed_out:
                log.write(f"SESSION_TIMEOUT session={session_id} timeout={timeout:g}s\n")
                code = 124
            elif idle_timed_out:
                code = 124
            else:
                code = int(proc.returncode or 0)
            elapsed_sec = time.monotonic() - started
            log.write(f"SESSION_END session={session_id} exit_code={code} elapsed={elapsed_sec:.3f}s\n")
            log.flush()
            finished = self._progress_finished(code)
            if self.progress and finished:
                print(finished, file=self.progress_stream, flush=True)
        output = "".join(output_chunks)
        if timed_out:
            message = "session timeout"
        elif idle_timed_out:
            message = "stream idle timeout"
        elif provider_rate_limited:
            message = "provider rate limit detected (HTTP 429)"
        else:
            message = _error_message(output) if code else None
        return RuntimeResult(
            self.name,
            code,
            log_path,
            message=message,
            timed_out=timed_out,
            idle_timed_out=idle_timed_out,
            elapsed_sec=elapsed_sec,
            heartbeat_count=heartbeat_count,
        )


class ClaudeRuntime(Runtime):
    name = "claude"
    progress_mode = "tool_json"

    def executable(self) -> str | None:
        return (self.settings.claude_path if self.settings else None) or os.environ.get("CLAUDE_PATH") or shutil.which("claude")

    def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
        binary = self.executable() or "claude"
        command = [binary, "-p", prompt, "--output-format", "stream-json", "--verbose", "--add-dir", str(project)]
        if model:
            command.extend(["--model", model])
        return command


class CodexRuntime(Runtime):
    name = "codex"
    progress_mode = "codex_json"

    def __init__(
        self,
        settings: LoopSettings | None = None,
        *,
        progress: bool = True,
        progress_stream: TextIO | None = None,
        effort: str | None = None,
    ) -> None:
        super().__init__(settings, progress=progress, progress_stream=progress_stream)
        self.effort = effort
        self._progress_project = Path.cwd()
        self._collab_agents: dict[str, str] = {}
        self._implement_worker_threads: set[str] = set()
        self._denied_spawn_threads: set[str] = set()
        self._processed_verdicts: set[tuple[str, str]] = set()
        self._displayed_messages: set[str] = set()
        self._collab_lifecycle = None
        self._expected_subagent_type: str | None = None
        self._end_session_requested = False

    def _progress_started(self, project: Path, prompt: str) -> None:
        super()._progress_started(project, prompt)
        self._progress_project = project
        self._collab_agents: dict[str, str] = {}
        self._implement_worker_threads = set()
        self._denied_spawn_threads = set()
        self._processed_verdicts: set[tuple[str, str]] = set()
        self._displayed_messages: set[str] = set()
        self._expected_subagent_type = None
        self._end_session_requested = False
        try:
            from .engine import LoopEngine
            from .lifecycle import SubagentLifecycle
            from .store import LoopPaths

            self._collab_lifecycle = SubagentLifecycle(LoopPaths.for_project(project))
            cursor = self._collab_lifecycle.engine.store.read()
            if cursor is not None:
                self._expected_subagent_type = LoopEngine._required_gate_agent(cursor.phase)
        except Exception:
            self._collab_lifecycle = None

    def _progress_finished(self, code: int) -> str:
        return f"  {'✓' if code == 0 else '✗'} codex session finished (exit={code})"

    def _record_codex_file_changes(self, text: str) -> None:
        """Record native Codex edits when project hooks are unavailable.

        Codex's JSONL stream is the only reliable write surface when a project
        carries an unsupported Windows reparse point instead of `.codex` hooks.
        This observer records the already-applied paths; it does not decide the
        scope or change lifecycle state. The normal pre-finish scope gate remains
        the sole enforcer.
        """
        if self._collab_lifecycle is None:
            return
        cursor = self._collab_lifecycle.engine.store.read()
        if cursor is None:
            return
        for raw_line in text.splitlines():
            try:
                payload = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            item = payload.get("item") if isinstance(payload, dict) else None
            if not isinstance(item, dict) or item.get("type") != "file_change":
                continue
            for change in item.get("changes") or []:
                path = change.get("path") if isinstance(change, dict) else None
                if not isinstance(path, str) or not path.strip():
                    continue
                self._collab_lifecycle.engine.boundary.change(
                    {
                        "tool_name": "edit",
                        "file_path": path,
                        "cwd": str(self._progress_project),
                        "session_id": cursor.session_id,
                        "agent_invocation_id": "codex-native-runtime",
                    },
                    cursor,
                    stage="post",
                )

    @staticmethod
    def _compact(value: object, limit: int = 240) -> str:
        text = " ".join(str(value or "").split())
        if len(text) <= limit:
            return text
        return f"{text[: limit - 1]}…"

    @classmethod
    def _command_kind(cls, command: str) -> str:
        normalized = command.strip().lower()
        if any(token in normalized for token in ("apply_patch", " > ", " >> ", "tee ", "mkdir ", "touch ", "rm ", "mv ", "cp ")):
            return "write"
        first = normalized.split(maxsplit=1)[0] if normalized else "bash"
        if first in {"cat", "head", "tail", "sed", "awk", "rg", "grep", "find", "ls", "pwd", "readlink", "stat", "file", "du", "wc"}:
            return "read"
        return "bash"

    @classmethod
    def _item_message(cls, item: dict[str, object]) -> str | None:
        for key in ("text", "message", "summary", "content"):
            value = item.get(key)
            message = cls._display_message(value)
            if message:
                return message
        return None

    @classmethod
    def _display_message(cls, value: object, limit: int = 4000) -> str | None:
        if isinstance(value, dict):
            value = value.get("text") or value.get("message") or value.get("content")
        text = str(value or "").strip()
        if not text:
            return None
        if len(text) > limit:
            text = text[: limit - 1] + "…"
        if "```" in text:
            return text
        return cls._compact(text, limit=limit)

    @staticmethod
    def _collaboration_tool(item: dict[str, object]) -> str:
        raw = str(item.get("tool") or "").strip()
        return raw.rsplit(".", 1)[-1] or "unknown"

    def _live_expected_subagent_type(self) -> str | None:
        """Resolve the managed child expected by the live cursor.

        QA changes its child contract after ``verify-qa`` PASS: the next child
        is ``context-sync`` even though the runtime session started with
        ``verify-qa`` as its gate. Native Codex collaboration events do not
        always carry the child type, so the current cursor is the authoritative
        discriminator.
        """
        expected = self._expected_subagent_type
        lifecycle = self._collab_lifecycle
        if lifecycle is None:
            return expected
        cursor = lifecycle.engine.store.read()
        if cursor is None:
            return expected
        if cursor.phase == "QA" and lifecycle.engine.qa_context_sync_pending(cursor):
            return "context-sync"
        from .recovery import resolve_recovery_route

        recovery_route = resolve_recovery_route(lifecycle.engine, cursor)
        if recovery_route is not None:
            return recovery_route.agent_id
        from .engine import LoopEngine

        return LoopEngine._required_gate_agent(cursor.phase) or expected

    def _collaboration_label(self, item: dict[str, object]) -> str:
        from .verdict import MANAGED_SUBAGENTS, normalize_agent_id

        for key in ("agent_type", "subagent_type", "agent_name", "name"):
            value = str(item.get(key) or "").strip()
            if value:
                normalized = normalize_agent_id(value)
                return normalized if normalized in MANAGED_SUBAGENTS else value
        prompt = str(item.get("prompt") or "")
        match = re.search(r"(?i)\bagent_type\s*[:=]\s*([a-z0-9_-]+)\b", prompt)
        if match:
            normalized = normalize_agent_id(match.group(1))
            return normalized
        return "unknown"

    def _guard_native_spawn(self, item: dict[str, object], label: str) -> str | None:
        """Apply the same managed-child gate to native collaboration spawns.

        ``PreToolUse``/``SubagentStart`` hooks do not reliably see Codex's
        native collaboration MCP calls.  Without this boundary the parent can
        spawn context-sync after a rejected QA verdict and only discover the
        mistake after spending another full child session.  The live cursor is
        authoritative; a denied spawn is returned as an in-session correction
        so the parent can immediately call the required worker.
        """

        from .engine import TransitionError

        if self._collab_lifecycle is None:
            return None
        try:
            self._collab_lifecycle.guard_native_spawn(label, str(item.get("prompt") or ""))
            # Native Codex collaboration does not emit the regular
            # SubagentStart hook.  Run the same machine-owned start path here:
            # besides the child guard it flushes IMPLEMENT evidence before a
            # verifier can observe it.  Without this, a stale agent-written
            # ``completed`` artifact reaches the verifier and its valid PASS
            # is rejected by the boundary as non-machine-owned.
            self._collab_lifecycle.start_context(
                {
                    "cwd": str(self._progress_project),
                    "agent_type": label,
                    "prompt": str(item.get("prompt") or ""),
                }
            )
        except TransitionError as exc:
            if str(exc).startswith("qa_product_failure_required:"):
                return (
                    f"  ! PRE_KERNEL_CORRECTION {exc}; child was NOT accepted by the loop. "
                    "Do not spawn or retry a child. Update the current QA artifact to "
                    "qa_result=fail, create the concrete open bugfix queue, then call "
                    "finish --step QA once to route BUGFIX."
                )
            return self._denied_spawn_correction(str(exc))
        return None

    def _recovery_expected_and_blockers(self) -> tuple[str, list[str]]:
        """Resolve the live recovery worker and accepted FAIL blockers for corrections."""

        lifecycle = self._collab_lifecycle
        if lifecycle is None:
            return "", []
        cursor = lifecycle.engine.store.read()
        if cursor is None:
            return "", []
        from .recovery import resolve_recovery_route

        expected = lifecycle.engine._required_gate_agent(cursor.phase) or ""
        route = resolve_recovery_route(lifecycle.engine, cursor)
        if route is not None and route.agent_id:
            expected = route.agent_id
        else:
            required = lifecycle._required_recovery_agent(cursor)
            if required is not None and required[0]:
                expected = required[0]
        blockers: list[str] = []
        failure = lifecycle.engine.latest_gate_failure(cursor)
        if failure is not None and not (route and route.event_name == "repair_recorded"):
            blockers = [
                str(row).strip()
                for row in (failure.get("blockers") or [])
                if str(row).strip()
            ]
        return expected, blockers

    def _denied_spawn_correction(self, denial_message: str) -> str:
        from .repair_policy import denied_spawn_pre_kernel_correction
        from .verdict import MANAGED_SUBAGENTS

        expected, blockers = self._recovery_expected_and_blockers()
        match = re.search(r"expected agent_type=([a-z0-9_-]+)", denial_message)
        if match and match.group(1) in MANAGED_SUBAGENTS:
            expected = match.group(1)
        if not expected:
            return (
                f"  ! PRE_KERNEL_CORRECTION {denial_message}; no live gate identity is available. "
                "Cannot choose an agent_type without the kernel route."
            )
        return denied_spawn_pre_kernel_correction(
            denial_message=denial_message,
            expected_agent=expected,
            blockers=blockers,
        )

    @classmethod
    def _child_message(cls, state: dict[str, object]) -> str | None:
        for key in ("message", "output", "result", "last_message"):
            message = cls._display_message(state.get(key))
            if message:
                return message
        return None

    def _child_verdict(self, thread_id: str, agent_id: str, message: str) -> str | None:
        if self._collab_lifecycle is None:
            return None
        if thread_id in self._implement_worker_threads:
            return None
        from .verdict import MANAGED_SUBAGENTS, extract_json_fence, normalize_agent_id

        payload, _ = extract_json_fence(message)
        normalized_agent = normalize_agent_id(agent_id)
        if isinstance(payload, dict):
            resolved_agent = normalize_agent_id(str(payload.get("agent_id") or ""))
            if resolved_agent in MANAGED_SUBAGENTS:
                agent_id = resolved_agent
                normalized_agent = resolved_agent
        if (
            not isinstance(payload, dict)
            and normalized_agent not in MANAGED_SUBAGENTS
        ):
            return None
        key = (thread_id, message)
        if key in self._processed_verdicts:
            return None
        if thread_id in self._denied_spawn_threads:
            self._processed_verdicts.add(key)
            return self._denied_spawn_correction("managed child result discarded: spawn was denied")
        # Fail-closed for native Codex: a denied verifier can still finish. Never
        # accept verify-* / wrong-agent fences while recovery requires gate-repair.
        expected, blockers = self._recovery_expected_and_blockers()
        if expected == "gate-repair" and normalized_agent != "gate-repair":
            self._processed_verdicts.add(key)
            return self._denied_spawn_correction(
                "managed child result discarded: "
                f"expected agent_type=gate-repair, received={normalized_agent}; "
                "accepted product gate failure must be repaired before verifier re-run"
            )
        if expected.startswith("verify-") and normalized_agent not in {
            expected,
            "unknown",
            "",
        }:
            if normalized_agent.startswith("verify-") and normalized_agent != expected:
                self._processed_verdicts.add(key)
                return self._denied_spawn_correction(
                    "managed child result discarded: "
                    f"expected agent_type={expected}, received={normalized_agent}"
                )
        self._processed_verdicts.add(key)
        try:
            action = self._collab_lifecycle.stop(
                {
                    "cwd": str(self._progress_project),
                    "agent_type": agent_id,
                    "last_assistant_message": message,
                }
            )
        except Exception as exc:
            return (
                f"    verdict REJECTED (hook): {exc} — "
                "child PASS/FAIL JSON was NOT accepted; DECOMPOSE/phase is NOT done; "
                "fix artifacts and re-spawn the gate. FORBIDDEN claim Готово/OK after this line."
            )
        if action.transition:
            transition = action.transition
            metadata = transition.get("metadata", {}) if isinstance(transition.get("metadata"), dict) else {}
            event = str(transition.get("event") or "")
            verdict = str(metadata.get("verdict") or "")
            reason = str(transition.get("reason") or "")
            terminal_stop = event == "halt"
            # After a committed terminal gate, end the parent session. The
            # verify-decompose PASS is the complete DECOMPOSE gate.
            if (terminal_stop and not action.continue_session) or (
                transition.get("changed")
                and not action.continue_session
                and (
                    event in {"verdict_accepted", "finish", "qa_failed", "context_sync_completed"}
                    or verdict == "PASS"
                    or reason.endswith(":PASS")
                )
                and not metadata.get("context_sync_required")
                and not metadata.get("session_keep_alive")
            ):
                self._end_session_requested = True
            if event == "halt":
                return (
                    f"    gate {agent_id} handoff REJECTED → cursor HALTED ({reason}). "
                    "NOT ACCEPTED. FORBIDDEN: claim PASS/Готово/фаза завершена. NEED_HUMAN / resume required; "
                    "the product step was not restarted."
                )
            if metadata.get("repair_status"):
                return (
                    f"    repair {agent_id}={metadata['repair_status']} -> "
                    f"{transition.get('phase')}/{transition.get('step_id')}; re-verify required"
                )
            if event == "inventory_recorded":
                return (
                    f"    inventory {agent_id} ok={metadata.get('ok')} "
                    f"items={metadata.get('item_count')} -> "
                    f"{transition.get('phase')}/{transition.get('step_id')}"
                )
            verdict_label = verdict or event
            cursor = self._collab_lifecycle.engine.store.read()
            if verdict_label in {"FAIL", "BLOCKED"} and cursor is not None:
                from .cli import _gate_recovery_prompt

                return _gate_recovery_prompt(cursor, self._collab_lifecycle.engine)
            suffix = (
                ""
                if verdict_label == "PASS" or event == "qa_failed"
                else "; repair required before finish"
            )
            return (
                f"    verdict {agent_id}={verdict_label} -> "
                f"{transition.get('phase')}/{transition.get('step_id')}{suffix}"
            )
        reason = str(action.reason or "")
        diagnostic_codes = {str(code) for code in action.diagnostic_codes}
        pre_kernel_correction = ""
        if action.correction is not None:
            pre_kernel_correction = (
                " PRE_KERNEL_CORRECTION="
                + json.dumps(action.correction, ensure_ascii=False, sort_keys=True)
            )
        terminal_stop = reason.startswith("NEED_HUMAN:")
        if terminal_stop:
            self._end_session_requested = True
        if "qa_gate_repair_required" in diagnostic_codes:
            # Keep the parent alive. Ending the session here forces
            # managed_gate_committed → runtime_exit → a full QA attempt restart.
            # Boundary model: repair handoff mismatch in-session, then re-verify.
            return (
                f"    QA gate-repair required ({reason}). PASS was NOT accepted; "
                "spawn ONLY agent_type=gate-repair for the concrete QA handoff/evidence "
                "mismatch, wait for a kernel-accepted repair_recorded, then re-run "
                f"verify-qa. Do NOT finish and do NOT restart QA product work."
                f"{pre_kernel_correction}"
            )
        if "qa_product_failure_required" in diagnostic_codes:
            return (
                f"    QA product failure ({reason}). PASS was NOT accepted; "
                "write qa_result=fail plus an open bugfix queue and finish QA → BUGFIX. "
                f"Do not gate-repair or re-run verify-qa for this result.{pre_kernel_correction}"
            )
        if not action.ok:
            if terminal_stop:
                return (
                    f"    gate {agent_id} handoff REJECTED → cursor HALTED ({reason}). "
                    "NOT ACCEPTED. FORBIDDEN: claim PASS/Готово/фаза завершена. NEED_HUMAN / resume required; "
                    "the product step was not restarted."
                )
            tree_invalid = "decompose_tree" in reason or "invalid decompose tree" in reason
            if tree_invalid:
                fix_hint = (
                    " Fix yaml/steps (tdd/verify must be lists; YAML must parse), then re-spawn verify-decompose."
                )
            else:
                fix_hint = " Respawn the same agent with exact GATE_IDENTITY."
            return (
                f"    gate {agent_id} handoff REJECTED ({reason}). "
                "NOT ACCEPTED — child JSON is not machine state; phase did NOT advance. "
                f"FORBIDDEN: claim OK/PASS/Готово/фаза завершена after this line.{fix_hint}"
                f"{pre_kernel_correction}"
            )
        return f"    verdict {agent_id}: {action.reason}{pre_kernel_correction}"

    def _collaboration_progress(self, item: dict[str, object]) -> str:
        tool = self._collaboration_tool(item)
        label = self._collaboration_label(item)
        thread_ids = [str(value) for value in item.get("receiver_thread_ids") or [] if str(value).strip()]
        if tool == "spawn_agent":
            if self._collab_lifecycle and self._collab_lifecycle.is_implement_worker(
                label, str(item.get("prompt") or "")
            ):
                label = "worker"
            denied = self._guard_native_spawn(item, label)
            if denied is not None:
                self._denied_spawn_threads.update(thread_ids)
                return denied
            if label == "unknown":
                label = self._live_expected_subagent_type() or label
            for thread_id in thread_ids:
                self._collab_agents[thread_id] = label
                if label == "worker":
                    self._implement_worker_threads.add(thread_id)
            suffix = f" ids={','.join(thread_ids)}" if thread_ids else ""
            return f"  → subagent spawn type={label}{suffix}"
        if tool == "wait":
            return f"  → subagent wait children={len(thread_ids)}"
        return f"  → subagent {tool}"

    def _resolve_collab_child_label(
        self,
        item: dict[str, object],
        thread_id: str,
        raw_state: dict[str, object],
        message: str | None,
    ) -> str:
        """Prefer spawn prompt / fence agent_id over phase-gate default (verify-qa)."""
        from .verdict import MANAGED_SUBAGENTS, extract_json_fence, normalize_agent_id

        label = self._collab_agents.get(thread_id) or ""
        if thread_id in self._implement_worker_threads:
            return "worker"
        if not label or label == "unknown":
            label = self._collaboration_label(item)
        if (not label or label == "unknown") and isinstance(raw_state, dict):
            label = self._collaboration_label(raw_state)
        if message:
            payload, _ = extract_json_fence(message)
            if isinstance(payload, dict):
                resolved = normalize_agent_id(str(payload.get("agent_id") or ""))
                if resolved in MANAGED_SUBAGENTS:
                    label = resolved
        if not label or label == "unknown":
            live_expected = self._live_expected_subagent_type()
            if live_expected:
                label = live_expected
        if label and label != "unknown":
            self._collab_agents[thread_id] = label
        return label or "unknown"

    def _completed_collaboration_progress(self, item: dict[str, object]) -> str:
        tool = self._collaboration_tool(item)
        states = item.get("agents_states")
        if not isinstance(states, dict) or not states:
            return f"  ← subagent {tool} completed (child output pending)"
        # Codex often returns spawn started with empty receiver ids; register on complete.
        if tool == "spawn_agent":
            spawn_label = self._collaboration_label(item)
            if self._collab_lifecycle and self._collab_lifecycle.is_implement_worker(
                spawn_label, str(item.get("prompt") or "")
            ):
                spawn_label = "worker"
            denied = self._guard_native_spawn(item, spawn_label)
            if denied is not None:
                self._denied_spawn_threads.update(str(key) for key in states)
                return denied
            if spawn_label == "unknown":
                spawn_label = self._live_expected_subagent_type() or spawn_label
            for raw_thread_id in states:
                thread_id = str(raw_thread_id).strip()
                if thread_id and spawn_label and spawn_label != "unknown":
                    self._collab_agents.setdefault(thread_id, spawn_label)
                    if spawn_label == "worker":
                        self._implement_worker_threads.add(thread_id)
        lines: list[str] = []
        for raw_thread_id, raw_state in states.items():
            thread_id = str(raw_thread_id)
            if not isinstance(raw_state, dict):
                continue
            status = str(raw_state.get("status") or "unknown")
            message = self._child_message(raw_state)
            label = self._resolve_collab_child_label(item, thread_id, raw_state, message)
            lines.append(f"  ← subagent {label} id={thread_id} status={status}")
            if message:
                message_key = self._compact(message, limit=4000)
                if message_key not in self._displayed_messages:
                    self._displayed_messages.add(message_key)
                    lines.append("    " + message.replace("\n", "\n    "))
                verdict = self._child_verdict(thread_id, label, message)
                if verdict:
                    lines.append(verdict)
            if status.lower() in {"completed", "failed", "error", "closed"}:
                self._collab_agents.pop(thread_id, None)
        return "\n".join(lines) if lines else f"  ← subagent {tool} completed"

    def _progress_line(self, line: str) -> str | None:
        raw = line.strip()
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            if raw.startswith("SESSION_"):
                return None
            return f"  │ {self._compact(raw)}"
        if not isinstance(payload, dict):
            return None

        event_type = str(payload.get("type") or "")
        if event_type in {"error", "turn.failed"}:
            message = _message_value(payload.get("message") or payload.get("error"))
            return f"  ! {self._compact(message)}" if message else None

        item = payload.get("item")
        if not isinstance(item, dict):
            return None
        item_type = str(item.get("type") or "")
        if item_type == "command_execution":
            command = self._compact(item.get("command") or item.get("cmd") or "command")
            kind = self._command_kind(command)
            if event_type == "item.started":
                return f"  • {kind:<5} {command}"
            if event_type == "item.completed":
                exit_code = item.get("exit_code")
                status = "✓" if exit_code in (None, 0) and str(item.get("status") or "") not in {"failed", "error"} else "✗"
                suffix = f" (exit={exit_code})" if exit_code is not None else ""
                return f"  {status} {kind:<5} finished{suffix}"
            return None
        if item_type == "collab_tool_call":
            tool = self._collaboration_tool(item)
            status = str(item.get("status") or "")
            if event_type == "item.started":
                return self._collaboration_progress(item)
            if event_type == "item.completed" or status in {"completed", "failed"}:
                if event_type == "item.completed":
                    return self._completed_collaboration_progress(item)
                marker = "✓" if status != "failed" else "✗"
                return f"  {marker} subagent {tool}"
            return f"  • subagent {tool}"
        if event_type == "item.started" and item_type == "reasoning":
            return "  … reasoning"
        if event_type == "item.completed" and item_type in {"agent_message", "reasoning"}:
            message = self._item_message(item)
            if message:
                message_key = self._compact(message, limit=4000)
                if message_key in self._displayed_messages:
                    return None
                self._displayed_messages.add(message_key)
                prefix = "  │" if item_type == "agent_message" else "  …"
                formatted_message = message.replace("\n", "\n  │ ")
                return f"{prefix} {formatted_message}"
        if event_type == "item.completed" and item_type == "error":
            message = self._item_message(item)
            return f"  ! {message}" if message else None
        return None

    def _omniroute_wrapper(self) -> str | None:
        configured = (self.settings.codex_omniroute_wrapper if self.settings else None) or os.environ.get(
            "CODEX_OMNIROUTE_WRAPPER"
        )
        if configured:
            candidate = Path(os.path.expanduser(configured))
        else:
            hub_root = os.environ.get("DEV_HUB")
            candidate = (
                Path(hub_root) / "codex" / "bin" / "codex-omniroute.sh"
                if hub_root
                else Path(__file__).resolve().parents[2] / "codex" / "bin" / "codex-omniroute.sh"
            )
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None

    def executable(self) -> str | None:
        explicit = (self.settings.codex_bin if self.settings else None) or os.environ.get("CODEX_BIN")
        if explicit:
            return explicit
        use_omniroute = self.settings.codex_use_omniroute if self.settings else os.environ.get("CODEX_USE_OMNIROUTE", "1") == "1"
        if use_omniroute:
            wrapper = self._omniroute_wrapper()
            if wrapper:
                return wrapper
            return None
        return shutil.which("codex")

    def unavailable_message(self) -> str:
        use_omniroute = self.settings.codex_use_omniroute if self.settings else os.environ.get("CODEX_USE_OMNIROUTE", "1") == "1"
        if use_omniroute:
            return (
                "OmniRoute is enabled but codex/bin/codex-omniroute.sh is unavailable; "
                "check DEV_HUB or set CODEX_USE_OMNIROUTE=0 for native Codex"
            )
        return "runtime binary unavailable: codex"

    def environment(self, project: Path) -> dict[str, str]:
        """Use canonical generated roles when a project cannot expose `.codex`.

        Managed roles are generated from the dev-hub manifest.  A Windows
        reparse-point copied into a project cannot be read by native Codex, so
        letting Codex discover roles from that project makes every gate spawn
        fail.  Pointing CODEX_HOME at the canonical generated surface keeps
        role discovery source -> manifest -> runtime-sync and never mutates the
        project's link.
        """
        hub_root = Path(os.environ.get("DEV_HUB") or Path(__file__).resolve().parents[2])
        agent_home = hub_root / ".codex"
        environment = os.environ.copy()
        if (agent_home / "agents").is_dir():
            environment["CODEX_HOME"] = str(agent_home)
        return environment

    def command(self, prompt: str, *, model: str, project: Path) -> list[str]:
        binary = self.executable() or "codex"
        # -c MUST come before the `exec` subcommand. A trailing
        # `-c model_reasoning_effort=…` after `exec` makes Codex 0.15x fall
        # back to the openai provider (wss/https api.openai.com → 401).
        command = [binary]
        if self.effort:
            command.extend(["-c", f'model_reasoning_effort="{self.effort}"'])
        command.extend(
            [
                "exec",
                "--json",
                "--dangerously-bypass-approvals-and-sandbox",
                "--dangerously-bypass-hook-trust",
                "--cd",
                str(project),
            ]
        )
        if model:
            command.extend(["--model", model])
        command.append(prompt)
        return command


def runtime_for(
    name: str,
    *,
    settings: LoopSettings | None = None,
    progress: bool = True,
    progress_stream: TextIO | None = None,
    effort: str | None = None,
) -> Runtime:
    value = str(name or "claude").lower()
    if value == "claude":
        return ClaudeRuntime(settings, progress=progress, progress_stream=progress_stream)
    if value == "codex":
        return CodexRuntime(settings, progress=progress, progress_stream=progress_stream, effort=effort)
    raise ValueError(f"unsupported runtime: {name!r}")
