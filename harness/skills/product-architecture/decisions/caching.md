# Caching

**Default:** No cache until a repeated read is measured (or capacity math shows primary cannot hold peak). Cache-aside with explicit TTL is the default pattern.

## Required design answers
1. What is the key? What is the value size?
2. Who invalidates on write? (one owner)
3. TTL + stale behavior?
4. Stampede protection (single-flight / soft TTL / request coalescing)?
5. What happens on cache down? (fail open to DB with shed, or fail closed?)

## Boundaries
- Never cache authz decisions or money balances without a coherence story tighter than the business risk
- Hit ratio target stated; if <~80% after tune, remove or redesign keys
- CDN/edge only for public or explicitly cacheable responses

## Done when
Layer(s), keys, TTL/invalidation, stampede plan, and failure mode are in ADR.
