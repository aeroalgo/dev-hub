"""Fail-closed validation for runtime evidence referenced by workflow artifacts."""

from __future__ import annotations

import json
import hashlib
import os
import re
import shlex
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml


# Anchors (done_at / last_run_at) must equal evidence.timestamp.
# Tolerance is clock/ISO second rounding only — not a window to reuse stale runs.
RUNTIME_EVIDENCE_MAX_SKEW_SECONDS = 15

_RUNTIME_CLASSES = frozenset(
    {
        "behavior_smoke",
        "browser",
        "e2e",
        "live_smoke",
        "runtime",
        "wire_journey",
    }
)
_RUNTIME_COMMAND_MARKERS = (
    "browser",
    "curl",
    "compose_smoke",
    "docker compose",
    "live_smoke",
    "playwright",
    "run_browser_qa",
    "scripts/live_smoke.sh",
)
_RUNTIME_TEXT_MARKERS = ("browser", "http", "live", "runtime", "smoke", "wire")
_SYNTHETIC_MARKERS = (
    "mock_",
    "route.fulfill",
    "asgi",
    "in-process",
    "in process",
    "synthetic authorization",
)
_PATH_KEYS = ("evidence_file", "runtime_evidence_file", "trace_file")
_TIMESTAMP_KEYS = ("timestamp", "recorded_at", "finished_at")
_IMMUTABLE_EVIDENCE_DIR = "evidence"


@dataclass(frozen=True)
class EvidenceMaterialization:
    """Durable copy of one runtime capture and its byte-level identity."""

    path: str
    sha256: str
    timestamp: str | None


def evidence_scope_root(project: Path, role: str, epic_id: str) -> Path:
    """Return the only durable evidence directory accepted for an epic."""

    role_value = str(role or "").strip().lower()
    if not role_value or Path(role_value).name != role_value:
        raise ValueError(f"invalid evidence role: {role!r}")
    epic_value = str(epic_id or "").strip()
    if not epic_value or Path(epic_value).name != epic_value:
        raise ValueError(f"invalid evidence epic: {epic_id!r}")
    return project / "memory-bank" / role_value / "qa" / epic_value / _IMMUTABLE_EVIDENCE_DIR


def _sha256_bytes(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def file_sha256(path: Path) -> str | None:
    try:
        return _sha256_bytes(path.read_bytes())
    except (OSError, UnicodeError):
        return None


def _safe_slug(value: object, fallback: str = "capture") -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(value or "").strip()).strip("-._")
    return slug[:80] or fallback


def _relative_to_project(project: Path, path: Path) -> str:
    return path.resolve().relative_to(project.resolve()).as_posix()


def _normalized_text(value: object) -> str:
    return " ".join(str(value or "").replace("\n", " ").split()).strip().lower()


def _flatten_text(value: object) -> str:
    if isinstance(value, dict):
        return " ".join(_flatten_text(item) for item in value.values())
    if isinstance(value, list):
        return " ".join(_flatten_text(item) for item in value)
    return str(value or "")


def is_runtime_claim(value: object) -> bool:
    """Return whether an artifact claims a live/runtime/browser outcome."""

    if not isinstance(value, dict):
        text = _normalized_text(value)
        return "live" in text and any(marker in text for marker in _RUNTIME_TEXT_MARKERS)

    status = _normalized_text(value.get("status"))
    if status in {"skip", "skipped", "n/a", "not_run", "not applicable"}:
        return False
    claim_class = _normalized_text(value.get("class") or value.get("lane") or value.get("kind"))
    if claim_class in _RUNTIME_CLASSES:
        return True
    declared_evidence_file = any(
        isinstance(value.get(key), str) and value.get(key).strip()
        for key in _PATH_KEYS
    )
    if declared_evidence_file and requires_runtime_verification(
        value.get("verify") or value.get("command")
    ):
        return True
    text = _normalized_text(_flatten_text(value))
    if "mock_" in text and ("live" in text or "browser" in text or "http" in text):
        return True
    return "live" in text and any(marker in text for marker in _RUNTIME_TEXT_MARKERS)


def requires_runtime_verification(command: object) -> bool:
    """Identify verification commands whose result cannot be prose-only."""

    text = _normalized_text(command)
    return any(marker in text for marker in _RUNTIME_COMMAND_MARKERS)


def evidence_file_ref(value: object) -> str:
    if not isinstance(value, dict):
        return ""
    for key in _PATH_KEYS:
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def _resolve_evidence_file(project: Path, raw_path: str) -> Path | None:
    candidate_text = str(raw_path or "").strip()
    if not candidate_text:
        return None
    candidate = Path(candidate_text)
    if candidate.is_absolute():
        return None
    root = project.resolve()
    resolved = (project / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return None
    return resolved


def _load_mapping(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        try:
            payload = yaml.safe_load(raw)
        except yaml.YAMLError:
            return None
    return payload if isinstance(payload, dict) else None


def _timestamp(value: object) -> float | None:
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


def _first_timestamp(payload: dict[str, Any]) -> float | None:
    for key in _TIMESTAMP_KEYS:
        parsed = _timestamp(payload.get(key))
        if parsed is not None:
            return parsed
    return None


def _first_timestamp_value(payload: dict[str, Any]) -> str:
    for key in _TIMESTAMP_KEYS:
        raw = str(payload.get(key) or "").strip()
        if _timestamp(raw) is not None:
            return raw
    return ""


def materialize_runtime_evidence(
    project: Path,
    *,
    role: str,
    epic_id: str,
    reference: object,
    journey_id: object = "",
) -> EvidenceMaterialization:
    """Copy a capture into the epic-owned immutable evidence directory.

    The source may be a runner-owned mutable file.  The returned path is the
    durable audit reference; callers must persist both it and ``sha256`` in
    their phase artifact.  Existing scoped files are never copied again.
    """

    raw_path = str(reference or "").strip()
    source = _resolve_evidence_file(project, raw_path)
    if source is None:
        raise ValueError("runtime_evidence_path_invalid")
    if not source.is_file():
        raise ValueError("runtime_evidence_file_missing")

    try:
        raw = source.read_bytes()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"runtime_evidence_file_unreadable: {exc}") from exc
    digest = _sha256_bytes(raw)
    payload = _load_mapping(source)
    timestamp = _first_timestamp_value(payload) if payload is not None else ""
    root = evidence_scope_root(project, role, epic_id).resolve()
    try:
        scoped_source = source.resolve().relative_to(root)
    except ValueError:
        scoped_source = None

    if scoped_source is not None:
        return EvidenceMaterialization(
            path=_relative_to_project(project, source),
            sha256=digest,
            timestamp=timestamp or None,
        )

    suffix = source.suffix.lower() or ".bin"
    timestamp_slug = _safe_slug(timestamp.replace(":", "").replace("+00:00", "Z"), "capture")
    journey_slug = _safe_slug(journey_id, _safe_slug(payload.get("journey_id") if payload else "", source.stem))
    destination = root / f"{timestamp_slug}-{journey_slug}-{digest.removeprefix('sha256:')[:16]}{suffix}"
    root.mkdir(parents=True, exist_ok=True)
    if not destination.is_file():
        fd, temporary_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=root)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    return EvidenceMaterialization(
        path=_relative_to_project(project, destination),
        sha256=digest,
        timestamp=timestamp or None,
    )


def _observable(value: object) -> bool:
    if isinstance(value, dict):
        return any(_observable(item) for item in value.values())
    if isinstance(value, list):
        return bool(value) and any(_observable(item) for item in value)
    return bool(str(value or "").strip())


def _canonical_command_path(token: str, project: Path) -> str:
    """Canonicalize project-local path arguments without fuzzy matching."""

    value = str(token or "")
    if not value or value.startswith(("-", "$", "http://", "https://")):
        return value
    candidate = Path(value)
    root = project.resolve()
    if candidate.is_absolute():
        resolved = candidate.resolve(strict=False)
    elif value.startswith("./") or "/" in value or "\\" in value:
        resolved = (root / candidate).resolve(strict=False)
    else:
        return value
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return os.path.normpath(value)


def _canonical_command(command: object, project: Path) -> tuple[str, ...] | None:
    try:
        tokens = shlex.split(str(command or ""), posix=True)
    except ValueError:
        return None
    if not tokens:
        return None
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens.pop(0)
    if not tokens:
        return None
    canonical: list[str] = []
    shell_command_flags = {"-c", "-lc", "-ec", "--command"}
    for index, token in enumerate(tokens):
        if index and tokens[index - 1] in shell_command_flags:
            nested = _canonical_command(token, project)
            canonical.append(" ".join(nested) if nested else token)
        else:
            canonical.append(_canonical_command_path(token, project))
    return tuple(canonical)


def _commands_overlap(expected: str, actual: str, project: Path) -> bool:
    """Compare argv after canonicalizing project-local paths.

    Exact canonical argv equality accepts relative/absolute representations of
    the same project-local script while rejecting unrelated commands.
    """

    left = _canonical_command(expected, project)
    right = _canonical_command(actual, project)
    return bool(left and right and left == right)


def _validate_runtime_payload(
    payload: dict[str, Any],
    project: Path,
    *,
    expected_command: object = "",
    anchor: object = "",
    expected_epic_id: object = "",
    expected_journey_id: object = "",
) -> tuple[bool, str]:
    if not str(payload.get("schema") or "").strip():
        return False, "runtime_evidence_schema_missing"
    expected_epic = str(expected_epic_id or "").strip()
    if expected_epic and str(payload.get("epic_id") or "").strip() not in {"", expected_epic}:
        return False, "runtime_evidence_epic_mismatch"
    expected_journey = str(expected_journey_id or "").strip()
    if expected_journey and str(payload.get("journey_id") or "").strip() not in {"", expected_journey}:
        return False, "runtime_evidence_journey_mismatch"
    status = _normalized_text(payload.get("status"))
    if not status:
        return False, "runtime_evidence_status_missing"
    if status not in {"pass", "passed", "ok", "success"}:
        return False, "runtime_evidence_not_pass"
    if payload.get("live_evidence") is not True:
        return False, "runtime_evidence_not_live"
    evidence_type = _normalized_text(payload.get("evidence_type"))
    if not evidence_type or evidence_type.startswith("synthetic"):
        return False, "runtime_evidence_type_missing"
    if not any(marker in evidence_type for marker in ("runtime", "http", "browser", "trace", "e2e")):
        return False, "runtime_evidence_type_invalid"

    command = payload.get("command")
    if not isinstance(command, str) or not command.strip():
        return False, "runtime_evidence_command_missing"
    if expected_command and not _commands_overlap(str(expected_command), command, project):
        return False, "runtime_evidence_command_mismatch"

    timestamp = _first_timestamp(payload)
    if timestamp is None:
        return False, "runtime_evidence_timestamp_missing"
    exit_code = payload.get("exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool) or exit_code != 0:
        return False, "runtime_evidence_exit_code_failed"

    observable_keys = ("raw_http", "journeys", "checks", "artifacts", "observations", "responses")
    if not any(_observable(payload.get(key)) for key in observable_keys):
        return False, "runtime_evidence_observation_missing"

    anchor_timestamp = _timestamp(anchor)
    if anchor and anchor_timestamp is None:
        return False, "runtime_evidence_anchor_invalid"
    if anchor_timestamp is not None:
        skew = abs(timestamp - anchor_timestamp)
        if skew > RUNTIME_EVIDENCE_MAX_SKEW_SECONDS:
            return False, "runtime_evidence_anchor_mismatch"

    return True, "runtime_evidence_valid"


def _readiness_runner_command(expected_command: object, project: Path) -> bool:
    tokens = _canonical_command(expected_command, project)
    return bool(tokens and any(token.endswith("scripts/infra/packaging_readiness.py") for token in tokens))


def _validate_readiness_evidence(
    payload: dict[str, Any],
    project: Path,
    *,
    expected_command: object = "",
    anchor: object = "",
    expected_epic_id: object = "",
    expected_journey_id: object = "",
) -> tuple[bool, str]:
    if _normalized_text(payload.get("status")) not in {"pass", "passed", "ok", "success"}:
        return False, "readiness_evidence_not_pass"
    if expected_command and not _readiness_runner_command(expected_command, project):
        return False, "readiness_evidence_command_mismatch"
    required = payload.get("required_dimensions")
    dimensions = payload.get("dimensions")
    if not isinstance(required, list) or not required or not isinstance(dimensions, list):
        return False, "readiness_evidence_dimensions_invalid"
    required_names = [str(name).strip() for name in required]
    if not all(required_names) or len(set(required_names)) != len(required_names):
        return False, "readiness_evidence_dimensions_invalid"
    by_name: dict[str, dict[str, Any]] = {}
    for dimension in dimensions:
        if not isinstance(dimension, dict):
            return False, "readiness_evidence_dimensions_invalid"
        name = str(dimension.get("name") or "").strip()
        if not name or name in by_name:
            return False, "readiness_evidence_dimensions_invalid"
        by_name[name] = dimension
    if set(by_name) != set(required_names):
        return False, "readiness_evidence_dimensions_incomplete"
    if any(_normalized_text(dimension.get("status")) not in {"pass", "passed", "ok", "success"} for dimension in by_name.values()):
        return False, "readiness_evidence_dimension_not_pass"
    runtime = by_name.get("runtime")
    if not isinstance(runtime, dict) or _normalized_text(runtime.get("mode")) != "real":
        return False, "readiness_evidence_runtime_not_real"
    capture = runtime.get("live_runtime")
    if not isinstance(capture, dict):
        return False, "readiness_evidence_runtime_capture_missing"
    return _validate_runtime_payload(
        capture,
        project,
        anchor=anchor,
        expected_epic_id=expected_epic_id,
        expected_journey_id=expected_journey_id,
    )


def validate_runtime_evidence(
    project: Path,
    reference: object,
    *,
    expected_command: object = "",
    anchor: object = "",
    expected_sha256: object = "",
    immutable_root: Path | None = None,
    expected_epic_id: object = "",
    expected_journey_id: object = "",
) -> tuple[bool, str]:
    """Validate a typed runtime artifact.

    The validator intentionally does not infer live success from a prose field.
    A live claim needs a repository-local artifact with a successful command,
    timestamp, observable output, and no synthetic/mock markers.

    When ``anchor`` is set (queue ``done_at`` / ``last_run_at``), it must equal
    ``evidence.timestamp`` within ``RUNTIME_EVIDENCE_MAX_SKEW_SECONDS``. Agents
    copy the timestamp from the evidence file — they must not invent wall-clock
    anchors or reuse an old evidence timestamp after a new VERIFY run.
    """

    raw_path = str(reference or "").strip()
    if not raw_path:
        return False, "runtime_evidence_required"
    path = _resolve_evidence_file(project, raw_path)
    if path is None:
        return False, "runtime_evidence_path_invalid"
    if not path.is_file():
        return False, "runtime_evidence_file_missing"
    if immutable_root is not None:
        try:
            path.relative_to(immutable_root.resolve())
        except ValueError:
            return False, "runtime_evidence_not_immutable"
    declared_hash = str(expected_sha256 or "").strip()
    if immutable_root is not None and not declared_hash:
        return False, "runtime_evidence_hash_required"
    if declared_hash and declared_hash != file_sha256(path):
        return False, "runtime_evidence_hash_mismatch"
    payload = _load_mapping(path)
    if payload is None:
        return False, "runtime_evidence_file_invalid"

    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).lower()
    if any(marker in serialized for marker in _SYNTHETIC_MARKERS):
        return False, "runtime_evidence_synthetic"

    if payload.get("schema") == "readiness-evidence/v1":
        return _validate_readiness_evidence(
            payload,
            project,
            expected_command=expected_command,
            anchor=anchor,
            expected_epic_id=expected_epic_id,
            expected_journey_id=expected_journey_id,
        )
    return _validate_runtime_payload(
        payload,
        project,
        expected_command=expected_command,
        anchor=anchor,
        expected_epic_id=expected_epic_id,
        expected_journey_id=expected_journey_id,
    )


def runtime_evidence_timestamp(
    project: Path,
    reference: object,
    *,
    expected_command: object = "",
) -> tuple[str | None, str]:
    """Return the typed timestamp from a valid runtime artifact.

    This is used when a later VERIFY run rewrites the same declared artifact:
    the caller can move queue anchors to the new evidence timestamp while
    still rejecting invalid or older captures.
    """

    raw_path = str(reference or "").strip()
    path = _resolve_evidence_file(project, raw_path)
    if path is None:
        return None, "runtime_evidence_path_invalid"
    valid, reason = validate_runtime_evidence(
        project,
        raw_path,
        expected_command=expected_command,
    )
    if not valid:
        return None, reason
    payload = _load_mapping(path)
    if payload is None:
        return None, "runtime_evidence_file_invalid"
    timestamp = _first_timestamp_value(payload)
    if not timestamp:
        return None, "runtime_evidence_timestamp_missing"
    return timestamp, "runtime_evidence_valid"


def validate_runtime_artifact_path(
    project: Path,
    reference: object,
    *,
    expected_sha256: object = "",
    immutable_root: Path | None = None,
) -> tuple[bool, str]:
    """Validate a non-JSON browser artifact reference exists inside the project."""

    raw_path = str(reference or "").strip()
    path = _resolve_evidence_file(project, raw_path)
    if path is None:
        return False, "runtime_evidence_path_invalid"
    if not path.is_file():
        return False, "runtime_evidence_file_missing"
    if immutable_root is not None:
        try:
            path.relative_to(immutable_root.resolve())
        except ValueError:
            return False, "runtime_evidence_not_immutable"
    declared_hash = str(expected_sha256 or "").strip()
    if immutable_root is not None and not declared_hash:
        return False, "runtime_evidence_hash_required"
    if declared_hash and declared_hash != file_sha256(path):
        return False, "runtime_evidence_hash_mismatch"
    return True, "runtime_artifact_valid"


__all__ = [
    "RUNTIME_EVIDENCE_MAX_SKEW_SECONDS",
    "EvidenceMaterialization",
    "evidence_scope_root",
    "evidence_file_ref",
    "file_sha256",
    "is_runtime_claim",
    "materialize_runtime_evidence",
    "requires_runtime_verification",
    "runtime_evidence_timestamp",
    "validate_runtime_artifact_path",
    "validate_runtime_evidence",
]
