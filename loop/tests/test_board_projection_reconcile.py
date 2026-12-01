from __future__ import annotations

from types import SimpleNamespace

from loop.board_projection.mapping import BoardEpicMap, EpicMapEntry, save_board_epic_map
from loop.board_projection.reconcile import inspect_board_drift, reconcile_board


def test_inspect_board_drift_detects_stale_phase(tmp_path):
    save_board_epic_map(
        BoardEpicMap(
            provider="plane",
            epics={"E1": EpicMapEntry(external_id="issue-1", last_phase="IMPLEMENT")},
        ),
        tmp_path / ".loop/board-epic-map.yaml",
    )
    cursor = SimpleNamespace(epic_id="E1", phase="QA", status=SimpleNamespace(value="active"))

    result = inspect_board_drift(tmp_path, cursor)

    assert not result["ok"]
    assert result["issues"][0]["expected_phase"] == "QA"
    assert result["issues"][0]["actual_phase"] == "IMPLEMENT"


def test_reconcile_board_is_idempotent_for_same_durable_phase(tmp_path, monkeypatch):
    calls = []

    def fake_project_after_transition(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            status="disabled",
            external_id=None,
            error=None,
            diagnostic_id=None,
        )

    monkeypatch.setattr(
        "loop.board_projection.reconcile.project_after_transition",
        fake_project_after_transition,
    )
    cursor = SimpleNamespace(
        epic_id="E1",
        role="back",
        kind="feature",
        phase="QA",
        status=SimpleNamespace(value="active"),
    )

    first = reconcile_board(tmp_path, cursor=cursor, epic_id="E1")
    second = reconcile_board(tmp_path, cursor=cursor, epic_id="E1")

    assert first["ok"] and second["ok"]
    assert len(calls) == 2
    assert [call["phase"] for call in calls] == ["QA", "QA"]
