# Capacity planning (back-of-envelope)

Always show: **inputs → formula → result → assumption**.

## Peak QPS
`peak_qps ≈ DAU * actions_per_user_day / 86400 * peak_factor`

## Read/write split
`read_qps = peak_qps * read_share`  
`write_qps = peak_qps * write_share`

## Storage
`bytes_year ≈ records_per_day * bytes_per_record * 365 * retention_years * replication_factor`

## Bandwidth
`Mbps ≈ peak_qps * avg_bytes * 8 / 1e6`

## Cache working set
Estimate hot keys * value size / target hit ratio. If working set ≫ memory budget, cache will thrash — redesign keys or tier.

## Rules of thumb (assumptions — validate!)
- Fix queries/indexes before new infrastructure
- Replicas before shards for read-heavy workloads
- Cache only with invalidation story and hit-ratio owner
- Treat all numeric thresholds as **assumptions** until measured on your hardware

Mark every industry rule-of-thumb as `Assumption` in the artifact.
