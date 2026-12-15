from __future__ import annotations

from pathlib import Path

import pytest

from loop.kernel.index import Queue, Step, _browser_command_flags, _validate_browser_verify_scope


def _queue() -> Queue:
    return Queue(
        path=Path("memory-bank/app/plan/T-A19/yaml/decompose-index.yaml"),
        role="app",
        epic_id="T-A19-elms-prometey-preflight-inventory-linkage",
        steps=(Step("s03", "pending", "approval", "s03.yaml"),),
    )


def test_browser_scope_rejects_foreign_epic_before_implement() -> None:
    command = (
        "timeout 300s python3 scripts/run_browser_qa.py "
        "--epic T-A14-elms-admin-org-view-all --journey admin-org-view"
    )

    with pytest.raises(ValueError, match="targets T-A14.*current epic is T-A19"):
        _browser_command_flags(command, queue=_queue(), shard=Path("s03.yaml"))


def test_browser_scope_requires_explicit_epic_and_journey() -> None:
    with pytest.raises(ValueError, match="without --epic"):
        _browser_command_flags(
            "python3 scripts/run_browser_qa.py --journey prometey-inventory",
            queue=_queue(),
            shard=Path("s03.yaml"),
        )

    with pytest.raises(ValueError, match="must select exactly one --journey"):
        _browser_command_flags(
            "python3 scripts/run_browser_qa.py --epic T-A19-elms-prometey-preflight-inventory-linkage",
            queue=_queue(),
            shard=Path("s03.yaml"),
        )


def test_browser_scope_accepts_current_epic_and_rejects_unowned_runner_file() -> None:
    command = (
        "python3 scripts/run_browser_qa.py "
        "--epic T-A19-elms-prometey-preflight-inventory-linkage --journey prometey-inventory"
    )
    assert _browser_command_flags(command, queue=_queue(), shard=Path("s03.yaml")) == (
        "T-A19-elms-prometey-preflight-inventory-linkage",
        "prometey-inventory",
    )
    with pytest.raises(ValueError, match="does not include scripts/run_browser_qa.py"):
        _validate_browser_verify_scope(
            [command],
            queue=_queue(),
            shard=Path("s03.yaml"),
            files=["elms/elms/tests/test_prometey_approval.py"],
            browser_scope={
                "epic_id": "T-A19-elms-prometey-preflight-inventory-linkage",
                "journey": "prometey-inventory",
            },
        )
