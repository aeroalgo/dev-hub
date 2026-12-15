# Authentication and Authorization

**Default:** Central AuthN; AuthZ checked at every trust boundary (gateway **and** service). Least privilege. Tenant isolation is an invariant, not a UI filter.

## AuthN
- Browser apps: server session or short-lived access token + rotatable refresh
- Services: workload identity / mTLS / signed service tokens — not shared long-lived static keys without rotation

## AuthZ
- Start RBAC; add ABAC/ReBAC when relationships dominate
- Deny by default; explicit grants
- Never trust client-supplied role/tenant claims without server verification

## Boundaries
- Authorization data is not a casual cache without invalidation
- Cross-tenant access = Sev1 class bug; test it

## Done when
AuthN mechanism, AuthZ model, token lifetimes, and tenant isolation checks are in ADR + test plan.
