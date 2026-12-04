# API and Traffic

**Default:** Stateless app tier behind a load balancer; sync request/response for user-critical paths; async for work that can finish later.

## Capacity before scale-out
Compute: DAU → avg QPS → peak (×2–3) → read/write split → 5y storage. Cite numbers in the ADR before adding cache/replicas/shards.

## API style (pick by need, not fashion)
- Resource CRUD + wide clients → request/response HTTP API
- Low-latency internal fan-out → RPC
- Multi-client flexible queries with clear cost controls → query API (only with depth/cost limits)
- Server push / presence → streams or duplex; do not force onto CRUD

## Protection
- Rate limit at edge/gateway **and** enforce again on sensitive writes
- Prefer token bucket for bursty clients
- Cursor pagination over deep OFFSET
- Time-sortable public IDs (UUIDv7 / snowflake-class); do not leak sequential internals

## Load balancing (abstract)
- Stateless backends → any healthy instance
- Health checks required (active + passive)
- Sticky sessions only with explicit reason (usually wrong — externalize session)

## Done when
QPS/storage assumptions, API style, limit placement, ID scheme, and LB strategy are in an ADR.
