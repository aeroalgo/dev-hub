---
name: verify-decompose
description: "Judge structural and semantic closure from the plan to its decompose tree."
---

## Judge

1. Read the index, plan, and every indexed shard.
2. Assess semantic closure: requirements/outcomes coverage, stage order,
   files/produces/deletes/verify consistency, replacement cleanup, traceability, and
   absence of ambiguity, dilution, or blocking gaps.
3. Check that `plan_contract` preserves the source meaning and declared skills are
   actionable. Do not require details absent from the plan.
4. For APP plan `risk-ac` markers, inspect the owning shard's `risk_checks`: does
   the counterexample actually violate the AC, the observation distinguish it,
   and the verify command exercise the applicable boundaries? For semantic changes,
   check affected consumers, cache and artifact identities where applicable. Flag
   missing or confounded evidence; do not invent requirements for unmarked old plans.

Do not execute product code or test suites.
