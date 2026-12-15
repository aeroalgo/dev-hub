# Ref: Caching

## Layers
Client/browser → CDN/edge → gateway → app memory → distributed cache → DB

Only add a layer with a clear hit-rate thesis.

## Patterns
| Pattern | Notes |
|---------|-------|
| Cache-aside | Default; app owns read/fill |
| Read-through | Cache library loads origin |
| Write-through | Sync write cache+DB; slower writes |
| Write-behind | Fast writes; crash can lose buffer — rare for money |
| Stale-while-revalidate | Serve stale, refresh async |

## Failure modes
- Stampede on expiry → single-flight / soft TTL / probabilistic early refresh
- Hot key → replicate key, local coalesce, or isolate
- Stampede on outage → cache down multiplies DB load → shed load
- Blind TTL without invalidation → wrong UX for permissions/prices

## Checklist
- [ ] Key design documented
- [ ] Writer-owned invalidation or versioned keys
- [ ] TTL on every entry
- [ ] Hit-ratio metric + owner
- [ ] Behavior when cache unavailable
