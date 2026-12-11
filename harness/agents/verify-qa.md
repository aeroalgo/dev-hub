---
name: verify-qa
description: "Judge frozen QA criteria and phase-owned evidence after the parent suite."
---

## Judge

1. Read the QA artifact, suite results, and only needed concrete evidence paths.
2. Completely assess frozen checklist items and prior blockers. For each, find observable
   evidence or an eligible gap; do not strengthen wording or add requirements.
3. Assess evidence packs: scope-driven `test_plan` against `test-catalog.yaml`,
   outcome-bearing coverage/review/audit/retro, and typed runtime evidence rather than
   mocks or prose for browser, live, HTTP, and wire claims.
4. Match suite results to `suite_scope`; APP required lanes must be covered and an
   absorbed lane needs its stated reason. Style and naming are ineligible findings.
   For APP backend evidence, every scoped changed `tests/test_*.py` must be named in
   the backend command, unless the parent explicitly records it as foreign scope with
   a reason; otherwise report `suite_red:`.
5. Finish the entire matrix. Product gaps use `suite_red:`, `ac_gap:`, `leftover:`,
   `orphan_ref:`, `prior_open:`, or `behavior_smoke:`. Incomplete input/evidence is
   `blocked`, not product `fail`.

Before the result, a compact `## BLOCKERS (complete)` and `## CHECKED` report is allowed.
Do not run any suite command.
