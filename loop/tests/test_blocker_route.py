from __future__ import annotations

from pathlib import Path

from loop.kernel.blocker_route import (
    BlockerRouteClass,
    classify_blocker_row,
    classify_blocker_rows,
    expand_paths,
    render_blocker_route_block,
)


def test_doctype_init_is_scope_expand_dependency(tmp_path: Path) -> None:
    project = tmp_path
    (project / "elms/elms/lms/doctype/elms_scorm_package_version").mkdir(parents=True)
    (project / "elms/elms/lms/api").mkdir(parents=True)
    (project / "elms/elms/lms/api/scorm_preview.py").write_text("x\n", encoding="utf-8")
    allow = ["elms/elms/lms/api/scorm_preview.py"]
    row = (
        "doctype_registration_package_version | "
        "elms/elms/lms/doctype/elms_scorm_package_version/__init__.py | "
        "Add the missing DocType package initializer"
    )
    # Without shared doctype tree in allowlist → need_human; with sibling doctype touch → expand
    routed = classify_blocker_row(row, project=project, allowlist=allow)
    assert routed.route == BlockerRouteClass.NEED_HUMAN

    allow2 = [
        "elms/elms/lms/api/scorm_preview.py",
        "elms/elms/lms/doctype/elms_scorm_package_version/elms_scorm_package_version.json",
    ]
    routed2 = classify_blocker_row(row, project=project, allowlist=allow2)
    assert routed2.route == BlockerRouteClass.SCOPE_EXPAND
    assert routed2.path.endswith("__init__.py")
    assert routed2.dependency_of is not None


def test_docker_tls_is_runtime_not_scope_expand(tmp_path: Path) -> None:
    row = (
        "browser_gate | scripts/run_browser_qa.py | "
        "blocked — Docker backend failed TLS timeout pulling image"
    )
    routed = classify_blocker_row(
        row,
        project=tmp_path,
        allowlist=["scripts/run_browser_qa.py"],
    )
    assert routed.route == BlockerRouteClass.RUNTIME


def test_scope_expand_cap_overflow_becomes_need_human(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    allow = ["pkg/a.py"]
    (pkg / "a.py").write_text("x\n", encoding="utf-8")
    rows = [
        f"b{i} | pkg/dep{i}.py | add dependency file"
        for i in range(7)
    ]
    for i in range(7):
        (pkg / f"dep{i}.py").write_text("x\n", encoding="utf-8")
    routed = classify_blocker_rows(rows, project=tmp_path, allowlist=allow)
    assert len(expand_paths(routed)) == 5
    assert sum(1 for item in routed if item.route == BlockerRouteClass.NEED_HUMAN) == 2


def test_render_block_mentions_classes_and_forbids_diary_stop(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/mod.py").write_text("x\n", encoding="utf-8")
    rows = [
        "x | pkg/__init__.py | add init",
        "y | scripts/run_browser_qa.py | Docker compose image pull ECONNRESET",
    ]
    (tmp_path / "pkg/__init__.py").write_text("", encoding="utf-8")
    routed = classify_blocker_rows(
        rows,
        project=tmp_path,
        allowlist=["pkg/mod.py", "scripts/run_browser_qa.py"],
    )
    text = render_blocker_route_block(routed, gate_agent="verify-implement")
    assert "A_scope_expand" in text
    assert "B_runtime" in text
    assert "FORBIDDEN" in text
    assert "verify-implement" in text
