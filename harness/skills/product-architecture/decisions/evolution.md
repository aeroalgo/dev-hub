# Evolution and Migration

**Default:** Expand/contract and strangler fig. No big-bang rewrites for production money paths.

## Techniques
- Expand: write new + old → dual-read verify → contract remove old
- Strangler: intercept at edge; migrate by capability
- Feature flags for blast radius — not as permanent architecture

## Boundaries
- Dual-write windows need reconciliation and a kill switch
- Do not delete old path until evidence shows parity

## Done when
Migration steps, rollback, and parity checks are written before cutover.
