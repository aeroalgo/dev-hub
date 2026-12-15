from pathlib import Path

import pytest

from loop.kernel.checklist import ChecklistError, checklist_prompt_block, checklist_reference


_EMPTY_FROZEN_DIGEST = "sha256:52b2b596ed2d8ab73105f62af09a44d29e6303ba8e19e97ebac4ad4e649b3332"


def _write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _qa_body(*, digest: str = _EMPTY_FROZEN_DIGEST, packs: bool = True) -> str:
    body = f"""schema: app-qa/v1
role: app
epic_id: E1
qa_result: pass
checklist_sha256: {digest}
ac_plus: []
ac_minus: []
section_011: []
prior_blockers: []
lanes: []
"""
    if packs:
        body += """test_plan: {selected: [], not_applicable: [], not_run: []}
coverage_map: []
review: {status: skip}
test_audit: {status: skip}
browser: {status: n/a}
retro: {status: done}
"""
    return body


def test_qa_checklist_requires_source_and_parseable_yaml(tmp_path: Path) -> None:
    with pytest.raises(ChecklistError, match="source missing"):
        checklist_reference(tmp_path, role="app", epic_id="E1", step_id="QA", agent_id="verify-qa")

    path = tmp_path / "memory-bank/app/qa/E1/qa-run.yaml"
    _write(path, "not: [valid\n")
    with pytest.raises(ChecklistError, match="not parseable"):
        checklist_reference(tmp_path, role="app", epic_id="E1", step_id="QA", agent_id="verify-qa")


def test_qa_checklist_rejects_digest_mismatch_and_missing_evidence_pack(tmp_path: Path) -> None:
    path = tmp_path / "memory-bank/app/qa/E1/qa-run.yaml"
    _write(path, _qa_body(digest="sha256:wrong"))
    with pytest.raises(ChecklistError, match="checklist_sha256 mismatch"):
        checklist_reference(tmp_path, role="app", epic_id="E1", step_id="QA", agent_id="verify-qa")

    _write(path, _qa_body(packs=False))
    with pytest.raises(ChecklistError, match="evidence pack missing"):
        checklist_reference(tmp_path, role="app", epic_id="E1", step_id="QA", agent_id="verify-qa")


def test_qa_prompt_reference_contains_no_packed_acceptance_text(tmp_path: Path) -> None:
    path = tmp_path / "memory-bank/app/qa/E1/qa-run.yaml"
    _write(path, _qa_body())

    block = checklist_prompt_block(tmp_path, role="app", epic_id="E1", step_id="QA", agent_id="verify-qa")

    assert "CHECKLIST_REF id=qa:app:E1:qa-run.yaml" in block
    assert _EMPTY_FROZEN_DIGEST in block
    assert "ac_plus" not in block
