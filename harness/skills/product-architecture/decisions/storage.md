# Storage

**Default:** One primary transactional store per bounded context for business state. Add engines only with measured access-pattern reasons.

## When to add another engine
- Hot repeated reads beyond primary → cache in front; primary remains SoT
- Append-heavy metrics/events → specialized time-series / log store
- Deep graph traversals proven slow → graph store
- Blob/files → object storage; DB holds metadata + pointers
- Full-text / facet search → search index as **projection**, not SoT

## Boundaries
- Money, entitlements, authz facts: transactional + strong consistency on the write path
- No shared database as integration between contexts
- Each extra engine = backups, failover, dual-write risk — say so in ADR

## Done when
Engine roles listed (SoT vs projection), owning context named, ADR written.
