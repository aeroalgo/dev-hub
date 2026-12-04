# Replication

**Default:** Single primary for writes. Add replicas for read scale or HA only after capacity/latency evidence.

## Choices to make explicit
- Sync vs async replication (latency vs durability/availability)
- Acceptable replica lag (SLO)
- Failover: automatic vs manual; RPO/RTO
- Split-brain prevention (fencing / consensus / single writer)

## Boundaries
- Read-your-writes / money / booking: read primary or consensus quorum — not a lagged replica
- Replicas are not a substitute for correct authz or for sharding

## Done when
Topology, lag SLO, failover, and which reads may be stale are documented in ADR.
