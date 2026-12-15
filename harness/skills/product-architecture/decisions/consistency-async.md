# Consistency and Async Workflows

**Default:** Single-transaction invariants inside one context. Across contexts: asynchronous integration with explicit eventual windows — never accidental.

## Patterns (use only when needed)
- **Outbox:** atomically persist state + event
- **Idempotent consumer:** store processed intent/event ids
- **Saga / compensation:** long-running multi-step; define compensations
- **CQRS / projections:** when read model shape ≠ write model; projection lag SLO required

## Money / bookings
- Idempotency-Key (or equivalent) with uniqueness constraint
- Optimistic concurrency on contended rows
- Amounts as integer minor units or decimal types — never binary float

## Boundaries
- Exactly-once across network is an illusion; design for at-least-once + idempotency
- Do not hide failed downstream updates; track workflow state machine

## Done when
Consistency model per flow, idempotency keys, compensation/DLQ, and lag SLOs are written.
