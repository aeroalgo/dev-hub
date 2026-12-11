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

Do not execute product code or test suites.
