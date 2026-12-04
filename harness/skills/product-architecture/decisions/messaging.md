# Messaging

**Default:** No broker until a sync call is the bottleneck, or the work must be buffered/fan-out/replayed. Prefer the simplest queue that meets delivery needs.

## One deciding question
Do consumers need **history replay** / multiple independent readers on the same stream?
- Yes → append-only log / stream
- No → work queue / task queue

## Boundaries
- Schema for every message type (versioned)
- Consumers idempotent; dedupe key documented
- DLQ + retry budget designed before go-live
- Producer dual-write: use transactional outbox (or equivalent) — never "DB commit then best-effort publish" as the only path for money/state transitions

## Done when
Broker role, first queue/topic + schema, retention, DLQ, and outbox decision are in ADR.
