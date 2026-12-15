# Sharding / Partitioning

**Default:** Do not shard. Scale vertical → replicas → partition large tables → shard only when write QPS or storage breaks one node.

## Shard key rules
- High cardinality, even distribution, present in almost every query
- Immutable (or explicitly versioned migration plan)
- Bad keys: status, country, day-of-week, low-cardinality tenant tiers

## Boundaries
- Minimize cross-shard joins and transactions; redesign access instead
- Plan hot-key ("celebrity") isolation before launch
- Resharding strategy stated up front (consistent hashing / directory / dual-write)

## Done when
Trigger thresholds, shard key, routing, hot-key plan, and cross-shard bans are in ADR.
