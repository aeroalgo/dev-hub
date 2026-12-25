from pathlib import Path
import re
import subprocess

import yaml

from loop.cli.runtime_sync import (
    GENERATED_AGENT_MARKER,
    _drift,
    _prune_stale_generated_agents,
    _stale_generated_agents,
)


ROOT = Path(__file__).resolve().parents[2]


def test_root_makefile_exposes_phony_loop_wrapper() -> None:
    result = subprocess.run(
        ["make", "--dry-run", "loop", "ARGS=codex E1 test-model high"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    assert "bin/loop.py\" run" in result.stdout
    assert "--epic \"$epic\"" in result.stdout


def test_obsolete_review_phases_are_not_public_commands() -> None:
    old_commands = {
        "back-analyze.md",
        "back-audit.md",
        "back-context-sync.md",
        "front-analyze.md",
        "front-audit.md",
        "front-context-sync.md",
        "integ-analyze.md",
        "integ-audit.md",
        "integ-context-sync.md",
    }
    for commands_root in (ROOT / "harness/claude/commands", ROOT / ".claude/commands"):
        assert not old_commands.intersection(path.name for path in commands_root.glob("*.md"))

    for role in ("back_developer", "front_developer", "integration_developer", "app_developer"):
        rules = ROOT / "harness/cursor/rules" / role
        assert not (rules / "workflow-analyze.mdc").exists()
        assert not (rules / "workflow-audit.mdc").exists()
        assert not (rules / "workflow-context-sync.mdc").exists()


def test_app_is_a_full_vertical_slice_role() -> None:
    app_rules = ROOT / "harness/cursor/rules/app_developer"
    app_index = (app_rules / "mainrule.mdc").read_text(encoding="utf-8")
    app_core = (app_rules / "mainrule-core.mdc").read_text(encoding="utf-8")
    router = (ROOT / "harness/cursor/stubs/dev-hub-harness-router.mdc").read_text(encoding="utf-8")
    verify_implement = (
        (ROOT / "harness/agents/templates/verify-base.md").read_text(encoding="utf-8")
        + (ROOT / "harness/agents/verify-implement.md").read_text(encoding="utf-8")
    )
    context_sync = (ROOT / "harness/agents/context-sync.md").read_text(encoding="utf-8")
    assert "APP IMPLEMENT" in app_index
    assert "APP QA" in app_index and "APP BUGFIX" in app_index
    assert "APP не создаёт отдельную INTEG-очередь" in app_index
    assert (ROOT / "harness/claude/commands/app-creative.md").is_file()
    assert "Contract first" in app_core
    assert "backend" in app_core and "frontend_build" in app_core and "wire_journey" in app_core
    assert "absorbs login" in app_core or "Anti-duplication" in app_core
    assert "`APP `" in router
    assert "CHECKLIST_REF" in verify_implement
    assert "`deny_old_proven: true`" in verify_implement
    app_decompose = (app_rules / "workflow-decompose.mdc").read_text(encoding="utf-8")
    app_decompose_gates = (app_rules / "isolation_rules/_lean/decompose.mdc").read_text(encoding="utf-8")
    app_implement = (app_rules / "workflow-implement.mdc").read_text(encoding="utf-8")
    app_implement_gates = (app_rules / "isolation_rules/_lean/implement.mdc").read_text(encoding="utf-8")
    assert "preflight" in app_decompose
    assert "ac_ids" in app_decompose and "ac_quotes" in app_decompose
    assert "split_rationale" in app_decompose
    assert "Existing implement artifacts never bypass this gate" in app_decompose_gates
    assert "implement.tests` is evidence" in app_implement
    assert "Do not hand-edit" in app_implement
    assert "accepted `verify-decompose PASS`" in app_implement_gates
    assert "gate_status" in (ROOT / "loop/kernel/engine.py").read_text(encoding="utf-8")
    assert "`back` / `front` / `app` / `integration`" in context_sync
    assert "exactly one fenced JSON object" in context_sync
    assert "do not emit a bare JSON object" in context_sync
    assert "GATE_IDENTITY.session_id" in context_sync
    assert "Never derive `session_id` from the epic, agent, thread, directory, or an earlier" in context_sync
    for mode in ("van", "plan", "clarify", "decompose", "creative", "implement", "task", "refactor", "archive", "replan", "reconcile"):
        assert (app_rules / f"workflow-{mode}.mdc").is_file()
        assert (app_rules / "isolation_rules/_lean" / f"{mode}.mdc").is_file()


def test_runtime_rule_links_and_security_workflow_exist() -> None:
    for link, target in (
        (".cursor/rules", "harness/cursor/rules"),
        (".cursor/templates", "harness/cursor/templates"),
        (".claude/agents", "harness/agents"),
        (".claude/commands", "harness/claude/commands"),
        (".claude/instructions", "harness/instructions"),
        (".claude/rules", "harness/claude/rules"),
        (".claude/skills", "harness/claude/skills"),
    ):
        assert (ROOT / link).is_symlink()
        assert (ROOT / link).resolve() == (ROOT / target).resolve()
        assert (ROOT / link).is_dir()

    rules = ROOT / "harness/cursor/rules"
    for path in (
        "app_developer/workflow-security.mdc",
        "app_developer/workflow-reconcile.mdc",
        "app_developer/isolation_rules/_lean/refactor.mdc",
        "back_developer/workflow-reconcile.mdc",
        "front_developer/isolation_rules/_lean/archive.mdc",
        "front_developer/workflow-reconcile.mdc",
        "integration_developer/isolation_rules/_lean/archive.mdc",
        "integration_developer/isolation_rules/_lean/task.mdc",
        "integration_developer/workflow-reconcile.mdc",
        "integration_developer/mainrule.mdc",
        "integration_developer/mainrule-core.mdc",
    ):
        assert (rules / path).is_file(), path

    security = (rules / "app_developer/workflow-security.mdc").read_text(encoding="utf-8")
    assert "## C. SECURITY execute" in security
    assert "workflow-security-epic.mdc" in security
    assert (ROOT / "harness/cursor/templates/decompose/index.yaml").is_file()


def test_literal_cursor_rule_references_resolve() -> None:
    rules = ROOT / "harness/cursor/rules"
    pattern = r"@?\.cursor/(?:rules|templates)/[A-Za-z0-9_./-]+\.(?:mdc|md|yaml)"
    missing = []
    for source in rules.rglob("*.mdc"):
        for reference in re.findall(pattern, source.read_text(encoding="utf-8")):
            target = ROOT / "harness/cursor" / reference.lstrip("@").removeprefix(".cursor/")
            if not target.is_file():
                missing.append(f"{source.relative_to(ROOT)}: {reference}")
    assert not missing, "\n".join(missing)


def test_app_plan_has_back_parity_for_phase0_clarify() -> None:
    app_rules = ROOT / "harness/cursor/rules/app_developer"
    app_index = (app_rules / "mainrule.mdc").read_text(encoding="utf-8")
    plan = (app_rules / "workflow-plan.mdc").read_text(encoding="utf-8")
    clarify = (app_rules / "workflow-clarify.mdc").read_text(encoding="utf-8")
    plan_gates = (app_rules / "isolation_rules/_lean/plan.mdc").read_text(encoding="utf-8")
    clarify_gates = (app_rules / "isolation_rules/_lean/clarify.mdc").read_text(encoding="utf-8")

    assert "Phase 0 auto-clarify + Phase 1" in app_index
    assert "workflow-plan-clarify-orchestration.mdc" in plan
    assert "CLARIFY (Phase 0 mechanics)" in plan
    assert "Phase 0 Clarify (orchestration)" in plan
    assert plan.index("Phase 0 Clarify") < plan.index("OK APP PLAN - Phase 1 Plan writing")
    assert "Shared core" in clarify and "PLAN orchestration" in clarify
    assert "Phase 0 запускается автоматически" in clarify
    assert "Completion Report" in clarify_gates
    assert "Phase 0" in plan_gates


def test_app_task_direct_mode_is_loop_safe() -> None:
    app_rules = ROOT / "harness/cursor/rules/app_developer"
    workflow = (app_rules / "workflow-task.mdc").read_text(encoding="utf-8")
    gates = (app_rules / "isolation_rules/_lean/task.mdc").read_text(encoding="utf-8")

    assert "direct-ad-hoc" in workflow
    assert "GATE_IDENTITY" in workflow
    assert "activeContext" in workflow
    assert "loop.py finish" in workflow
    assert "direct-ad-hoc" in gates
    assert "overlap" in gates
    assert "Never call `loop.py start`, `loop.py finish`" in gates
    assert "Synthetic browser routes are not `live_smoke` evidence." in gates
    assert "treat as no-overlap" not in gates
    assert "loop.py status" in gates


def test_direct_task_modes_do_not_enter_loop_finish() -> None:
    for role in ("back_developer", "front_developer", "integration_developer"):
        rules = ROOT / "harness/cursor/rules" / role
        workflow = (rules / "workflow-task.mdc").read_text(encoding="utf-8")
        gates = (rules / "isolation_rules/_lean/task.mdc").read_text(encoding="utf-8")
        assert "Завершение direct TASK" in workflow
        assert "не вызывай `loop.py start/finish`" in workflow
        assert "не создаёт loop cursor" in gates

    spawn_hard = (ROOT / "harness/instructions/spawn-hard.md").read_text(encoding="utf-8")
    assert "loop-bound IMPLEMENT / REFACTOR / TASK" in spawn_hard
    assert "Direct ad-hoc TASK не входит в этот gate." in spawn_hard


def test_gate_and_task_instructions_have_one_owner_for_transitions() -> None:
    role_command = (ROOT / "harness/skills/role-command/SKILL.md").read_text(encoding="utf-8")
    spawn_hard = (ROOT / "harness/instructions/spawn-hard.md").read_text(encoding="utf-8")
    assert "loop-bound IMPLEMENT/REFACTOR/TASK" in role_command
    assert "Прямой `BACK|FRONT|INTEG|APP TASK`" in role_command
    assert "CREATIVE — явная no-gate фаза" in spawn_hard

    cli = (ROOT / "loop/kernel/cli.py").read_text(encoding="utf-8")
    assert "A route-ready queue is routed to BUGFIX atomically; do not respawn verify-qa for the same accepted result." in cli
    assert "QA exception: after verify-qa FAIL/BLOCKED, write qa-*.yaml (fail|blocked) + an open bugfix-queue.yaml and respawn verify-qa once." not in cli
    assert "qa_artifact_required_before_pass is a QA handoff boundary event: spawn gate-repair" in cli


def test_materialized_codex_agents_match_canonical_prompts() -> None:
    issues = _drift(
        ROOT,
        ROOT / "harness/manifest.yaml",
        ROOT / ".codex/hooks.json",
    )
    assert issues == []


def test_verify_agents_use_the_shared_base_and_declared_packs() -> None:
    manifest = yaml.safe_load((ROOT / "harness/manifest.yaml").read_text(encoding="utf-8"))
    registry = yaml.safe_load((ROOT / "harness/agents/verify-packs.yaml").read_text(encoding="utf-8"))
    base = (ROOT / "harness/agents/templates/verify-base.md").read_text(encoding="utf-8")

    assert registry["schema"] == "verify-agent-packs/v1"
    assert registry["base"] == "harness/agents/templates/verify-base.md"
    assert "CHECKLIST_REF" in base and '"schema": "loop-result/v1"' in base
    assert "`payload` содержит только `blockers`" in base
    assert "объявляй её поля отсутствующими" in base
    assert "<id> | <concrete_path> | <concrete_fix>" in base

    expected = {
        "verify-implement": "implement",
        "verify-bugfix": "bugfix",
        "verify-decompose": "decompose",
        "verify-security": "security",
        "verify-qa": "qa",
    }
    for agent_id, pack_id in expected.items():
        assert manifest["agents"][agent_id]["verify_pack"] == pack_id
        assert registry["packs"][pack_id]["agent_id"] == agent_id
        source = (ROOT / manifest["agents"][agent_id]["source"]).read_text(encoding="utf-8")
        assert "CHECKLIST_REF" not in source
        assert "loop-result/v1" not in source
        generated = (ROOT / ".codex/agents" / f"{agent_id}.toml").read_text(encoding="utf-8")
        assert f"# verify_pack: {pack_id}" in generated


def test_runtime_sync_prunes_only_manifest_orphans(tmp_path: Path) -> None:
    agents = tmp_path / ".codex" / "agents"
    agents.mkdir(parents=True)
    stale = agents / "old.toml"
    stale.write_text(f"{GENERATED_AGENT_MARKER}\n", encoding="utf-8")
    (agents / "old.policy.json").write_text("{}\n", encoding="utf-8")
    user_file = agents / "custom.toml"
    user_file.write_text("name = 'custom'\n", encoding="utf-8")
    manifest = {
        "agents": {
            "current": {
                "runtimes": {
                    "codex": {"materialize": True, "target": ".codex/agents/current.toml"}
                }
            }
        }
    }

    assert _stale_generated_agents(tmp_path, manifest) == [stale]
    removed = _prune_stale_generated_agents(tmp_path, manifest)
    assert stale in removed
    assert not stale.exists()
    assert not (agents / "old.policy.json").exists()
    assert user_file.exists()


def test_agent_manifest_is_closed_and_matches_loop_gate_registry() -> None:
    manifest = yaml.safe_load((ROOT / "harness/manifest.yaml").read_text(encoding="utf-8"))
    declared = set((manifest.get("agents") or {}))
    sources = {path.stem for path in (ROOT / "harness/agents").glob("*.md")}
    assert declared == sources

    from loop.kernel.engine import _PHASE_GATE_AGENTS
    from loop.kernel.verdict import LOOP_GATE_AGENTS

    assert set(_PHASE_GATE_AGENTS.values()) == set(LOOP_GATE_AGENTS)
    assert LOOP_GATE_AGENTS <= declared
    assert (ROOT / ".codex/agents/verify-security.toml").is_file()
    assert (ROOT / ".codex/agents/verify-security.policy.json").is_file()


def test_plan_and_qa_contracts_keep_the_interactive_and_evidence_gates() -> None:
    review_passes = (ROOT / "harness/cursor/rules/shared/workflow-plan-review-passes.mdc").read_text(
        encoding="utf-8"
    )
    assert review_passes.index("Product → Design? → DX? → Eng") < review_passes.index("## Ownership matrix")
    assert "Вопрос владельцу" in review_passes
    plan_template = (ROOT / "harness/cursor/templates/plan.md").read_text(encoding="utf-8")
    assert "BACK TASK" in plan_template and "BACK IMPLEMENT" in plan_template
    assert "Infra" in review_passes and "Independent check" in review_passes

    board_template = (ROOT / "harness/templates/board/board-projection.yaml.example").read_text(
        encoding="utf-8"
    )
    assert "role_allowlist:" not in board_template
    assert "ANALYZE:" not in board_template
    assert "AUDIT:" not in board_template
    assert "CONTEXT_SYNC:" not in board_template

    for lifecycle_path in (
        ROOT / "harness/cursor/rules/back_developer/mainrule-core.mdc",
        ROOT / "harness/cursor/rules/front_developer/mainrule-core.mdc",
        ROOT / "loop/README.md",
    ):
        lifecycle = lifecycle_path.read_text(encoding="utf-8")
        assert "DECOMPOSE(+analyze-verify)" not in lifecycle
        assert "QA(+contract + context-sync)" not in lifecycle

    manifest = (ROOT / "harness/manifest.yaml").read_text(encoding="utf-8")
    assert "analyze-verify" not in manifest
    verify_decompose = (
        (ROOT / "harness/agents/templates/verify-base.md").read_text(encoding="utf-8")
        + (ROOT / "harness/agents/verify-decompose.md").read_text(encoding="utf-8")
    )
    assert "structural and semantic" in verify_decompose
    assert "CHECKLIST_REF" in verify_decompose
    assert "analyze-verify" not in verify_decompose

    qa_readme = (ROOT / "harness/cursor/templates/qa/README.md").read_text(encoding="utf-8")
    assert "/review" in qa_readme and "/test-audit" in qa_readme
    assert "not separate loop phases" in qa_readme
    assert "test-catalog.yaml" in qa_readme
    assert "lane-mapped" in qa_readme
    assert "absorbed_into_wire_journey" in qa_readme

    catalog = yaml.safe_load((ROOT / "harness/cursor/templates/qa/test-catalog.yaml").read_text(encoding="utf-8"))
    assert catalog["schema"] == "qa-test-catalog/v1"
    catalog_ids = {row["id"] for row in catalog["tests"]}
    assert {
        "contract_acceptance",
        "regression",
        "backend_unit_component",
        "backend_integration_state",
        "api_contract",
        "frontend_build_assets",
        "browser_functional",
        "wire_journey",
        "live_http_smoke",
        "negative_error_paths",
        "auth_session_rbac",
        "security_owasp",
        "accessibility",
        "responsive_compatibility",
        "performance_resilience",
        "cleanup_sot",
    } <= catalog_ids

    qa = yaml.safe_load((ROOT / "harness/cursor/templates/qa/epic-step.yaml").read_text(encoding="utf-8"))
    for field in ("coverage_map", "review", "test_audit", "browser", "retro"):
        assert field in qa
    for template in (qa, yaml.safe_load((ROOT / "harness/cursor/templates/qa/app-epic-step.yaml").read_text(encoding="utf-8"))):
        assert template["test_plan"]["catalog"] == ".cursor/templates/qa/test-catalog.yaml"
        assert set(template["test_plan"]) >= {
            "catalog",
            "source",
            "mode",
            "scope_signals",
            "selected",
            "not_applicable",
            "not_run",
        }
    assert {row["kind"] for row in qa["coverage_map"]} == {"AC", "BN"}
    assert {"defect_missed", "redundant_gate", "flaky_test", "next_cycle_change"} <= set(qa["retro"])
    assert "evidence_file" in qa["browser"]
    assert "evidence_file" in qa["live_smoke"]

    app_qa = yaml.safe_load((ROOT / "harness/cursor/templates/qa/app-epic-step.yaml").read_text(encoding="utf-8"))
    assert app_qa["suite_scope"] == "app_lanes"
    assert "evidence_file" in app_qa["browser"]
    assert "evidence_file" in app_qa["live_smoke"]
    assert "wire_journey" in app_qa["charter"]["surfaces_required"]
    assert app_qa["lanes"]
    wire_lane = next(row for row in app_qa["lanes"] if row["id"] == "wire_journey")
    browser_lane = next(row for row in app_qa["lanes"] if row["id"] == "browser")
    assert wire_lane["required"] is True
    assert browser_lane["required"] is False
    for lane_id in ("browser", "live_smoke", "wire_journey"):
        lane = next(row for row in app_qa["lanes"] if row["id"] == lane_id)
        assert {"evidence_file", "evidence_sha256", "last_run_at"} <= set(lane)
    assert "absorbed_into_wire" in str(app_qa.get("surfaces_skipped") or app_qa["charter"].get("surfaces_skipped") or "")

    verify_qa = (
        (ROOT / "harness/agents/templates/verify-base.md").read_text(encoding="utf-8")
        + (ROOT / "harness/agents/verify-qa.md").read_text(encoding="utf-8")
    )
    assert "CHECKLIST_REF" in verify_qa
    assert "scope-driven" in verify_qa and "test_plan" in verify_qa and "test-catalog.yaml" in verify_qa
    assert "frozen checklist" in verify_qa
    assert "Kernel проверяет checklist digest" in verify_qa
    assert "## Frozen QA checklist" not in verify_qa
    assert "ровно один suite-command" not in verify_qa
    assert "Product gaps use" in verify_qa
    spawn_hard = (ROOT / "harness/instructions/spawn-hard.md").read_text(encoding="utf-8")
    assert "product `verify-qa` FAIL/BLOCKED → fail/blocked QA artifact + open bugfix-queue" in spawn_hard
    assert "route-ready queue atomically enters BUGFIX" in spawn_hard
    assert "неоправданный широкий codebase search" in spawn_hard
    verify_bugfix = (
        (ROOT / "harness/agents/templates/verify-base.md").read_text(encoding="utf-8")
        + (ROOT / "harness/agents/verify-bugfix.md").read_text(encoding="utf-8")
    )
    assert "CHECKLIST_REF" in verify_bugfix
    assert "typed runtime evidence" in verify_bugfix

    runtime_bootstrap = (ROOT / "harness/agents/runtime-bootstrap.md").read_text(encoding="utf-8")
    assert "agent_id\": \"runtime-bootstrap\"" in runtime_bootstrap or 'agent_id": "runtime-bootstrap"' in runtime_bootstrap
    assert "ALLOW OPS" in runtime_bootstrap
    assert "abstract/fake payment" in runtime_bootstrap.lower() or "fake payment" in runtime_bootstrap
    assert "parent-visible activation" in runtime_bootstrap.lower() or "Parent-visible activation" in runtime_bootstrap
    assert "parent_activation_missing" in runtime_bootstrap
    assert "Seed / browser password SoT" in runtime_bootstrap
    assert "FORBIDDEN:** генерировать второй" in runtime_bootstrap or "FORBIDDEN: генерировать второй" in runtime_bootstrap
    assert "точный alias" in runtime_bootstrap
    bugfix_fix = (ROOT / "harness/agents/bugfix-fix.md").read_text(encoding="utf-8")
    assert "Root-cause honesty" in bugfix_fix
    assert "scope_expand_required:" in bugfix_fix
    assert "runtime_bootstrap_required:" in bugfix_fix
    role_core = (ROOT / "harness/cursor/rules/shared/role-core-contract.mdc").read_text(encoding="utf-8")
    autonomy = (ROOT / "harness/cursor/rules/shared/agent-autonomy.mdc").read_text(encoding="utf-8")
    assert "## HARD — boundary" in autonomy
    assert "## DEFAULT — рекомендуемый маршрут" in autonomy
    assert "## AUTONOMY — как выбирать действие" in autonomy
    assert "## ESCALATE" in autonomy
    assert "Не требуется делегировать" in autonomy
    assert "Runtime self-sufficiency (OUTCOME)" in role_core
    assert "`runtime-bootstrap`" in role_core
    assert "runtime_bootstrap_failed" in role_core
    assert "runtime_bootstrap_failed" in role_core
    assert "BUGFIX root-cause autonomy (OUTCOME)" in role_core
    assert "scope_expand_required:" in role_core
    assert "Evidence reclassify" in role_core
    assert "исчерпания бюджета" in role_core
    assert "VERIFY semantic success" in role_core
    assert "Capability done (HARD)" in role_core
    assert "Queue coherence (KERNEL)" in role_core
    assert "VERIFY ladder" in role_core
    assert "Anti-thrash (KERNEL)" in role_core
    assert "harness_probe_required:" in role_core or "harness/probe" in role_core
    assert "Capability done (HARD)" in runtime_bootstrap
    assert "harness_probe_gap" in runtime_bootstrap or "harness_probe" in runtime_bootstrap
    assert "harness_probe_required:" in bugfix_fix
    assert "VERIFY ladder (HARD)" in bugfix_fix
    app_qa_gates = (ROOT / "harness/cursor/rules/app_developer/isolation_rules/_lean/qa.mdc").read_text(
        encoding="utf-8"
    )
    assert "runtime-bootstrap" in app_qa_gates
    assert "runtime_not_self_sufficient" in app_qa_gates
    assert "runtime_bootstrap_failed" in app_qa_gates
    assert "Anti-duplication" in app_qa_gates
    assert "absorbed_into_wire_journey" in app_qa_gates
    assert "wire_smoke_only" in app_qa_gates
    assert "lane_duplicate" in app_qa_gates
    app_bugfix_gates = (
        ROOT / "harness/cursor/rules/app_developer/isolation_rules/_lean/bugfix.mdc"
    ).read_text(encoding="utf-8")
    assert "runtime-bootstrap" in app_bugfix_gates
    assert "scope_expand_required" in app_bugfix_gates
    manifest = yaml.safe_load((ROOT / "harness/manifest.yaml").read_text(encoding="utf-8"))
    assert "runtime-bootstrap" in manifest["agents"]
