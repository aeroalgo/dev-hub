# Ref: Security Boundaries

## Trust boundaries
List every crossing: public client → edge → app → data; app → PSP; app → email; admin tools.

## Controls (architecture-level)
- TLS in transit; encryption at rest for sensitive stores
- Secrets in a secret manager; rotation
- PII minimization; retention limits
- Admin paths separated and audited

## Checklist
- [ ] Threat notes for money and auth flows
- [ ] No secrets in design artifacts
- [ ] Least-privilege service identities
