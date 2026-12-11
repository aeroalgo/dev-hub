from __future__ import annotations

from pathlib import Path

from loop.kernel.reference_integrity import inspect_reference_integrity


def _write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_reference_checker_accepts_current_qa_queue_and_sync_refs(tmp_path: Path) -> None:
    _write(tmp_path / "docs/reports/live.json", "{}")
    _write(tmp_path / ".cursor/templates/qa/test-catalog.yaml", "schema: qa-test-catalog/v1\n")
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261127-run.yaml",
        """schema: epic-qa/v1
qa_result: pass
test_plan:
  catalog: .cursor/templates/qa/test-catalog.yaml
browser:
  status: pass
  evidence_file: docs/reports/live.json
""",
    )
    _write(
        tmp_path / "memory-bank/app/bugfix/E1/bugfix-queue.yaml",
        """schema: epic-bugfix-queue/v1
items:
  - id: BF-1
    status: done
    evidence_file: docs/reports/live.json
""",
    )
    _write(
        tmp_path / "memory-bank/app/context-sync/E1/sync-20261127.md",
        """# Context sync
**QA evidence:** `memory-bank/app/qa/E1/qa-20261127-run.yaml`
""",
    )

    result = inspect_reference_integrity(tmp_path, "app", "E1")

    assert result["ok"]
    assert result["issues"] == []


def test_reference_checker_reports_dangling_typed_refs(tmp_path: Path) -> None:
    _write(
        tmp_path / "memory-bank/app/qa/E1/qa-20261127-run.yaml",
        """schema: epic-qa/v1
qa_result: pass
browser:
  status: pass
  evidence_file: browser-artifacts/missing.json
""",
    )
    _write(
        tmp_path / "memory-bank/app/context-sync/E1/sync-20261127.md",
        """# Context sync
**QA evidence:** `memory-bank/app/qa/E1/missing.yaml`
""",
    )

    result = inspect_reference_integrity(tmp_path, "app", "E1")

    assert not result["ok"]
    assert {issue["reference"] for issue in result["issues"]} == {
        "browser-artifacts/missing.json",
        "memory-bank/app/qa/E1/missing.yaml",
    }
