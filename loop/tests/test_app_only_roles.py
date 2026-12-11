from __future__ import annotations

import pytest

from loop.board_projection.config import BoardProjectionConfig
from loop.kernel.implement_schema import ImplementArtifact
from loop.kernel.index import SUPPORTED_ROLES, normalize_role
from loop.kernel.refactor_schema import RefactorArtifact
from loop.kernel.security_schema import SecurityArtifact


def test_runtime_role_registry_contains_only_app() -> None:
    assert SUPPORTED_ROLES == ("app",)
    assert normalize_role("APP") == "app"

    for role in ("back", "front", "integration"):
        with pytest.raises(ValueError, match="unsupported role"):
            normalize_role(role)


@pytest.mark.parametrize("role", ("back", "front", "integration"))
def test_execute_artifact_schemas_reject_legacy_roles(role: str) -> None:
    with pytest.raises(ValueError, match="unsupported implement role"):
        ImplementArtifact.model_validate(
            {
                "schema": "epic-implement/v1",
                "role": role,
                "step_id": "s01",
                "plan_id": "E1",
                "task_id": "E1",
                "title": "slice",
                "date": "2026-12-11",
                "status": "in_progress",
            }
        )
    with pytest.raises(ValueError, match="unsupported refactor role"):
        RefactorArtifact.model_validate(
            {
                "schema": "epic-refactor/v1",
                "role": role,
                "step_id": "r01",
                "plan_id": "E1",
                "task_id": "E1",
                "title": "slice",
                "date": "2026-12-11",
                "status": "in_progress",
                "behavior_freeze": "unchanged",
                "decompose_ref": "memory-bank/app/refactor/plan/E1/yaml/steps/r01.yaml",
            }
        )
    with pytest.raises(ValueError, match="unsupported security role"):
        SecurityArtifact.model_validate(
            {
                "schema": "epic-security/v1",
                "role": role,
                "step_id": "a01",
                "plan_id": "E1",
                "status": "in_progress",
            }
        )


def test_board_projection_defaults_to_app() -> None:
    config = BoardProjectionConfig()
    assert config.is_role_allowed("app")
    assert not config.is_role_allowed("back")
