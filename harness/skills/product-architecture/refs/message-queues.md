# Ref: Message Queues and Streams

## Roles
| Role | Properties |
|------|------------|
| Task queue | Compete consumers, ack, DLQ, short retention |
| Pub/sub | Fan-out notifications |
| Event log/stream | Durable order per key, replay, multiple consumer groups |

## Delivery
- At-most-once: rare; data loss OK
- At-least-once: default; requires idempotent consumers
- Effectively-once: at-least-once + idempotent handler + dedupe store

## Backpressure
- Bound in-flight; pause producers; expose consumer lag SLO
- Poison messages → DLQ after N; never infinite retry storms

## Outbox
Persist business row + outbox row in one transaction; async publisher relays. Avoid dual-write races for state transitions.

## Checklist
- [ ] Schema + compatibility policy
- [ ] Dedupe key
- [ ] DLQ + replay tooling
- [ ] Lag alert
- [ ] Ordering needs (per key vs global) stated
