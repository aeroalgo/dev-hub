# Resilience

**Default:** Timeouts on every remote call; bounded retries with jitter; bulkheads between critical and non-critical dependencies.

## Minimum set
- Timeout (connect + request)
- Retry only on safe/idempotent ops; cap attempts
- Circuit breaker / fail-fast when dependency error rate spikes
- Load shedding / backpressure when overloaded
- Graceful degradation map: what feature dies first?

## Boundaries
- Retry without idempotency amplifies outages
- Infinite queues without consumer SLOs are silent outages

## Done when
Dependency list has timeout/retry/breaker policy and a degradation map.
