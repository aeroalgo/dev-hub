# Ref: AuthN / AuthZ

## AuthN options
| Approach | Notes |
|----------|-------|
| Server session | Easy revoke; needs shared session store if multi-instance |
| Access + refresh tokens | Short access TTL; refresh rotation; reuse detection |
| OIDC / OAuth2 | Delegate identity; still enforce local AuthZ |
| mTLS / workload identity | Service-to-service |

## AuthZ models
- **RBAC:** roles → permissions
- **ABAC:** attributes/policies
- **ReBAC:** relationship graphs (sharing, orgs)

## Checklist
- [ ] Deny default
- [ ] Re-validate AuthZ in each service (not gateway-only)
- [ ] Tenant claim verified server-side
- [ ] Token/session revocation story
- [ ] Admin break-glass audited
