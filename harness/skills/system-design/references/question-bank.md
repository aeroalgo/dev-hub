# Question bank (≤5 per round)

## Problem and users
1. Who are the primary users and what job are they hiring the system for?
2. What are the top 3 user journeys that must work under failure?
3. What is explicitly out of scope for this design?

## Scale and performance
4. Expected users/DAU, peak factor, read:write ratio?
5. Payload sizes and p95/p99 latency targets for critical APIs?
6. Data volume now, growth rate, retention?

## Consistency and availability
7. Where is strong consistency mandatory (money, inventory, authz)?
8. Availability target (e.g. 99.9) and acceptable degraded modes?
9. RPO/RTO for disaster?

## Topology constraints
10. Team size / number of teams that must deploy independently?
11. Compliance (PII, residency, audit) constraints?
12. Multi-tenant? Isolation expectations?

## Integrations
13. External providers (payments, email, identity) and webhook needs?
14. Sync vs async tolerance for each integration?

## Operations
15. Who is on-call? Existing observability/platform maturity?
