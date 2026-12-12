from __future__ import annotations

import json
import time
from pathlib import Path

import yaml

from loop.kernel.cli import _bugfix_gate_paths, main
from loop.kernel.evidence import (
    evidence_scope_root,
    file_sha256,
    materialize_runtime_evidence,
    validate_runtime_evidence,
)
from loop.kernel.index import (
    bugfix_queue_coherence_state,
    bugfix_queue_intake,
    bugfix_queue_state,
    phase_artifacts,
    phase_payload,
    qa_pass_state,
    qa_verdict,
    sync_bugfix_queue_evidence,
)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _runtime_trace(
    *,
    command: str,
    timestamp: str = "2026-10-29T12:00:00Z",
    evidence_type: str = "runtime_http",
) -> dict[str, object]:
    return {
        "schema": "runtime-http-evidence/v1",
        "status": "pass",
        "live_evidence": True,
        "evidence_type": evidence_type,
        "timestamp": timestamp,
        "command": command,
        "exit_code": 0,
        "raw_http": {
            "service": {
                "headers": "HTTP/1.1 200 OK\n",
                "body": "{\"ok\":true}",
            }
        },
        "journeys": [{"name": "real HTTP journey", "status": "pass"}],
    }


def _app_pass_payload(*, lanes: list[dict[str, object]] | None = None) -> dict[str, object]:
    return {
        "schema": "app-qa/v1",
        "role": "app",
        "epic_id": "E1",
        "qa_result": "pass",
        "suite_scope": "app_lanes",
        "charter": {"surfaces_required": ["backend", "frontend_build", "wire_journey"]},
        "test_plan": {
            "catalog": ".cursor/templates/qa/test-catalog.yaml",
            "mode": "diff_aware",
            "selected": [{"id": "wire_journey", "status": "pass"}],
            "not_applicable": [],
            "not_run": [],
        },
        "coverage_map": [
            {
                "id": "AC-001",
                "kind": "AC",
                "scenario": "authenticated feature journey",
                "evidence": "docs/reports/wire.json",
                "status": "pass",
            }
        ],
        "lanes": lanes
        or [
            {
                "id": "backend",
                "required": True,
                "status": "pass",
                "command": "bin/pytest -q",
                "evidence": "backend passed",
            },
            {
                "id": "frontend_build",
                "required": True,
                "status": "pass",
                "command": "npm --prefix frontend run build",
                "evidence": "frontend passed",
            },
            {
                "id": "wire_journey",
                "required": True,
                "status": "pass",
                "command": "python3 scripts/run_browser_qa.py",
                "evidence_file": "docs/reports/wire.json",
            },
        ],
    }


def _queue(root: Path, *, item: str, verification: str, evidence_file: str = "") -> None:
    evidence_line = f"  evidence_file: {evidence_file}\n" if evidence_file else ""
    _write(
        root / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        f"""schema: epic-bugfix-queue/v1
epic_id: E1
verification:
  status: pass
  command: {verification!r}
  last_run_at: '2026-10-29T12:00:00Z'
  evidence: runtime command completed
{evidence_line}items:
  - id: BF-001
    status: done
    done_at: '2026-10-29T12:00:00Z'
    class: live_smoke
    title: real browser HTTP journey
    verify: timeout -k 10s 300s bash scripts/live_smoke.sh
    evidence: {item!r}
    evidence_file: {evidence_file!r}
""",
    )


def test_runtime_evidence_rejects_mock_trace_even_when_status_is_pass(tmp_path: Path) -> None:
    path = tmp_path / "trace.json"
    path.write_text(
        json.dumps(
            {
                **_runtime_trace(command="timeout bash scripts/live_smoke.sh"),
                "authorization_code": "mock_auth_code",
            }
        ),
        encoding="utf-8",
    )

    valid, reason = validate_runtime_evidence(
        tmp_path,
        "trace.json",
        expected_command="timeout bash scripts/live_smoke.sh",
        anchor="2026-10-29T12:00:00Z",
    )

    assert not valid
    assert reason == "runtime_evidence_synthetic"


def test_runtime_evidence_reports_missing_status_as_a_handoff_defect(tmp_path: Path) -> None:
    trace = _runtime_trace(command="timeout bash scripts/live_smoke.sh")
    trace.pop("status")
    _write(tmp_path / "trace.json", json.dumps(trace))

    valid, reason = validate_runtime_evidence(
        tmp_path,
        "trace.json",
        expected_command="timeout bash scripts/live_smoke.sh",
        anchor="2026-10-29T12:00:00Z",
    )

    assert not valid
    assert reason == "runtime_evidence_status_missing"


def test_bugfix_intake_rejects_live_done_item_without_runtime_file(tmp_path: Path) -> None:
    _queue(
        tmp_path,
        item="HTTP 302 was observed in a static report",
        verification="bin/pytest -q",
    )

    valid, reason = bugfix_queue_intake(tmp_path, "app", "E1")

    assert not valid
    assert reason == "runtime_evidence_required"


def test_bugfix_state_accepts_matching_real_runtime_evidence(tmp_path: Path) -> None:
    command = "timeout -k 10s 300s bash scripts/live_smoke.sh"
    _write(
        tmp_path / "docs/reports/live.json",
        json.dumps(_runtime_trace(command=command)),
    )
    _queue(
        tmp_path,
        item="real HTTP response and redirect captured",
        verification=f"EVIDENCE_FILE=docs/reports/live.json {command}",
        evidence_file="docs/reports/live.json",
    )

    synced, sync_reason = sync_bugfix_queue_evidence(tmp_path, "app", "E1")
    assert synced
    assert sync_reason == "bugfix_queue_evidence_materialized"
    valid, reason = bugfix_queue_state(tmp_path, "app", "E1")

    assert valid
    assert reason == "bugfix_queue_ready"
    gate_paths, report_ready = _bugfix_gate_paths(tmp_path, "app", "E1")
    assert not report_ready
    assert any("memory-bank/app/qa/E1/evidence/" in str(path) for path in gate_paths)


def test_bugfix_state_rejects_anchor_mismatch_runtime_evidence(tmp_path: Path) -> None:
    command = "timeout -k 10s 300s bash scripts/live_smoke.sh"
    _write(
        tmp_path / "docs/reports/live.json",
        json.dumps(_runtime_trace(command=command, timestamp="2026-10-29T10:00:00Z")),
    )
    _queue(
        tmp_path,
        item="real HTTP response captured earlier",
        verification=f"EVIDENCE_FILE=docs/reports/live.json {command}",
        evidence_file="docs/reports/live.json",
    )
    queue_path = tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml"
    queue_path.write_text(
        queue_path.read_text(encoding="utf-8").replace(
            "2026-10-29T12:00:00Z", "2026-10-29T12:30:00Z"
        ),
        encoding="utf-8",
    )

    valid, reason = bugfix_queue_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "runtime_evidence_not_immutable"
    synced, sync_reason = sync_bugfix_queue_evidence(tmp_path, "app", "E1")
    assert synced
    assert sync_reason == "bugfix_queue_evidence_materialized"
    valid, reason = bugfix_queue_state(tmp_path, "app", "E1")
    assert not valid
    assert reason == "runtime_evidence_anchor_mismatch"


def test_runtime_evidence_requires_anchor_within_fifteen_seconds(tmp_path: Path) -> None:
    command = "timeout -k 10s 300s bash scripts/live_smoke.sh"
    path = tmp_path / "docs/reports/live.json"
    _write(path, json.dumps(_runtime_trace(command=command, timestamp="2026-10-29T12:00:10Z")))

    ok_near, reason_near = validate_runtime_evidence(
        tmp_path,
        "docs/reports/live.json",
        expected_command=command,
        anchor="2026-10-29T12:00:00Z",
    )
    assert ok_near
    assert reason_near == "runtime_evidence_valid"

    _write(path, json.dumps(_runtime_trace(command=command, timestamp="2026-10-29T12:02:00Z")))
    ok_far, reason_far = validate_runtime_evidence(
        tmp_path,
        "docs/reports/live.json",
        expected_command=command,
        anchor="2026-10-29T12:00:00Z",
    )
    assert not ok_far
    assert reason_far == "runtime_evidence_anchor_mismatch"


def test_immutable_runtime_evidence_requires_declared_hash(tmp_path: Path) -> None:
    command = "timeout -k 10s 300s bash scripts/live_smoke.sh"
    source = tmp_path / "docs/reports/live.json"
    _write(source, json.dumps(_runtime_trace(command=command)))
    immutable = evidence_scope_root(tmp_path, "app", "E1")
    immutable.mkdir(parents=True)
    target = immutable / "capture.json"
    target.write_bytes(source.read_bytes())

    valid, reason = validate_runtime_evidence(
        tmp_path,
        "memory-bank/app/qa/E1/evidence/capture.json",
        expected_command=command,
        anchor="2026-10-29T12:00:00Z",
        immutable_root=immutable,
    )

    assert not valid
    assert reason == "runtime_evidence_hash_required"


def test_materialized_evidence_is_epic_scoped_and_immutable(tmp_path: Path) -> None:
    source = tmp_path / "runner/live.json"
    original = json.dumps(_runtime_trace(command="bash scripts/live_smoke.sh"))
    _write(source, original)

    first = materialize_runtime_evidence(
        tmp_path,
        role="app",
        epic_id="E1",
        reference="runner/live.json",
        journey_id="journey",
    )
    second = materialize_runtime_evidence(
        tmp_path,
        role="app",
        epic_id="E2",
        reference="runner/live.json",
        journey_id="journey",
    )
    assert first.path != second.path
    assert first.path.startswith("memory-bank/app/qa/E1/evidence/")
    assert second.path.startswith("memory-bank/app/qa/E2/evidence/")
    first_bytes = (tmp_path / first.path).read_bytes()

    _write(source, json.dumps(_runtime_trace(command="bash scripts/live_smoke.sh", timestamp="2026-10-29T12:05:00Z")))
    newer = materialize_runtime_evidence(
        tmp_path,
        role="app",
        epic_id="E1",
        reference="runner/live.json",
        journey_id="journey",
    )

    assert (tmp_path / first.path).read_bytes() == first_bytes
    assert newer.path != first.path
    assert file_sha256(tmp_path / first.path) == first.sha256


def test_tampered_immutable_evidence_is_rejected(tmp_path: Path) -> None:
    command = "bash scripts/live_smoke.sh"
    _write(tmp_path / "runner/live.json", json.dumps(_runtime_trace(command=command)))
    materialized = materialize_runtime_evidence(
        tmp_path,
        role="app",
        epic_id="E1",
        reference="runner/live.json",
        journey_id="journey",
    )
    _write(tmp_path / materialized.path, "tampered")

    valid, reason = validate_runtime_evidence(
        tmp_path,
        materialized.path,
        expected_command=command,
        anchor="2026-10-29T12:00:00Z",
        expected_sha256=materialized.sha256,
        immutable_root=evidence_scope_root(tmp_path, "app", "E1"),
    )

    assert not valid
    assert reason == "runtime_evidence_hash_mismatch"


def test_app_qa_rejects_explicit_full_suite_scope(tmp_path: Path) -> None:
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-app.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
suite_scope: full
""",
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "qa_suite_scope_app_lanes_required"


def test_app_qa_requires_suite_scope(tmp_path: Path) -> None:
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-app.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
""",
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "qa_suite_scope_app_lanes_required"


def test_phase_artifacts_prefers_newer_mtime_over_alphabet(tmp_path: Path) -> None:
    root = tmp_path / "memory-bank" / "app" / "qa" / "E1"
    root.mkdir(parents=True)
    older = root / "qa-20261118-zzz-pass.yaml"
    newer = root / "qa-20261118-aaa-fail.yaml"
    older.write_text("schema: app-qa/v1\nqa_result: pass\nsuite_scope: app_lanes\n", encoding="utf-8")
    time.sleep(0.02)
    newer.write_text("schema: app-qa/v1\nqa_result: fail\nsuite_scope: app_lanes\n", encoding="utf-8")

    artifacts = phase_artifacts(tmp_path, "app", "E1", "qa")

    assert [path.name for path in artifacts][-1] == newer.name
    assert qa_verdict(artifacts[-1]) == "fail"


def test_phase_artifacts_prefers_newer_mtime_over_alphabet_with_flat_path(tmp_path: Path) -> None:
    root = tmp_path / "memory-bank/app/qa/E1"
    root.mkdir(parents=True)
    older = root / "qa-20261118-zzz-pass.yaml"
    newer = root / "qa-20261118-aaa-fail.yaml"
    older.write_text("schema: app-qa/v1\nqa_result: pass\nsuite_scope: app_lanes\n", encoding="utf-8")
    time.sleep(0.02)
    newer.write_text("schema: app-qa/v1\nqa_result: fail\nsuite_scope: app_lanes\n", encoding="utf-8")

    artifacts = phase_artifacts(tmp_path, "app", "E1", "qa")

    assert [path.name for path in artifacts][-1] == newer.name
    assert qa_verdict(artifacts[-1]) == "fail"


def test_qa_verdict_rejects_legacy_top_level_result_fields(tmp_path: Path) -> None:
    path = tmp_path / "memory-bank/app/qa/E1/qa-legacy.yaml"
    _write(path, "schema: epic-qa/v1\nverdict: pass\n")

    assert qa_verdict(path) is None

    _write(path, "schema: epic-qa/v1\nstatus: pass\n")
    assert qa_verdict(path) is None


def test_app_qa_accepts_absorbed_live_smoke_na_on_pass(tmp_path: Path) -> None:
    _write(
        tmp_path / "docs/reports/wire.json",
        json.dumps(_runtime_trace(command="python3 scripts/run_browser_qa.py")),
    )
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-absorbed.yaml",
        """schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
suite_scope: app_lanes
charter:
  surfaces_required: [backend, frontend_build, wire_journey]
test_plan:
  catalog: .cursor/templates/qa/test-catalog.yaml
  mode: diff_aware
  selected:
    - id: wire_journey
      status: pass
  not_applicable:
    - id: browser_functional
      reason: absorbed_into_wire_journey
    - id: live_http_smoke
      reason: absorbed_into_wire_preflight
  not_run: []
coverage_map:
  - id: AC-001
    kind: AC
    scenario: authenticated feature journey
    evidence: docs/reports/wire.json
    status: pass
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: backend passed
  - id: frontend_build
    required: true
    status: pass
    command: npm --prefix frontend run build
    evidence: frontend passed
  - id: wire_journey
    required: true
    status: pass
    command: python3 scripts/run_browser_qa.py
    evidence_file: docs/reports/wire.json
browser:
  status: n/a
  notes: absorbed_into_wire_journey
live_smoke:
  status: n/a
  command: ""
  evidence_file: ""
  last_run_at: ""
  notes: absorbed_into_wire_preflight
""",
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert valid
    assert reason == "runtime_evidence_valid"


def test_app_qa_accepts_complete_readiness_bundle_with_real_runtime_capture(tmp_path: Path) -> None:
    command = "python3 scripts/infra/packaging_readiness.py --output docs/reports/readiness.json"
    runtime = _runtime_trace(command="bash scripts/infra/compose_smoke.sh")
    runtime["journey_id"] = "wire_journey"
    bundle = {
        "schema": "readiness-evidence/v1",
        "status": "pass",
        "required_dimensions": ["packaging", "runtime", "vault", "backup", "cicd"],
        "dimensions": [
            {"name": "packaging", "status": "pass", "mode": "real"},
            {"name": "runtime", "status": "pass", "mode": "real", "live_runtime": runtime},
            {"name": "vault", "status": "pass", "mode": "real"},
            {"name": "backup", "status": "pass", "mode": "real"},
            {"name": "cicd", "status": "pass", "mode": "real"},
        ],
    }
    _write(tmp_path / "docs/reports/readiness.json", json.dumps(bundle))
    payload = _app_pass_payload()
    lanes = payload["lanes"]
    assert isinstance(lanes, list)
    wire = next(lane for lane in lanes if lane["id"] == "wire_journey")
    wire["command"] = command
    wire["evidence_file"] = "docs/reports/readiness.json"
    wire["last_run_at"] = "2026-10-29T12:00:00Z"
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-readiness.yaml",
        yaml.safe_dump(payload, sort_keys=False),
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert valid
    assert reason == "runtime_evidence_valid"


def test_readiness_bundle_rejects_missing_real_runtime_capture(tmp_path: Path) -> None:
    bundle = {
        "schema": "readiness-evidence/v1",
        "status": "pass",
        "required_dimensions": ["runtime"],
        "dimensions": [{"name": "runtime", "status": "pass", "mode": "real"}],
    }
    _write(tmp_path / "docs/reports/readiness.json", json.dumps(bundle))

    valid, reason = validate_runtime_evidence(
        tmp_path,
        "docs/reports/readiness.json",
        expected_command="python3 scripts/infra/packaging_readiness.py",
    )

    assert not valid
    assert reason == "readiness_evidence_runtime_capture_missing"


def test_app_behavior_smoke_does_not_require_live_evidence(tmp_path: Path) -> None:
    payload = {
        "schema": "app-qa/v1",
        "role": "app",
        "epic_id": "E1",
        "qa_result": "pass",
        "suite_scope": "app_lanes",
        "charter": {"surfaces_required": ["backend", "behavior_smoke"]},
        "lanes": [
            {
                "id": "backend",
                "required": True,
                "status": "pass",
                "command": "bin/pytest backend/tests -q",
                "evidence": "exit 0",
            },
            {
                "id": "behavior_smoke",
                "required": True,
                "status": "pass",
                "command": "bin/pytest backend/tests/jobs/test_dashboard_aggregate.py -q",
                "evidence": "12 passed",
            },
        ],
    }
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261128-behavior.yaml",
        yaml.safe_dump(payload, sort_keys=False),
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert valid
    assert reason == "qa_runtime_evidence_not_declared"


def test_app_qa_rejects_live_smoke_fail_on_pass_verdict(tmp_path: Path) -> None:
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-smoke-fail.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
suite_scope: app_lanes
live_smoke:
  status: fail
  command: timeout -k 10s 300s bash scripts/live_smoke.sh
  evidence_file: ""
  notes: required smoke not closed
""",
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "qa_live_smoke_not_pass"


def test_app_qa_rejects_browser_fail_on_pass_verdict(tmp_path: Path) -> None:
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-browser-fail.yaml",
        """schema: app-qa/v1
role: app
qa_result: pass
suite_scope: app_lanes
browser:
  status: fail
  evidence_file: ""
  notes: required browser lane red
""",
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "qa_browser_not_pass"


def test_app_qa_rejects_required_wire_lane_failure(tmp_path: Path) -> None:
    lanes = _app_pass_payload()["lanes"]
    assert isinstance(lanes, list)
    lanes = [dict(lane) for lane in lanes if isinstance(lane, dict)]
    lanes[-1]["status"] = "fail"
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-wire-fail.yaml",
        yaml.safe_dump(_app_pass_payload(lanes=lanes), sort_keys=False),
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "qa_required_lane_not_pass"


def test_app_qa_rejects_runtime_lane_with_prose_only_evidence(tmp_path: Path) -> None:
    lanes = _app_pass_payload()["lanes"]
    assert isinstance(lanes, list)
    lanes = [dict(lane) for lane in lanes if isinstance(lane, dict)]
    wire_lane = next(lane for lane in lanes if lane["id"] == "wire_journey")
    wire_lane.pop("evidence_file", None)
    wire_lane["evidence"] = "authenticated journey passed"
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-wire-prose.yaml",
        yaml.safe_dump(_app_pass_payload(lanes=lanes), sort_keys=False),
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "runtime_evidence_required"


def test_app_qa_rejects_missing_required_lane(tmp_path: Path) -> None:
    lanes = _app_pass_payload()["lanes"]
    assert isinstance(lanes, list)
    lanes = [lane for lane in lanes if isinstance(lane, dict) and lane.get("id") != "wire_journey"]
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-wire-missing.yaml",
        yaml.safe_dump(_app_pass_payload(lanes=lanes), sort_keys=False),
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "qa_required_lane_missing"


def test_app_wire_lane_runtime_evidence_is_materialized_and_validated(tmp_path: Path) -> None:
    command = "python3 scripts/run_browser_qa.py"
    _write(
        tmp_path / "docs/reports/wire.json",
        json.dumps(_runtime_trace(command=command, evidence_type="runtime_browser")),
    )
    payload = _app_pass_payload()
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261118-wire.yaml",
        yaml.safe_dump(payload, sort_keys=False),
    )

    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert valid
    assert reason == "runtime_evidence_valid"
    saved = phase_payload(tmp_path / "memory-bank/app/qa/E1/qa-20261118-wire.yaml")
    assert saved is not None
    wire_lane = next(lane for lane in saved["lanes"] if lane["id"] == "wire_journey")
    assert wire_lane["evidence_file"].startswith("memory-bank/app/qa/E1/evidence/")
    assert wire_lane["evidence_sha256"].startswith("sha256:")


def test_check_bugfix_queue_is_read_only_and_sync_is_explicit(tmp_path: Path, capsys) -> None:
    command = "python3 scripts/run_browser_qa.py"
    old_path = "docs/reports/bugfix-browser.json"
    _write(
        tmp_path / old_path,
        json.dumps(
            _runtime_trace(
                command=command,
                timestamp="2026-10-29T12:05:00Z",
                evidence_type="runtime_browser",
            )
        ),
    )
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        f"""schema: epic-bugfix-queue/v1
epic_id: E1
role: app
verification:
  status: pass
  command: {command}
  last_run_at: '2026-10-29T12:00:00Z'
  evidence: targeted unit regression
  evidence_file: {old_path}
items:
  - id: BF-001
    status: done
    done_at: '2026-10-29T12:00:00Z'
    class: browser
    verify: {command!r}
    evidence_file: {old_path}
    evidence: browser regression captured
""",
    )
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-app.yaml",
        f"""schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
suite_scope: app_lanes
charter:
  surfaces_required: [backend, frontend_build, wire_journey]
test_plan:
  catalog: .cursor/templates/qa/test-catalog.yaml
  mode: diff_aware
  selected:
    - id: wire_journey
      status: pass
  not_applicable: []
  not_run: []
coverage_map:
  - id: AC-001
    kind: AC
    scenario: authenticated browser journey
    evidence: {old_path}
    status: pass
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: backend passed
  - id: frontend_build
    required: true
    status: pass
    command: npm --prefix frontend run build
    evidence: frontend passed
  - id: wire_journey
    required: true
    status: pass
    command: {command}
    evidence_file: {old_path}
browser:
  status: pass
  command: {command}
  evidence_file: {old_path}
  last_run_at: '2026-10-29T12:05:00Z'
  journeys:
    - name: login
      status: pass
""",
    )

    queue_path = tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml"
    before = queue_path.read_text(encoding="utf-8")
    queue_before, queue_before_reason = bugfix_queue_state(tmp_path, "app", "E1")
    rc = main(
        [
            "check-bugfix-queue",
            "--project",
            str(tmp_path),
            "--role",
            "app",
            "--epic",
            "E1",
            "--json",
        ]
    )
    output = json.loads(capsys.readouterr().out)
    queue_after, queue_after_reason = bugfix_queue_state(tmp_path, "app", "E1")
    valid, reason = qa_pass_state(tmp_path, "app", "E1")

    assert not queue_before
    assert queue_before_reason == "runtime_evidence_not_immutable"
    assert rc == 1
    assert output["reason"] == "runtime_evidence_not_immutable"
    assert "sync_reason" not in output
    assert queue_path.read_text(encoding="utf-8") == before
    assert not queue_after
    assert queue_after_reason == "runtime_evidence_not_immutable"

    rc = main(
        [
            "sync-bugfix-queue",
            "--project",
            str(tmp_path),
            "--role",
            "app",
            "--epic",
            "E1",
            "--json",
        ]
    )
    sync_output = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert sync_output["reason"] == "bugfix_queue_evidence_materialized"
    queue_after, queue_after_reason = bugfix_queue_state(tmp_path, "app", "E1")
    assert not queue_after
    assert queue_after_reason == "runtime_evidence_anchor_mismatch"
    valid, reason = qa_pass_state(tmp_path, "app", "E1")
    assert valid
    assert reason == "runtime_evidence_valid"


def test_compose_smoke_verification_uses_typed_timestamp_anchor(tmp_path: Path) -> None:
    command = "bash scripts/infra/compose_smoke.sh"
    evidence_path = "deploy/compose-smoke-evidence.json"
    _write(
        tmp_path / evidence_path,
        json.dumps(
            _runtime_trace(
                command=command,
                timestamp="2026-10-29T12:05:00Z",
            )
        ),
    )
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        f"""schema: epic-bugfix-queue/v1
epic_id: E1
verification:
  status: pass
  command: {command}
  last_run_at: '2026-10-29T12:00:00Z'
  evidence: compose smoke passed
  evidence_file: {evidence_path}
items:
  - id: BF-001
    status: done
    done_at: '2026-10-29T12:00:00Z'
    class: ac_gap
    verify: bin/pytest -q
    evidence: targeted regression passed
""",
    )

    synced, sync_reason = sync_bugfix_queue_evidence(tmp_path, "app", "E1")

    assert synced
    assert sync_reason == "bugfix_queue_evidence_materialized"
    payload = phase_payload(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml"
    )
    assert payload is not None
    assert payload["verification"]["last_run_at"] == "2026-10-29T12:00:00Z"
    assert payload["verification"]["evidence_file"].startswith(
        "memory-bank/app/qa/E1/evidence/"
    )
    assert bugfix_queue_state(tmp_path, "app", "E1") == (
        False,
        "runtime_evidence_anchor_mismatch",
    )
    payload["verification"]["last_run_at"] = "2026-10-29T12:05:00Z"
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        yaml.safe_dump(payload, sort_keys=False),
    )
    assert bugfix_queue_state(tmp_path, "app", "E1") == (True, "bugfix_queue_ready")


def test_qa_new_runtime_artifact_keeps_closed_bugfix_evidence_valid(tmp_path: Path) -> None:
    command = "python3 scripts/run_browser_qa.py"
    old_path = "docs/reports/bugfix-browser.json"
    new_path = "docs/reports/qa-browser-20261029T120500Z.json"
    _write(
        tmp_path / old_path,
        json.dumps(
            _runtime_trace(
                command=command,
                timestamp="2026-10-29T12:00:00Z",
                evidence_type="runtime_browser",
            )
        ),
    )
    _write(
        tmp_path / new_path,
        json.dumps(
            _runtime_trace(
                command=command,
                timestamp="2026-10-29T12:05:00Z",
                evidence_type="runtime_browser",
            )
        ),
    )
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        f"""schema: epic-bugfix-queue/v1
epic_id: E1
role: app
verification:
  status: pass
  command: bin/pytest -q
  last_run_at: '2026-10-29T12:00:00Z'
  evidence: targeted unit regression
items:
  - id: BF-001
    status: done
    done_at: '2026-10-29T12:00:00Z'
    class: browser
    verify: {command!r}
    evidence_file: {old_path}
    evidence: browser regression captured
""",
    )
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261029-app.yaml",
        f"""schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
suite_scope: app_lanes
charter:
  surfaces_required: [backend, frontend_build, wire_journey]
test_plan:
  catalog: .cursor/templates/qa/test-catalog.yaml
  mode: diff_aware
  selected:
    - id: wire_journey
      status: pass
  not_applicable: []
  not_run: []
coverage_map:
  - id: AC-001
    kind: AC
    scenario: authenticated browser journey
    evidence: {new_path}
    status: pass
lanes:
  - id: backend
    required: true
    status: pass
    command: bin/pytest -q
    evidence: backend passed
  - id: frontend_build
    required: true
    status: pass
    command: npm --prefix frontend run build
    evidence: frontend passed
  - id: wire_journey
    required: true
    status: pass
    command: {command}
    evidence_file: {new_path}
browser:
  status: pass
  command: {command}
  evidence_file: {new_path}
  last_run_at: '2026-10-29T12:05:00Z'
  journeys:
    - name: login
      status: pass
""",
    )

    synced, sync_reason = sync_bugfix_queue_evidence(tmp_path, "app", "E1")
    assert synced
    assert sync_reason == "bugfix_queue_evidence_materialized"
    queue_valid, queue_reason = bugfix_queue_state(tmp_path, "app", "E1")
    qa_valid, qa_reason = qa_pass_state(tmp_path, "app", "E1")

    assert queue_valid
    assert queue_reason == "bugfix_queue_ready"
    assert qa_valid
    assert qa_reason == "runtime_evidence_valid"


def test_bugfix_intake_rejects_verification_evidence_drift(tmp_path: Path) -> None:
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
role: app
current_id: BF-001
verification:
  status: blocked
  command: timeout -k 10s 300s .venv/bin/python scripts/run_browser_qa.py --smoke-only
  evidence: stale header still talks about login failure
  evidence_file: browser-artifacts/browser-evidence.json
items:
  - id: BF-001
    status: in_progress
    class: product_bugfix
    title: DocType controller missing
    verify: timeout -k 10s 300s .venv/bin/python scripts/run_browser_qa.py --smoke-only
    evidence: upload returns HTTP 500 ModuleNotFoundError for admission import controller
    evidence_file: browser-artifacts/browser-evidence.json
""",
    )

    valid, reason = bugfix_queue_intake(tmp_path, "app", "E1")

    assert not valid
    assert reason == "bugfix_queue_coherence_drift"


def test_bugfix_coherence_rejects_stale_report_class(tmp_path: Path) -> None:
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
epic_id: E1
role: app
current_id: BF-001
verification:
  status: blocked
  command: bin/pytest -q
  evidence: product controller registration is broken
items:
  - id: BF-001
    status: open
    class: product_bugfix
    title: DocType controller missing
    verify: bin/pytest -q
    evidence: product controller registration is broken
""",
    )
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-20261117.md",
        """# BUGFIX

## BF-001 — runtime activation remains blocked

- Class: `runtime_bootstrap_failed`
""",
    )

    valid, reason = bugfix_queue_coherence_state(tmp_path, "app", "E1")

    assert not valid
    assert reason == "bugfix_report_coherence_drift"


def test_sync_bugfix_queue_repairs_verification_evidence_drift(tmp_path: Path) -> None:
    queue_path = tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml"
    _write(
        queue_path,
        """schema: epic-bugfix-queue/v1
epic_id: E1
role: app
current_id: BF-001
verification:
  status: pass
  command: bin/pytest -q
  evidence: stale header login story
items:
  - id: BF-001
    status: in_progress
    class: product_bugfix
    title: DocType controller missing
    verify: bin/pytest -q
    evidence: product controller registration is broken
""",
    )

    synced, sync_reason = sync_bugfix_queue_evidence(tmp_path, "app", "E1")
    assert synced
    assert sync_reason == "bugfix_queue_evidence_materialized"
    payload = phase_payload(queue_path)
    assert payload is not None
    assert payload["verification"]["evidence"] == "product controller registration is broken"
    assert payload["verification"]["status"] == "blocked"
    assert bugfix_queue_coherence_state(tmp_path, "app", "E1") == (
        True,
        "bugfix_queue_coherence_ok",
    )
