# Multi-tenancy

**Default:** Shared app, strong tenant key on every row/query, enforced in one data-access layer. Escalate isolation only for compliance or noisy-neighbor evidence.

## Models (increasing isolation/cost)
1. Shared DB + `tenant_id` on every table (default)
2. Schema-per-tenant
3. Database-per-tenant
4. Cell / shard-per-tenant group

## Boundaries
- Every query filtered by tenant; tests for cross-tenant IDOR
- No global unique constraints that collide across tenants without tenant scope
- Backups/exports must be tenant-scoped when required by policy

## Done when
Isolation model, enforcement layer, and cross-tenant test strategy are in ADR.
