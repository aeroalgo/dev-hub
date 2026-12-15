from __future__ import annotations

import pytest
import yaml

from loop.kernel.implement_schema import (
    build_implement_identity,
    build_implement_seed_payload,
    validate_implement_artifact,
)


def _write(path, payload: dict[str, object]) -> None:
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def test_non_wire_app_step_does_not_require_wire_evidence(tmp_path) -> None:
    path = tmp_path / "s01.yaml"
    payload = build_implement_seed_payload(
        identity=build_implement_identity(role="app", epic_id="E1", step_id="s01"),
        decompose={"files": ["src/lib.rs"], "wire_complete_required": False},
    )
    payload["done"] = ["domain contract"]
    payload["checkpoints"] = [{"id": "cp1", "criterion": "contract", "status": "pending"}]
    _write(path, payload)

    assert "wire_complete" not in payload
    assert validate_implement_artifact(
        path,
        expected_step_id="s01",
        expected_plan_id="E1",
        require_wire_evidence=False,
    ).wire_complete is None


def test_wire_step_requires_non_empty_wire_evidence(tmp_path) -> None:
    path = tmp_path / "s01.yaml"
    payload = build_implement_seed_payload(
        identity=build_implement_identity(role="app", epic_id="E1", step_id="s01"),
        decompose={"files": ["src/lib.rs"], "wire_complete_required": True},
    )
    payload["done"] = ["wire contract"]
    payload["checkpoints"] = [{"id": "cp1", "criterion": "wire", "status": "pending"}]
    _write(path, payload)

    with pytest.raises(ValueError, match="wire_complete missing evidence"):
        validate_implement_artifact(
            path,
            expected_step_id="s01",
            expected_plan_id="E1",
            require_wire_evidence=True,
        )
