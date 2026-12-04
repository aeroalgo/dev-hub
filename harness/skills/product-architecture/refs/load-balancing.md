# Ref: Load Balancing

## Purpose
Split requests across interchangeable instances. Not a substitute for sharding state.

## L4 vs L7
- **L4:** cheap, connection-based, TLS often pass-through
- **L7:** route by path/host/header, auth/WAF hooks, richer retries — more cost/complexity

## Algorithms (when to use)
| Algo | Use |
|------|-----|
| Round-robin | Uniform cheap requests, identical nodes |
| Least-connections | Variable request cost |
| Power-of-two-choices | Large fleets; near-optimal with low coordination |
| Weighted | Heterogeneous capacity / migrations |
| Consistent hash | Key affinity (warm local cache) — conscious stickiness |

## Health
- Active probes + passive failure counting
- Remove bad nodes fast; slow start on recovery
- LB itself must be HA (or DNS/anycast story)

## Checklist
- [ ] Backends stateless or externalized session
- [ ] Health check path does not hit expensive deps without care
- [ ] Drain/connection shutdown for deploys
- [ ] Timeout budget: client → LB → app → deps
