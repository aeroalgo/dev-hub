# Ref: Data Scaling (Replicas, Partitions, Shards)

## Ladder
1. Indexes + query fix
2. Connection pooling
3. Vertical scale
4. Read replicas (stale-tolerant reads)
5. Table partitioning (time/tenant)
6. Horizontal sharding

## Replicas
- Lag SLO; pin strong-consistency reads to primary
- Failover runbook; fencing against dual primary

## Partitioning vs sharding
- **Partition:** one engine, planner-aware segments (ops/perf)
- **Shard:** multiple engines/routers; app or proxy routes by key

## Shard ops checklist
- [ ] Key cardinality & heat map
- [ ] Routing layer ownership
- [ ] Reshard playbook
- [ ] Cross-shard query ban list
- [ ] Backup/restore per shard
