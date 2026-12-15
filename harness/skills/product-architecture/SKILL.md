---
name: product-architecture
description: >
  Stack-agnostic product architecture pack for maintainable, extensible systems.
  Use when designing or reviewing architecture involving queues, messaging, billing/ledgers,
  sharding, replication, caching, authn/authz, storage tiers, load balancing, rate limiting,
  resilience, observability, multi-tenancy, CQRS/outbox/saga, capacity planning, ADRs, or C4.
  Prefer this over stack-specific ops skills when the question is "how should the system be shaped".
---

# Product Architecture

Opinionated, **stack-agnostic** guidance for building products that stay maintainable and extensible.
Technology names appear only as examples. Prefer patterns, thresholds, boundaries, and definition of done.

## Core stance

1. Modular monolith first; services only when org + platform + measured need pass the gate.
2. Every hard-to-reverse choice → ADR before code.
3. C4 at the audience level needed (usually Context or Container).
4. Measure before distributing: capacity math before cache/shard/broker sprawl.
5. Money, authz, and tenant isolation are never "eventual by accident".
6. Async boundaries require idempotency, DLQ, and an explicit consistency story.
7. Fail closed on integrity; degrade gracefully on availability where product allows.

## How to use this pack

| Situation | Load |
|-----------|------|
| Greenfield / big redesign | `system-design` skill + this index |
| One decision (broker, cache, shard…) | matching file in `decisions/` |
| Deep checklist for a topic | matching file in `refs/` |
| Record why | `templates/adr.md` → `docs/adr/` |
| Full design artifact | `templates/system-design-outline.md` |

**Lazy load:** read only the 2–6 files relevant to the current question. Do not dump the whole pack into context.

## Decision cards (`decisions/`)

| File | Use when |
|------|----------|
| `style-and-boundaries.md` | monolith vs services, module seams, Conway |
| `api-and-traffic.md` | API style, capacity, rate limits, IDs, LB |
| `storage.md` | OLTP/OLAP/object/search/KV choice |
| `replication.md` | read scaling, HA, lag, failover |
| `sharding.md` | write/storage scale, shard key, hot partitions |
| `caching.md` | when/how to cache, invalidation, stampede |
| `messaging.md` | queues vs logs, delivery, outbox, DLQ |
| `consistency-async.md` | CQRS, saga, idempotency, dual-write |
| `auth.md` | AuthN/AuthZ, service identity, tenancy |
| `billing.md` | ledger, invoices, webhooks, reconciliation |
| `resilience.md` | timeouts, retries, circuit breakers, bulkheads |
| `observability.md` | SLO, signals, correlation, error budgets |
| `multi-tenancy.md` | isolation models, noisy neighbor |
| `evolution.md` | strangler, expand/contract, dual-run |

## Reference checklists (`refs/`)

| File | Topic |
|------|-------|
| `load-balancing.md` | L4/L7, algorithms, health checks, affinity |
| `caching-deep.md` | patterns, layers, coherence |
| `data-scaling.md` | replicas, partitions, shard ops |
| `message-queues.md` | guarantees, backpressure, poison |
| `cap-consistency.md` | CAP/PACELC, read-your-writes |
| `auth-deep.md` | sessions/JWT/OIDC, RBAC/ABAC/ReBAC |
| `billing-ledger.md` | double-entry, entitlements, webhooks |
| `resilience-deep.md` | failure modes, degradation |
| `observability-deep.md` | RED/USE, tracing, alerts |
| `storage-tiers.md` | hot/warm/cold, object, search |
| `security-boundaries.md` | trust boundaries, PII, secrets |

## Related existing hub skills

Do **not** replace stack/ops skills; escalate to them after the abstract design is fixed:

- Code structure: `architecture-patterns`, `clean-ddd-hexagonal`, `domain-driven-design`, `domain-modeling`
- Ops implementations: `load-balancing`, `docker-*`, `kubernetes*`, `nginx` packs
- Security audits: `sast-*`, `modeling-threats` equivalents

## Artifact locations (product repos)

```
docs/adr/NNNN-title.md
docs/c4/          # or memory-bank/architecture/ for as-built
SYSTEM-DESIGN.md  # optional engagement artifact
```

## Provenance

See `SOURCES.md`.
