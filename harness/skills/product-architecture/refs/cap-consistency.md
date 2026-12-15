# Ref: CAP / PACELC

## CAP (during partition)
You choose availability vs consistency when the network splits. Acknowledge the choice per subsystem.

## PACELC (else / normal mode)
Even without partition: Latency vs Consistency. Strong global consistency costs write latency.

## Product mapping
| Need | Typical choice |
|------|----------------|
| Ledger balance, authz grant | Strong on write path |
| Feed, counters, recommendations | Eventual OK with lag SLO |
| Read-your-writes after POST | Primary read / sync replication / sticky consistent read |

## Checklist
- [ ] Per-flow consistency labeled
- [ ] Lag/visibility SLO where eventual
- [ ] No silent "replica read" on money paths
