# Ref: Resilience Patterns

## Per dependency policy
| Control | Intent |
|---------|--------|
| Timeout | Bound wait |
| Retry + jitter | Transient faults only |
| Circuit breaker | Stop calling sick deps |
| Bulkhead | Isolate pools/threads/queues |
| Shed load | Protect core journeys |

## Degradation map (example)
1. Non-critical notifications off
2. Recommendations stale/empty
3. Reads from cache only
4. Writes for money still strongly consistent or refused cleanly

## Checklist
- [ ] Every egress has timeout
- [ ] Retry budget documented
- [ ] Critical vs non-critical pools separated
- [ ] User-visible fallback copy agreed with product
